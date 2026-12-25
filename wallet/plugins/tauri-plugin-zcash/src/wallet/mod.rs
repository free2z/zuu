pub mod accounts;
pub mod cache;
pub mod cleanup;
pub mod client;
pub mod history;
pub mod keychain;
pub mod keys;
pub mod manifest;
pub mod phone;
pub mod send;
pub mod storage;
pub mod sync;

use rand::Rng;
use secrecy::SecretVec;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicU32, AtomicU64};
use tokio::sync::{Mutex, MutexGuard, RwLock};
use zcash_client_backend::data_api::{Account, BirthdayError, WalletRead};
use zcash_protocol::consensus::Network;
use zeroize::Zeroizing;

/// Type alias for a cached transaction proposal.
pub type WalletProposal = zcash_client_backend::proposal::Proposal<
    zcash_primitives::transaction::fees::zip317::FeeRule,
    zcash_client_sqlite::ReceivedNoteId,
>;

/// The operating-system CSPRNG, in the infallible form librustzcash requires.
///
/// rand 0.10 exposes the OS generator as the fallible `SysRng`; `WalletDb` and
/// our one-time tokens need the infallible `rand::Rng`. `UnwrapErr` provides it
/// by panicking if the OS generator fails, which is what rand 0.8's `OsRng`
/// did.
pub type OsRng = rand::rand_core::UnwrapErr<rand::rngs::SysRng>;

/// A handle to [`OsRng`]. It is stateless; every call reads the OS generator.
pub(crate) fn os_rng() -> OsRng {
    rand::rand_core::UnwrapErr(rand::rngs::SysRng)
}

/// Type alias for our concrete WalletDb.
pub type WalletDatabase = zcash_client_sqlite::WalletDb<
    rusqlite::Connection,
    Network,
    zcash_client_sqlite::util::SystemClock,
    OsRng,
>;

/// Lazily authenticate and install spending authority for the active wallet.
///
/// The transition token proves that active-ID lookup, UFVK validation in native
/// custody, and the in-memory seed installation all refer to one wallet — which
/// is why it is a parameter and not something this function takes for itself.
///
/// It lives here, rather than in `commands.rs` where it was written, because it
/// is no longer only a *command's* step: the intent bridge's `execute-payment`
/// authority (`wallet/zuuli/src-tauri/src/intent.rs`) reaches `execute_send`
/// without passing through an IPC command, and `execute_send` requires the seed
/// to be installed. A second copy of this five-line sequence in the application
/// crate would be a second place where "prove the UFVK, then install the seed"
/// could drift apart.
pub async fn ensure_active_seed_loaded(
    state: &WalletState,
    transition: &WalletTransitionGuard<'_>,
) -> crate::Result<()> {
    if state.seed.lock().await.is_some() {
        return Ok(());
    }
    let wallet_id = state
        .active_wallet_id()
        .await
        .ok_or(crate::error::Error::WalletNotInitialized)?;
    let phrase = state.get_seed_phrase(transition, &wallet_id).await?;
    let mnemonic = keys::parse_mnemonic(&phrase)?;
    *state.seed.lock().await = Some(keys::mnemonic_to_seed(&mnemonic));
    Ok(())
}

pub(crate) fn format_birthday_error(error: BirthdayError) -> String {
    match error {
        BirthdayError::HeightInvalid(error) => format!("invalid height: {error}"),
        BirthdayError::Decode(error) => format!("decode error: {error}"),
        other => other.to_string(),
    }
}

/// Proof that an identity-sensitive operation owns the wallet transition.
/// Custody retrieval requires this token so a future caller cannot accidentally
/// split active-ID lookup, DB validation, native fetch, and seed installation
/// across a concurrent switch or deletion.
pub struct WalletTransitionGuard<'a> {
    _guard: MutexGuard<'a, ()>,
}

pub struct WalletState {
    pub startup_blocked: bool,
    pub network: Network,
    pub data_dir: PathBuf,
    pub db: Arc<Mutex<Option<WalletDatabase>>>,
    /// Read-only DB connection for non-blocking reads during sync.
    pub read_db: Arc<Mutex<Option<WalletDatabase>>>,
    pub seed: Arc<Mutex<Option<SecretVec<u8>>>>,
    pub seed_store: keychain::SeedStore,
    pub lightwalletd_url: RwLock<String>,
    /// Owns the background sync handle and serializes start/stop/finalization.
    /// A stop transfers its handle into a detached join-finalizer before any
    /// cancellable wait, so a recovery start can never overlap the predecessor.
    pub sync_supervisor: Arc<sync::SyncTaskSupervisor>,
    pub syncing: Arc<RwLock<bool>>,
    pub last_known_chain_tip: Arc<AtomicU64>,
    /// Most recent sync error, shared between the background sync task (writer)
    /// and the `get_sync_status` command (reader). `None` once a pass succeeds.
    /// Zuuli polls `get_sync_status`, so the error MUST live here — not only in
    /// the emitted event — for the UI to see it.
    pub last_sync_error: Arc<RwLock<Option<String>>>,
    /// Serializes create/restore/switch/delete through the final write-DB swap.
    pub wallet_transition: Arc<Mutex<()>>,
    pub manifest: Arc<Mutex<manifest::WalletManifest>>,
    /// Last startup or explicit cleanup pass, surfaced through wallet status.
    pub cleanup_status: Arc<Mutex<crate::models::WalletCleanupStatus>>,
    pub prover: Arc<Mutex<Option<zcash_proofs::prover::LocalTxProver>>>,
    /// Serializes proposal, signing, and broadcast transitions. Individual DB
    /// and prover locks protect data; this lock protects the send state machine
    /// from two concurrent IPC requests advancing different transitions.
    pub send_operation: Arc<Mutex<()>>,
    pub pending_proposal: Arc<Mutex<Option<send::PendingProposal>>>,
    /// The exact serialized transaction produced for the most recently
    /// executed proposal. It is retained until a newer proposal is executed
    /// so an ambiguous/rejected broadcast can only retry the same bytes.
    pub pending_broadcast: Arc<Mutex<Option<send::PendingBroadcast>>>,
    pub proposal_counter: Arc<AtomicU32>,
    /// Process-local authority boundary for payment confirmations. A token
    /// issued by an earlier application session cannot authorize this one,
    /// even if renderer state is restored across a crash or restart.
    pub(super) send_session_id: [u8; 32],
}

impl WalletState {
    pub fn new(
        data_dir: PathBuf,
        network: Network,
        seed_store: keychain::SeedStore,
    ) -> crate::Result<Self> {
        // Load or create the manifest, migrating legacy wallet.sqlite if needed
        let (mut manifest, mut startup_blocked) = match manifest::WalletManifest::load(&data_dir) {
            Ok(manifest) => (manifest, false),
            Err(_) => (
                manifest::WalletManifest {
                    wallets: Vec::new(),
                    active_wallet_id: None,
                },
                true,
            ),
        };
        match crate::legacy_import::recover_uncommitted(&data_dir) {
            Ok(true) => match manifest::WalletManifest::load(&data_dir) {
                Ok(reloaded) => {
                    manifest = reloaded;
                    startup_blocked = false;
                }
                Err(_) => startup_blocked = true,
            },
            Ok(false) => {}
            Err(_) => startup_blocked = true,
        }
        if !startup_blocked && manifest.migrate_legacy(&data_dir).is_err() {
            startup_blocked = true;
        }

        // A create/restore command may have returned successfully after the
        // manifest rename became visible but its directory fsync was
        // inconclusive. If that rename did not survive, restore the exact
        // journal-bound generation before opening a database or authorizing
        // any cleanup.
        let recovery_diagnostics = if startup_blocked {
            Err(std::io::Error::other(
                "wallet metadata unavailable; original data preserved; recovery requires the offline backup",
            ))
        } else {
            cleanup::recover_published_wallets(&data_dir, &mut manifest).and_then(|diagnostics| {
                // A protected publication journal can restore the exact identity
                // for custody left by a lost manifest rename. Only classify it
                // as orphaned after that recovery has had a chance to run.
                if manifest.wallets.is_empty() && seed_store.has_orphaned_custody() {
                    Err(std::io::Error::other(
                        "wallet metadata unavailable; original data preserved; recovery requires the offline backup",
                    ))
                } else {
                    Ok(diagnostics)
                }
            })
        };
        if recovery_diagnostics.is_err() {
            startup_blocked = true;
        }

        // Resolve manifest uncertainty and filesystem stages before opening DB
        // handles. Native custody may prompt or block, so those stages are
        // deliberately deferred to an async post-setup pass.
        let cleanup_status = match recovery_diagnostics {
            Ok(recovery_diagnostics) => match cleanup::retry_pending_filesystem(
                &data_dir,
                &manifest,
                &seed_store,
                cleanup::RetryMode::Startup,
            ) {
                Ok(mut report) => {
                    report.diagnostics.extend(recovery_diagnostics);
                    crate::models::WalletCleanupStatus::from(report)
                }
                Err(error) => {
                    tracing::error!("wallet cleanup startup retry failed: {error}");
                    crate::models::WalletCleanupStatus::from(cleanup::CleanupReport::journal_error(
                        error,
                    ))
                }
            },
            Err(error) => {
                tracing::error!("published wallet recovery failed: {error}");
                crate::models::WalletCleanupStatus::from(cleanup::CleanupReport::journal_error(
                    error,
                ))
            }
        };

        // If there's an active wallet, reopen it without a create-if-missing flag.
        let (db, read_db) = if let Some(active) = manifest.get_active() {
            let db_path = data_dir.join(&active.db_filename);
            match storage::open_existing_wallet_db(&db_path, network) {
                Ok(db) => {
                    tracing::info!("reopened existing wallet database");
                    let read_db = match storage::open_read_db(&db_path, network) {
                        Ok(read_db) => Some(read_db),
                        Err(_) => {
                            startup_blocked = true;
                            tracing::warn!(
                                "wallet read database unavailable; original data preserved"
                            );
                            None
                        }
                    };
                    (Some(db), read_db)
                }
                Err(_) => {
                    startup_blocked = true;
                    tracing::error!("wallet database unavailable; original data preserved");
                    (None, None)
                }
            }
        } else {
            (None, None)
        };

        let pending_broadcast = manifest
            .get_active()
            .and_then(|active| send::load_pending_broadcast(&data_dir, &active.id));
        let next_proposal_id = pending_broadcast
            .as_ref()
            .map_or(0, |pending| pending.proposal_id.saturating_add(1));
        let mut send_session_id = [0_u8; 32];
        os_rng().fill_bytes(&mut send_session_id);

        Ok(Self {
            startup_blocked,
            network,
            data_dir,
            db: Arc::new(Mutex::new(db)),
            read_db: Arc::new(Mutex::new(read_db)),
            // Native custody may require user presence. Never prompt during
            // application setup and never keep spending authority across a
            // restart; commands load it lazily after an explicit user action.
            seed: Arc::new(Mutex::new(None)),
            seed_store,
            lightwalletd_url: RwLock::new("https://zec.rocks:443".to_string()),
            sync_supervisor: Arc::new(sync::SyncTaskSupervisor::default()),
            syncing: Arc::new(RwLock::new(false)),
            last_known_chain_tip: Arc::new(AtomicU64::new(0)),
            last_sync_error: Arc::new(RwLock::new(None)),
            wallet_transition: Arc::new(Mutex::new(())),
            manifest: Arc::new(Mutex::new(manifest)),
            cleanup_status: Arc::new(Mutex::new(cleanup_status)),
            prover: Arc::new(Mutex::new(None)),
            send_operation: Arc::new(Mutex::new(())),
            pending_proposal: Arc::new(Mutex::new(None)),
            pending_broadcast: Arc::new(Mutex::new(pending_broadcast)),
            proposal_counter: Arc::new(AtomicU32::new(next_proposal_id)),
            send_session_id,
        })
    }

    pub async fn is_initialized(&self) -> bool {
        self.read_db.lock().await.is_some()
    }

    /// Get the DB path for the active wallet
    pub async fn active_db_path(&self) -> PathBuf {
        let manifest = self.manifest.lock().await;
        if let Some(active) = manifest.get_active() {
            self.data_dir.join(&active.db_filename)
        } else {
            self.data_dir.join("wallet.sqlite")
        }
    }

    /// Get the active wallet ID
    pub async fn active_wallet_id(&self) -> Option<String> {
        let manifest = self.manifest.lock().await;
        manifest.active_wallet_id.clone()
    }

    pub async fn lock_wallet_transition(&self) -> WalletTransitionGuard<'_> {
        WalletTransitionGuard {
            _guard: self.wallet_transition.lock().await,
        }
    }

    pub async fn store_seed_phrase(&self, wallet_id: &str, phrase: &str) -> crate::Result<()> {
        let store = self.seed_store.clone();
        let wallet_id = wallet_id.to_owned();
        let phrase = Zeroizing::new(phrase.to_owned());
        tokio::task::spawn_blocking(move || store.store_seed_phrase(&wallet_id, phrase.as_str()))
            .await
            .map_err(|error| {
                crate::error::Error::KeyError(format!("secure-storage task panicked: {error}"))
            })?
    }

    /// Retrieve and, when necessary, migrate a seed only after proving that its
    /// derived UFVK is the one recorded in the active wallet database.
    pub async fn get_seed_phrase(
        &self,
        _transition: &WalletTransitionGuard<'_>,
        wallet_id: &str,
    ) -> crate::Result<Zeroizing<String>> {
        let active_wallet_id = self
            .active_wallet_id()
            .await
            .ok_or(crate::error::Error::WalletNotInitialized)?;
        if active_wallet_id != wallet_id {
            return Err(crate::error::Error::KeyError(
                "refusing to retrieve custody for a non-active wallet".into(),
            ));
        }

        let expected_ufvk = {
            let db_guard = self.read_db.lock().await;
            match db_guard.as_ref() {
                Some(db) => {
                    let account_id = accounts::ordered_account_ids(db)?
                        .first()
                        .copied()
                        .ok_or_else(|| {
                            crate::error::Error::KeyError(
                                "wallet has no account to validate seed migration".into(),
                            )
                        })?;
                    Some(
                        db.get_account(account_id)
                            .map_err(|error| crate::error::Error::DatabaseError(error.to_string()))?
                            .and_then(|account| account.ufvk().cloned())
                            .ok_or_else(|| {
                                crate::error::Error::KeyError(
                                    "wallet has no viewing key to validate seed migration".into(),
                                )
                            })?
                            .encode(&self.network),
                    )
                }
                None => None,
            }
        };

        let store = self.seed_store.clone();
        let wallet_id = wallet_id.to_owned();
        let network = self.network;
        tokio::task::spawn_blocking(move || {
            if let Some(expected_ufvk) = expected_ufvk {
                store.get_seed_phrase_validated(&wallet_id, |phrase| {
                    let mnemonic = keys::parse_mnemonic(phrase)?;
                    let seed = keys::mnemonic_to_seed(&mnemonic);
                    let derived =
                        keys::derive_usk(secrecy::ExposeSecret::expose_secret(&seed), &network, 0)?
                            .to_unified_full_viewing_key()
                            .encode(&network);
                    if derived == expected_ufvk {
                        Ok(())
                    } else {
                        Err(crate::error::Error::KeyError(
                            "seed phrase does not match this wallet".into(),
                        ))
                    }
                })
            } else {
                tracing::warn!(
                    wallet_id,
                    "wallet database unavailable; revealing native seed without legacy migration"
                );
                store.get_native_seed_phrase(&wallet_id)
            }
        })
        .await
        .map_err(|error| {
            crate::error::Error::KeyError(format!("secure-storage task panicked: {error}"))
        })?
    }

    pub async fn delete_seed_phrase(&self, wallet_id: &str) -> crate::Result<()> {
        let store = self.seed_store.clone();
        let wallet_id = wallet_id.to_owned();
        tokio::task::spawn_blocking(move || store.delete_seed_phrase(&wallet_id))
            .await
            .map_err(|error| {
                crate::error::Error::KeyError(format!("secure-storage task panicked: {error}"))
            })?
    }
}

#[cfg(test)]
mod birthday_error_tests {
    use super::format_birthday_error;
    use std::io;
    use zcash_client_backend::data_api::BirthdayError;

    #[test]
    fn known_birthday_errors_keep_actionable_context() {
        let height_error = u32::try_from(u64::MAX).expect_err("height is out of range");
        let formatted = format_birthday_error(BirthdayError::HeightInvalid(height_error));
        assert!(formatted.starts_with("invalid height: "));
        assert!(formatted.len() > "invalid height: ".len());

        let decode_error = io::Error::new(io::ErrorKind::InvalidData, "bad frontier");
        assert_eq!(
            format_birthday_error(BirthdayError::Decode(decode_error)),
            "decode error: bad frontier",
        );
    }
}
