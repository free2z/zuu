//! Explicit, crash-safe import of one preserved legacy ZUULI wallet.
//!
//! Nothing is copied until the operator confirms that exact legacy wallet.
//! The legacy `com.2zinc.zuuli` tree is only ever read. A crash before the
//! import journal is marked committed cannot leave the new identity as the
//! current wallet: startup restores the previous canonical manifest and
//! removes only the staged canonical copies.

use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

use rusqlite::{Connection, OpenFlags};
use sha2::{Digest, Sha256};
use zcash_protocol::consensus::Network;
use zeroize::Zeroizing;

use crate::app_data_migration::{CANONICAL_IDENTIFIER, LEGACY_IDENTIFIER, validate_tree};
use crate::wallet::keychain::{SecureStoreError, SeedStore};
use crate::wallet::keys;
use crate::wallet::manifest::{WalletEntry, WalletManifest};

const JOURNAL_FILENAME: &str = ".zuuli-legacy-import.json";
const JOURNAL_VERSION: u32 = 1;
const SINGLE_WALLET_SELECTOR: &str = "wallet.sqlite";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum ImportStep {
    DatabaseStaged,
    JournalPrecommitted,
    ManifestPublished,
    CustodyReadBack,
}

#[derive(Debug)]
pub(crate) enum Decision {
    Refuse,
    Confirm {
        selector: String,
        keep_separate: bool,
    },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum ImportOutcome {
    Refused,
    Duplicate,
    Imported { wallet_id: String },
}

#[derive(Debug)]
pub(crate) enum ImportError {
    /// Test crash signal. Production hooks do not return it.
    #[cfg(test)]
    Interrupted,
    Failed,
    Uncertain,
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Phase {
    Uncommitted,
    Committed,
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct ImportJournal {
    version: u32,
    phase: Phase,
    generation: String,
    destination_wallet_id: String,
    destination_db_filename: String,
    previous_manifest: WalletManifest,
}

pub(crate) fn import<F>(
    canonical_dir: &Path,
    decision: Decision,
    seed_store: &SeedStore,
    mut hook: F,
) -> Result<ImportOutcome, ImportError>
where
    F: FnMut(ImportStep) -> Result<(), ImportError>,
{
    let Decision::Confirm {
        selector,
        keep_separate,
    } = decision
    else {
        return Ok(ImportOutcome::Refused);
    };
    if selector.is_empty() || selector.len() > 128 {
        return Err(ImportError::Failed);
    }

    let legacy_dir = legacy_sibling(canonical_dir)?;
    validate_tree(&legacy_dir).map_err(|_| ImportError::Failed)?;
    let legacy_before = directory_fingerprint(&legacy_dir)?;
    let mut manifest = WalletManifest::load(canonical_dir).map_err(|_| ImportError::Failed)?;
    let candidate = select_wallet(&legacy_dir, &selector)?;
    if let Some(custody_id) = candidate.custody_id.as_deref() {
        let phrase = read_legacy_phrase(&legacy_dir, custody_id)?;
        if phrase_matches(&phrase, &candidate.accounts).is_err() {
            return Err(ImportError::Failed);
        }
    }
    let duplicate = conflicts(canonical_dir, &manifest, &candidate)?;
    if duplicate && !keep_separate {
        verify_legacy_unchanged(&legacy_dir, &legacy_before)?;
        return Ok(ImportOutcome::Duplicate);
    }
    if duplicate && candidate.custody_id.is_none() {
        return Err(ImportError::Failed);
    }

    let destination_id = destination_id(&manifest, &candidate, duplicate)?;
    let destination_db = format!("wallet_{destination_id}.sqlite");
    if manifest
        .wallets
        .iter()
        .any(|wallet| wallet.db_filename == destination_db)
        || canonical_dir.join(&destination_db).exists()
    {
        return Err(ImportError::Failed);
    }

    let previous_manifest = manifest.clone();
    let mut prepared =
        WalletManifest::prepare_wallet(candidate.name.clone(), candidate.birthday_height);
    prepared.id = destination_id.clone();
    prepared.db_filename = destination_db.clone();
    prepared.backup_required = false;
    if let Err(error) = stage_database(canonical_dir, &legacy_dir, &candidate, &destination_db) {
        let _ = remove_staged_copy(canonical_dir, &destination_db);
        return Err(error);
    }
    step(&mut hook, ImportStep::DatabaseStaged)?;
    let journal = ImportJournal {
        version: JOURNAL_VERSION,
        phase: Phase::Uncommitted,
        generation: prepared.created_at.clone(),
        destination_wallet_id: destination_id.clone(),
        destination_db_filename: destination_db.clone(),
        previous_manifest: previous_manifest.clone(),
    };
    if let Err(error) = write_journal(canonical_dir, &journal) {
        let _ = remove_staged_copy(canonical_dir, &destination_db);
        let _ = remove_regular(&canonical_dir.join(JOURNAL_FILENAME));
        return Err(error);
    }
    step(&mut hook, ImportStep::JournalPrecommitted)?;
    verify_legacy_unchanged(&legacy_dir, &legacy_before)?;

    match manifest.commit_wallet(canonical_dir, prepared) {
        Ok(true) => {}
        Ok(false) => return Err(ImportError::Uncertain),
        Err(_) => {
            let _ = recover_uncommitted(canonical_dir);
            return Err(ImportError::Failed);
        }
    }
    step(&mut hook, ImportStep::ManifestPublished)?;

    if let Some(custody_id) = candidate.custody_id.as_deref() {
        let phrase = read_legacy_phrase(&legacy_dir, custody_id)?;
        if phrase_matches(&phrase, &candidate.accounts).is_err()
            || seed_store
                .store_seed_phrase(&destination_id, phrase.as_str())
                .is_err()
        {
            let _ = recover_uncommitted(canonical_dir);
            return Err(ImportError::Failed);
        }
    }
    verify_legacy_unchanged(&legacy_dir, &legacy_before)?;
    let mut committed = journal;
    committed.phase = Phase::Committed;
    write_journal(canonical_dir, &committed)?;
    step(&mut hook, ImportStep::CustodyReadBack)?;
    remove_regular(&canonical_dir.join(JOURNAL_FILENAME)).map_err(|_| ImportError::Failed)?;
    verify_legacy_unchanged(&legacy_dir, &legacy_before)?;
    Ok(ImportOutcome::Imported {
        wallet_id: destination_id,
    })
}

/// Roll back an import that died before its journal was committed.
///
/// Returns whether the canonical manifest was rewritten. The legacy tree is
/// not opened for writing.
pub(crate) fn recover_uncommitted(canonical_dir: &Path) -> std::io::Result<bool> {
    let Some(journal) = read_journal(canonical_dir)? else {
        return Ok(false);
    };
    if journal.phase == Phase::Committed {
        remove_regular(&canonical_dir.join(JOURNAL_FILENAME))?;
        return Ok(false);
    }
    journal.previous_manifest.validate()?;
    let mut manifest = WalletManifest::load(canonical_dir)?;
    let rewritten = if !same_manifest(&manifest, &journal.previous_manifest) {
        match manifest.restore_previous(canonical_dir, &journal.previous_manifest)? {
            true => true,
            false => {
                return Err(std::io::Error::other(
                    "legacy import rollback durability is uncertain",
                ));
            }
        }
    } else {
        false
    };
    if !journal
        .previous_manifest
        .wallets
        .iter()
        .any(|wallet| wallet.db_filename == journal.destination_db_filename)
    {
        remove_staged_copy(canonical_dir, &journal.destination_db_filename)?;
    }
    remove_regular(&canonical_dir.join(JOURNAL_FILENAME))?;
    Ok(rewritten)
}

fn step<F>(hook: &mut F, import_step: ImportStep) -> Result<(), ImportError>
where
    F: FnMut(ImportStep) -> Result<(), ImportError>,
{
    hook(import_step)
}

fn legacy_sibling(canonical_dir: &Path) -> Result<PathBuf, ImportError> {
    let parent = canonical_dir.parent().ok_or(ImportError::Failed)?;
    if canonical_dir.file_name().and_then(|name| name.to_str()) != Some(CANONICAL_IDENTIFIER) {
        return Err(ImportError::Failed);
    }
    let legacy = parent.join(LEGACY_IDENTIFIER);
    if legacy.parent() != Some(parent) {
        return Err(ImportError::Failed);
    }
    Ok(legacy)
}

struct Candidate {
    legacy_id: Option<String>,
    name: String,
    birthday_height: Option<u64>,
    source_db: String,
    custody_id: Option<String>,
    accounts: Vec<(u32, String)>,
    fingerprints: Vec<String>,
}

fn select_wallet(legacy_dir: &Path, selector: &str) -> Result<Candidate, ImportError> {
    let manifest_path = legacy_dir.join("wallets.json");
    if file_is_regular(&manifest_path)? {
        let manifest = read_manifest(&manifest_path)?;
        let entry = manifest
            .wallets
            .iter()
            .find(|wallet| wallet.id == selector)
            .ok_or(ImportError::Failed)?;
        if !single_component(&entry.db_filename) {
            return Err(ImportError::Failed);
        }
        return candidate_from_entry(legacy_dir, entry);
    }
    if selector != SINGLE_WALLET_SELECTOR || !file_is_regular(&legacy_dir.join(selector))? {
        return Err(ImportError::Failed);
    }
    let custody_id = single_custody_id(legacy_dir)?;
    let accounts = read_accounts(&legacy_dir.join(SINGLE_WALLET_SELECTOR))?;
    Ok(Candidate {
        legacy_id: None,
        name: "Legacy wallet".to_owned(),
        birthday_height: None,
        source_db: SINGLE_WALLET_SELECTOR.to_owned(),
        custody_id,
        fingerprints: fingerprints_of(&accounts),
        accounts,
    })
}

fn candidate_from_entry(legacy_dir: &Path, entry: &WalletEntry) -> Result<Candidate, ImportError> {
    let accounts = read_accounts(&legacy_dir.join(&entry.db_filename))?;
    let custody_id =
        if file_is_regular(&legacy_dir.join(".seeds").join(format!("{}.enc", entry.id)))? {
            Some(entry.id.clone())
        } else if legacy_dir.join(".seeds").exists() {
            return Err(ImportError::Failed);
        } else {
            None
        };
    Ok(Candidate {
        legacy_id: Some(entry.id.clone()),
        name: entry.name.clone(),
        birthday_height: entry.birthday_height,
        source_db: entry.db_filename.clone(),
        custody_id,
        fingerprints: fingerprints_of(&accounts),
        accounts,
    })
}

fn conflicts(
    canonical_dir: &Path,
    manifest: &WalletManifest,
    candidate: &Candidate,
) -> Result<bool, ImportError> {
    if manifest.wallets.iter().any(|wallet| {
        candidate
            .legacy_id
            .as_ref()
            .is_some_and(|id| wallet.id == *id)
    }) {
        return Ok(true);
    }
    let mut seen = std::collections::HashSet::new();
    for fingerprint in &candidate.fingerprints {
        if !seen.insert(fingerprint.clone()) {
            return Err(ImportError::Failed);
        }
    }
    for wallet in &manifest.wallets {
        let accounts = read_accounts(&canonical_dir.join(&wallet.db_filename))?;
        for fingerprint in fingerprints_of(&accounts) {
            if seen.contains(&fingerprint) {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

fn destination_id(
    manifest: &WalletManifest,
    candidate: &Candidate,
    duplicate: bool,
) -> Result<String, ImportError> {
    if !duplicate
        && let Some(id) = candidate.custody_id.as_deref()
        && canonical_uuid(id)
        && manifest.wallets.iter().all(|wallet| wallet.id != id)
    {
        Ok(id.to_owned())
    } else {
        Ok(uuid::Uuid::new_v4().to_string())
    }
}

fn stage_database(
    canonical_dir: &Path,
    legacy_dir: &Path,
    candidate: &Candidate,
    destination_db: &str,
) -> Result<(), ImportError> {
    let mut names = vec![candidate.source_db.clone()];
    for suffix in ["-wal", "-shm"] {
        let name = format!("{}{suffix}", candidate.source_db);
        if file_is_regular(&legacy_dir.join(&name))? {
            names.push(name);
        }
    }
    let observations = names
        .iter()
        .map(|name| observe(&legacy_dir.join(name)))
        .collect::<Result<Vec<_>, _>>()?;
    for (name, observation) in names.iter().zip(&observations) {
        let suffix = name.strip_prefix(&candidate.source_db).unwrap_or("");
        copy_new(
            &legacy_dir.join(name),
            &canonical_dir.join(format!("{destination_db}{suffix}")),
            observation,
        )?;
    }
    for (name, observation) in names.iter().zip(&observations) {
        if observe(&legacy_dir.join(name))? != *observation {
            let _ = remove_staged_copy(canonical_dir, destination_db);
            return Err(ImportError::Failed);
        }
    }
    Ok(())
}

fn read_legacy_phrase(
    legacy_dir: &Path,
    custody_id: &str,
) -> Result<Zeroizing<String>, ImportError> {
    match SeedStore::read_legacy_encrypted_seed(legacy_dir, custody_id) {
        Ok(phrase) => Ok(phrase),
        Err(SecureStoreError::NotFound | SecureStoreError::Corrupt | SecureStoreError::Locked) => {
            Err(ImportError::Failed)
        }
        Err(_) => Err(ImportError::Failed),
    }
}

fn phrase_matches(phrase: &str, accounts: &[(u32, String)]) -> Result<(), ImportError> {
    let mnemonic = keys::parse_mnemonic(phrase).map_err(|_| ImportError::Failed)?;
    let seed = keys::mnemonic_to_seed(&mnemonic);
    for (index, expected) in accounts {
        let spending = keys::derive_usk(
            secrecy::ExposeSecret::expose_secret(&seed),
            &Network::MainNetwork,
            *index,
        )
        .map_err(|_| ImportError::Failed)?;
        let actual = spending
            .to_unified_full_viewing_key()
            .encode(&Network::MainNetwork)
            .map_err(|_| ImportError::Failed)?;
        if actual != *expected {
            return Err(ImportError::Failed);
        }
    }
    Ok(())
}

fn read_accounts(path: &Path) -> Result<Vec<(u32, String)>, ImportError> {
    let snapshot = Snapshot::new()?;
    let name = path
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or(ImportError::Failed)?;
    let observation = observe(path)?;
    copy_new(path, &snapshot.path.join(name), &observation)?;
    for suffix in ["-wal", "-shm"] {
        let sidecar = path.with_file_name(format!("{name}{suffix}"));
        if file_is_regular(&sidecar)? {
            let sidecar_name = format!("{name}{suffix}");
            let observation = observe(&sidecar)?;
            copy_new(&sidecar, &snapshot.path.join(&sidecar_name), &observation)?;
        }
    }
    if observe(path)? != observation {
        return Err(ImportError::Failed);
    }
    let connection = Connection::open_with_flags(
        snapshot.path.join(name),
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )
    .map_err(|_| ImportError::Failed)?;
    connection
        .pragma_update(None, "query_only", true)
        .map_err(|_| ImportError::Failed)?;
    let integrity: String = connection
        .query_row("PRAGMA quick_check", [], |row| row.get(0))
        .map_err(|_| ImportError::Failed)?;
    if integrity != "ok" {
        return Err(ImportError::Failed);
    }
    let mut columns = connection
        .prepare("PRAGMA table_info(accounts)")
        .map_err(|_| ImportError::Failed)?;
    let names: Vec<String> = columns
        .query_map([], |row| row.get(1))
        .map_err(|_| ImportError::Failed)?
        .collect::<Result<_, _>>()
        .map_err(|_| ImportError::Failed)?;
    if !names.iter().any(|column| column == "ufvk") {
        return Err(ImportError::Failed);
    }
    let account_column = if names.iter().any(|column| column == "id") {
        "id"
    } else if names.iter().any(|column| column == "account") {
        "account"
    } else {
        return Err(ImportError::Failed);
    };
    let mut statement = connection
        .prepare(&format!(
            "SELECT {account_column}, ufvk FROM accounts ORDER BY {account_column}"
        ))
        .map_err(|_| ImportError::Failed)?;
    let rows: Vec<(i64, Option<String>)> = statement
        .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
        .map_err(|_| ImportError::Failed)?
        .collect::<Result<_, _>>()
        .map_err(|_| ImportError::Failed)?;
    if rows.is_empty() {
        return Err(ImportError::Failed);
    }
    let mut accounts = Vec::with_capacity(rows.len());
    for (account_id, encoded) in rows {
        let index = u32::try_from(account_id).map_err(|_| ImportError::Failed)?;
        let encoded = encoded.ok_or(ImportError::Failed)?;
        zcash_keys::keys::UnifiedFullViewingKey::decode(&Network::MainNetwork, &encoded)
            .map_err(|_| ImportError::Failed)?;
        accounts.push((index, encoded));
    }
    Ok(accounts)
}

fn fingerprints_of(accounts: &[(u32, String)]) -> Vec<String> {
    accounts
        .iter()
        .map(|(_, encoded)| {
            let mut hasher = Sha256::new();
            hasher.update(b"ZUULI legacy UFVK fingerprint v1\0");
            hasher.update(encoded.as_bytes());
            hasher
                .finalize()
                .iter()
                .map(|byte| format!("{byte:02x}"))
                .collect()
        })
        .collect()
}

fn single_custody_id(legacy_dir: &Path) -> Result<Option<String>, ImportError> {
    let seeds = legacy_dir.join(".seeds");
    if !seeds.exists() {
        return Ok(None);
    }
    if !file_is_regular(&seeds.join("salt"))? {
        return Err(ImportError::Failed);
    }
    let mut found = None;
    for item in fs::read_dir(&seeds).map_err(|_| ImportError::Failed)? {
        let item = item.map_err(|_| ImportError::Failed)?;
        let name = item
            .file_name()
            .into_string()
            .map_err(|_| ImportError::Failed)?;
        if name == "salt" {
            continue;
        }
        let Some(stem) = name.strip_suffix(".enc") else {
            return Err(ImportError::Failed);
        };
        if !single_component(stem) || !file_is_regular(&item.path())? || found.is_some() {
            return Err(ImportError::Failed);
        }
        found = Some(stem.to_owned());
    }
    Ok(found)
}

#[derive(Clone, PartialEq, Eq)]
struct Observation {
    len: u64,
    hash: [u8; 32],
}

fn observe(path: &Path) -> Result<Observation, ImportError> {
    let metadata = fs::symlink_metadata(path).map_err(|_| ImportError::Failed)?;
    if !metadata.file_type().is_file() || metadata.file_type().is_symlink() {
        return Err(ImportError::Failed);
    }
    let mut file = File::open(path).map_err(|_| ImportError::Failed)?;
    let mut hasher = Sha256::new();
    let mut buffer = [0u8; 64 * 1024];
    loop {
        let read = file.read(&mut buffer).map_err(|_| ImportError::Failed)?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(Observation {
        len: metadata.len(),
        hash: hasher.finalize().into(),
    })
}

fn copy_new(source: &Path, destination: &Path, expected: &Observation) -> Result<(), ImportError> {
    if destination.exists() {
        return Err(ImportError::Failed);
    }
    let bytes = fs::read(source).map_err(|_| ImportError::Failed)?;
    let mut hasher = Sha256::new();
    hasher.update(&bytes);
    if bytes.len() as u64 != expected.len || <[u8; 32]>::from(hasher.finalize()) != expected.hash {
        return Err(ImportError::Failed);
    }
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut output = options.open(destination).map_err(|_| ImportError::Failed)?;
    output.write_all(&bytes).map_err(|_| ImportError::Failed)?;
    output.sync_all().map_err(|_| ImportError::Failed)?;
    Ok(())
}

fn write_journal(canonical_dir: &Path, journal: &ImportJournal) -> Result<(), ImportError> {
    if journal.version != JOURNAL_VERSION || !canonical_uuid(&journal.destination_wallet_id) {
        return Err(ImportError::Failed);
    }
    let expected = format!("wallet_{}.sqlite", journal.destination_wallet_id);
    if journal.destination_db_filename != expected {
        return Err(ImportError::Failed);
    }
    journal
        .previous_manifest
        .validate()
        .map_err(|_| ImportError::Failed)?;
    let bytes = serde_json::to_vec_pretty(journal).map_err(|_| ImportError::Failed)?;
    let temp = canonical_dir.join(format!(".zuuli-legacy-import-{}.tmp", uuid::Uuid::new_v4()));
    let write = (|| -> std::io::Result<()> {
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&temp)?;
        file.write_all(&bytes)?;
        file.sync_all()?;
        fs::rename(&temp, canonical_dir.join(JOURNAL_FILENAME))?;
        #[cfg(unix)]
        File::open(canonical_dir)?.sync_all()?;
        Ok(())
    })();
    if write.is_err() {
        let _ = fs::remove_file(temp);
    }
    write.map_err(|_| ImportError::Failed)
}

fn read_journal(canonical_dir: &Path) -> std::io::Result<Option<ImportJournal>> {
    let path = canonical_dir.join(JOURNAL_FILENAME);
    match fs::symlink_metadata(&path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error),
        Ok(metadata) if metadata.file_type().is_file() && !metadata.file_type().is_symlink() => {
            let journal: ImportJournal = serde_json::from_slice(&fs::read(path)?)
                .map_err(|error| std::io::Error::new(std::io::ErrorKind::InvalidData, error))?;
            if journal.version != JOURNAL_VERSION {
                return Err(std::io::Error::new(
                    std::io::ErrorKind::InvalidData,
                    "unsupported legacy import journal",
                ));
            }
            Ok(Some(journal))
        }
        Ok(_) => Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            "legacy import journal is not a regular file",
        )),
    }
}

fn remove_staged_copy(canonical_dir: &Path, db_filename: &str) -> std::io::Result<()> {
    if !single_component(db_filename) {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            "staged import database name is unsafe",
        ));
    }
    for suffix in ["", "-wal", "-shm"] {
        remove_regular(&canonical_dir.join(format!("{db_filename}{suffix}")))?;
    }
    Ok(())
}

fn remove_regular(path: &Path) -> std::io::Result<()> {
    match fs::symlink_metadata(path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error),
        Ok(metadata) if metadata.file_type().is_file() && !metadata.file_type().is_symlink() => {
            fs::remove_file(path)
        }
        Ok(_) => Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            "import cleanup target is not a regular file",
        )),
    }
}

fn read_manifest(path: &Path) -> Result<WalletManifest, ImportError> {
    let manifest: WalletManifest =
        serde_json::from_slice(&fs::read(path).map_err(|_| ImportError::Failed)?)
            .map_err(|_| ImportError::Failed)?;
    manifest.validate().map_err(|_| ImportError::Failed)?;
    Ok(manifest)
}

fn file_is_regular(path: &Path) -> Result<bool, ImportError> {
    match fs::symlink_metadata(path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(_) => Err(ImportError::Failed),
        Ok(metadata) if metadata.file_type().is_file() && !metadata.file_type().is_symlink() => {
            Ok(true)
        }
        Ok(_) => Err(ImportError::Failed),
    }
}

fn same_manifest(left: &WalletManifest, right: &WalletManifest) -> bool {
    left.active_wallet_id == right.active_wallet_id
        && left.wallets.len() == right.wallets.len()
        && left
            .wallets
            .iter()
            .zip(&right.wallets)
            .all(|(left, right)| {
                left.id == right.id
                    && left.name == right.name
                    && left.db_filename == right.db_filename
                    && left.birthday_height == right.birthday_height
                    && left.created_at == right.created_at
                    && left.backup_required == right.backup_required
            })
}

fn canonical_uuid(value: &str) -> bool {
    uuid::Uuid::parse_str(value).is_ok_and(|parsed| parsed.hyphenated().to_string() == value)
}

fn single_component(value: &str) -> bool {
    matches!(
        Path::new(value).components().collect::<Vec<_>>().as_slice(),
        [std::path::Component::Normal(name)] if name.to_str() == Some(value)
    )
}

fn directory_fingerprint(root: &Path) -> Result<Vec<(PathBuf, Observation)>, ImportError> {
    let mut files = Vec::new();
    let mut pending = vec![root.to_owned()];
    while let Some(path) = pending.pop() {
        let metadata = fs::symlink_metadata(&path).map_err(|_| ImportError::Failed)?;
        if metadata.file_type().is_symlink() {
            return Err(ImportError::Failed);
        }
        if metadata.is_dir() {
            for entry in fs::read_dir(&path).map_err(|_| ImportError::Failed)? {
                pending.push(entry.map_err(|_| ImportError::Failed)?.path());
            }
        } else if metadata.is_file() {
            let relative = path
                .strip_prefix(root)
                .map_err(|_| ImportError::Failed)?
                .to_owned();
            files.push((relative, observe(&path)?));
        } else {
            return Err(ImportError::Failed);
        }
    }
    files.sort_by(|left, right| left.0.cmp(&right.0));
    Ok(files)
}

fn verify_legacy_unchanged(
    legacy_dir: &Path,
    before: &[(PathBuf, Observation)],
) -> Result<(), ImportError> {
    validate_tree(legacy_dir).map_err(|_| ImportError::Failed)?;
    if directory_fingerprint(legacy_dir)? != before {
        return Err(ImportError::Failed);
    }
    Ok(())
}

struct Snapshot {
    path: PathBuf,
}

impl Snapshot {
    fn new() -> Result<Self, ImportError> {
        let path =
            std::env::temp_dir().join(format!("zuuli-legacy-import-{}", uuid::Uuid::new_v4()));
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            let mut builder = fs::DirBuilder::new();
            builder.mode(0o700);
            builder.create(&path).map_err(|_| ImportError::Failed)?;
        }
        #[cfg(not(unix))]
        fs::create_dir(&path).map_err(|_| ImportError::Failed)?;
        Ok(Self { path })
    }
}

impl Drop for Snapshot {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.path);
    }
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;
    use std::sync::{Arc, Mutex};

    use bip0039::Mnemonic;
    use chacha20poly1305::aead::{Aead, KeyInit};
    use chacha20poly1305::{ChaCha20Poly1305, Key, Nonce};

    use super::*;
    use crate::wallet::keychain::SecureStore;

    const CURRENT: &str = "00000000-0000-4000-8000-0000000000aa";
    const LEGACY_KEPT: &str = "00000000-0000-4000-8000-0000000000b2";
    const LEGACY_DUP: &str = "00000000-0000-4000-8000-0000000000c3";

    struct MemoryStore {
        records: Mutex<HashMap<String, String>>,
    }

    impl SecureStore for MemoryStore {
        fn store(
            &self,
            wallet_id: &str,
            phrase: &str,
        ) -> std::result::Result<(), SecureStoreError> {
            self.records
                .lock()
                .expect("test store")
                .insert(wallet_id.to_owned(), phrase.to_owned());
            Ok(())
        }

        fn get(&self, wallet_id: &str) -> std::result::Result<Zeroizing<String>, SecureStoreError> {
            self.records
                .lock()
                .expect("test store")
                .get(wallet_id)
                .cloned()
                .map(Zeroizing::new)
                .ok_or(SecureStoreError::NotFound)
        }

        fn delete(&self, wallet_id: &str) -> std::result::Result<(), SecureStoreError> {
            self.records
                .lock()
                .expect("test store")
                .remove(wallet_id)
                .map(|_| ())
                .ok_or(SecureStoreError::NotFound)
        }
    }

    struct TestTree {
        root: PathBuf,
    }

    impl TestTree {
        fn new() -> Self {
            let root = std::env::temp_dir()
                .join(format!("zuuli-legacy-import-test-{}", uuid::Uuid::new_v4()));
            fs::create_dir(&root).expect("test root");
            Self { root }
        }

        fn canonical(&self) -> PathBuf {
            self.root.join(CANONICAL_IDENTIFIER)
        }

        fn legacy(&self) -> PathBuf {
            self.root.join(LEGACY_IDENTIFIER)
        }
    }

    impl Drop for TestTree {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.root);
        }
    }

    fn phrase_and_ufvk(entropy: u8) -> (String, String) {
        let mnemonic: Mnemonic = Mnemonic::from_entropy(vec![entropy; 32]).expect("test mnemonic");
        let seed = mnemonic.to_seed("");
        let ufvk = keys::derive_usk(&seed, &Network::MainNetwork, 0)
            .expect("test key")
            .to_unified_full_viewing_key()
            .encode(&Network::MainNetwork)
            .expect("encode ufvk");
        (mnemonic.phrase().to_owned(), ufvk)
    }

    fn create_db(path: &Path, ufvk: &str) {
        let connection = Connection::open(path).expect("test db");
        connection
            .execute_batch(
                "CREATE TABLE accounts (
                    id INTEGER PRIMARY KEY,
                    name TEXT,
                    ufvk TEXT
                );",
            )
            .expect("schema");
        connection
            .execute(
                "INSERT INTO accounts (id, name, ufvk) VALUES (0, 'secret account', ?1)",
                [ufvk],
            )
            .expect("row");
    }

    fn write_seed(legacy: &Path, wallet_id: &str, phrase: &str) {
        let seeds = legacy.join(".seeds");
        fs::create_dir_all(&seeds).expect("seeds");
        let salt_path = seeds.join("salt");
        let salt = if salt_path.exists() {
            fs::read(&salt_path).expect("salt")
        } else {
            vec![9u8; 32]
        };
        let cipher = ChaCha20Poly1305::new(Key::from_slice(&salt));
        let hash = Sha256::digest(wallet_id.as_bytes());
        let ciphertext = cipher
            .encrypt(Nonce::from_slice(&hash[..12]), phrase.as_bytes())
            .expect("encrypt");
        fs::write(&salt_path, salt).expect("write salt");
        fs::write(seeds.join(format!("{wallet_id}.enc")), ciphertext).expect("write enc");
    }

    fn entry(id: &str, name: &str) -> WalletEntry {
        WalletEntry {
            id: id.to_owned(),
            name: name.to_owned(),
            db_filename: format!("wallet_{id}.sqlite"),
            birthday_height: Some(2_500_000),
            created_at: "2020-01-01T00:00:00Z".to_owned(),
            backup_required: false,
        }
    }

    fn write_manifest(dir: &Path, wallets: Vec<WalletEntry>, active: &str) {
        let manifest = WalletManifest {
            wallets,
            active_wallet_id: Some(active.to_owned()),
        };
        fs::write(
            dir.join("wallets.json"),
            serde_json::to_vec_pretty(&manifest).expect("manifest"),
        )
        .expect("write manifest");
    }

    fn file_snapshot(root: &Path) -> Vec<(PathBuf, Vec<u8>)> {
        fn visit(base: &Path, path: &Path, output: &mut Vec<(PathBuf, Vec<u8>)>) {
            for entry in fs::read_dir(path).expect("read") {
                let entry = entry.expect("entry");
                let path = entry.path();
                if entry.file_type().expect("type").is_dir() {
                    visit(base, &path, output);
                } else {
                    output.push((
                        path.strip_prefix(base).expect("relative").to_owned(),
                        fs::read(&path).expect("bytes"),
                    ));
                }
            }
        }
        let mut output = Vec::new();
        visit(root, root, &mut output);
        output.sort_by(|left, right| left.0.cmp(&right.0));
        output
    }

    fn seed_store() -> (SeedStore, Arc<MemoryStore>) {
        let backend = Arc::new(MemoryStore {
            records: Mutex::new(HashMap::new()),
        });
        let store = SeedStore::new(PathBuf::from("unused-canonical-seed-dir"), backend.clone());
        (store, backend)
    }

    struct Fixture {
        tree: TestTree,
        kept_phrase: String,
    }

    fn sample_tree() -> Fixture {
        let tree = TestTree::new();
        fs::create_dir(tree.canonical()).expect("canonical");
        fs::create_dir(tree.legacy()).expect("legacy");
        let (_current_phrase, current_ufvk) = phrase_and_ufvk(4);
        let (kept_phrase, kept_ufvk) = phrase_and_ufvk(5);
        let (dup_phrase, dup_ufvk) = phrase_and_ufvk(6);
        create_db(
            &tree.canonical().join(format!("wallet_{CURRENT}.sqlite")),
            &current_ufvk,
        );
        create_db(
            &tree.legacy().join(format!("wallet_{LEGACY_KEPT}.sqlite")),
            &kept_ufvk,
        );
        create_db(
            &tree.legacy().join(format!("wallet_{LEGACY_DUP}.sqlite")),
            &dup_ufvk,
        );
        create_db(
            &tree.canonical().join(format!("wallet_{LEGACY_DUP}.sqlite")),
            &dup_ufvk,
        );
        write_manifest(
            &tree.canonical(),
            vec![entry(CURRENT, "Current"), entry(LEGACY_DUP, "Already")],
            CURRENT,
        );
        write_manifest(
            &tree.legacy(),
            vec![
                entry(LEGACY_KEPT, "Kept secret name"),
                entry(LEGACY_DUP, "Duplicate secret name"),
            ],
            LEGACY_KEPT,
        );
        write_seed(&tree.legacy(), LEGACY_KEPT, &kept_phrase);
        write_seed(&tree.legacy(), LEGACY_DUP, &dup_phrase);
        Fixture { tree, kept_phrase }
    }

    #[test]
    fn confirm_imports_only_the_named_wallet_and_preserves_the_legacy_tree() {
        let fixture = sample_tree();
        let legacy_before = file_snapshot(&fixture.tree.legacy());
        let canonical_before = file_snapshot(&fixture.tree.canonical());
        let (store, backend) = seed_store();
        let canonical = fixture.tree.canonical();

        let unknown = import(
            &canonical,
            Decision::Confirm {
                selector: "00000000-0000-4000-8000-0000000000ff".into(),
                keep_separate: false,
            },
            &store,
            |_| Ok(()),
        );
        assert!(unknown.is_err());
        assert_eq!(file_snapshot(&fixture.tree.legacy()), legacy_before);
        assert_eq!(file_snapshot(&canonical), canonical_before);

        let duplicate = import(
            &canonical,
            Decision::Confirm {
                selector: LEGACY_DUP.into(),
                keep_separate: false,
            },
            &store,
            |_| Ok(()),
        )
        .expect("duplicate is a result");
        assert_eq!(duplicate, ImportOutcome::Duplicate);
        assert!(backend.records.lock().expect("store").is_empty());
        assert_eq!(file_snapshot(&fixture.tree.legacy()), legacy_before);
        assert_eq!(file_snapshot(&canonical), canonical_before);

        let separate = import(
            &canonical,
            Decision::Confirm {
                selector: LEGACY_DUP.into(),
                keep_separate: true,
            },
            &store,
            |_| Ok(()),
        )
        .expect("separate copy");
        let ImportOutcome::Imported {
            wallet_id: separate_id,
        } = separate
        else {
            panic!("duplicate resolution must copy under a new id");
        };
        assert_ne!(separate_id, LEGACY_DUP);
        assert_eq!(file_snapshot(&fixture.tree.legacy()), legacy_before);
        let separated = WalletManifest::load(&canonical).expect("manifest");
        assert!(separated.wallets.iter().any(|wallet| wallet.id == CURRENT));
        assert!(
            separated
                .wallets
                .iter()
                .any(|wallet| wallet.id == LEGACY_DUP)
        );
        assert!(
            separated
                .wallets
                .iter()
                .any(|wallet| wallet.id == separate_id)
        );

        let imported = import(
            &canonical,
            Decision::Confirm {
                selector: LEGACY_KEPT.into(),
                keep_separate: false,
            },
            &store,
            |_| Ok(()),
        )
        .expect("import");
        assert_eq!(
            imported,
            ImportOutcome::Imported {
                wallet_id: LEGACY_KEPT.into(),
            }
        );
        assert_eq!(file_snapshot(&fixture.tree.legacy()), legacy_before);
        let manifest = WalletManifest::load(&canonical).expect("manifest");
        assert_eq!(manifest.active_wallet_id.as_deref(), Some(LEGACY_KEPT));
        assert!(manifest.wallets.iter().any(|wallet| wallet.id == CURRENT));
        assert!(
            manifest
                .wallets
                .iter()
                .any(|wallet| wallet.id == LEGACY_KEPT)
        );
        assert_eq!(
            backend
                .records
                .lock()
                .expect("store")
                .get(LEGACY_KEPT)
                .map(String::as_str),
            Some(fixture.kept_phrase.as_str())
        );
        assert!(
            !canonical
                .join(format!("wallet_{LEGACY_DUP}.sqlite-wal"))
                .exists()
        );
        let copied =
            fs::read(canonical.join(format!("wallet_{LEGACY_KEPT}.sqlite"))).expect("copy");
        let source = fs::read(
            fixture
                .tree
                .legacy()
                .join(format!("wallet_{LEGACY_KEPT}.sqlite")),
        )
        .expect("source");
        assert_eq!(copied, source);
        assert!(!canonical.join(JOURNAL_FILENAME).exists());
    }

    #[test]
    fn refuse_leaves_both_trees_as_they_were() {
        let fixture = sample_tree();
        let legacy_before = file_snapshot(&fixture.tree.legacy());
        let canonical_before = file_snapshot(&fixture.tree.canonical());
        let (store, backend) = seed_store();

        let outcome = import(&fixture.tree.canonical(), Decision::Refuse, &store, |_| {
            panic!("refuse must not reach a write step")
        })
        .expect("refuse");

        assert_eq!(outcome, ImportOutcome::Refused);
        assert!(backend.records.lock().expect("store").is_empty());
        assert_eq!(file_snapshot(&fixture.tree.legacy()), legacy_before);
        assert_eq!(file_snapshot(&fixture.tree.canonical()), canonical_before);
        assert_eq!(
            WalletManifest::load(&fixture.tree.canonical())
                .expect("manifest")
                .active_wallet_id
                .as_deref(),
            Some(CURRENT)
        );
    }

    #[test]
    fn crash_between_steps_does_not_leave_a_half_written_current_wallet() {
        let fixture = sample_tree();
        let legacy_before = file_snapshot(&fixture.tree.legacy());
        let (store, backend) = seed_store();
        let canonical = fixture.tree.canonical();

        let interrupted = import(
            &canonical,
            Decision::Confirm {
                selector: LEGACY_KEPT.into(),
                keep_separate: false,
            },
            &store,
            |step| {
                if step == ImportStep::ManifestPublished {
                    Err(ImportError::Interrupted)
                } else {
                    Ok(())
                }
            },
        );
        assert!(matches!(interrupted, Err(ImportError::Interrupted)));
        assert_eq!(file_snapshot(&fixture.tree.legacy()), legacy_before);
        assert!(backend.records.lock().expect("store").is_empty());
        let published = WalletManifest::load(&canonical).expect("published manifest");
        assert_eq!(published.active_wallet_id.as_deref(), Some(LEGACY_KEPT));

        let _state =
            crate::wallet::WalletState::new(canonical.clone(), Network::MainNetwork, store.clone())
                .expect("startup");
        let recovered = WalletManifest::load(&canonical).expect("recovered manifest");
        assert_eq!(recovered.active_wallet_id.as_deref(), Some(CURRENT));
        assert!(
            !recovered
                .wallets
                .iter()
                .any(|wallet| wallet.id == LEGACY_KEPT)
        );
        assert!(!canonical.join(JOURNAL_FILENAME).exists());
        assert!(
            !canonical
                .join(format!("wallet_{LEGACY_KEPT}.sqlite"))
                .exists()
        );
        assert_eq!(file_snapshot(&fixture.tree.legacy()), legacy_before);

        let journal_case = sample_tree();
        let legacy_before = file_snapshot(&journal_case.tree.legacy());
        let (store, _) = seed_store();
        let canonical = journal_case.tree.canonical();
        let between_journal = import(
            &canonical,
            Decision::Confirm {
                selector: LEGACY_KEPT.into(),
                keep_separate: false,
            },
            &store,
            |step| {
                if step == ImportStep::JournalPrecommitted {
                    Err(ImportError::Interrupted)
                } else {
                    Ok(())
                }
            },
        );
        assert!(matches!(between_journal, Err(ImportError::Interrupted)));
        assert_eq!(
            WalletManifest::load(&canonical)
                .expect("manifest")
                .active_wallet_id
                .as_deref(),
            Some(CURRENT)
        );
        assert!(canonical.join(JOURNAL_FILENAME).exists());
        assert!(!recover_uncommitted(&canonical).expect("recover staged import"));
        assert!(!canonical.join(JOURNAL_FILENAME).exists());
        assert!(
            !canonical
                .join(format!("wallet_{LEGACY_KEPT}.sqlite"))
                .exists()
        );
        assert_eq!(
            WalletManifest::load(&canonical)
                .expect("manifest")
                .active_wallet_id
                .as_deref(),
            Some(CURRENT)
        );
        assert_eq!(file_snapshot(&journal_case.tree.legacy()), legacy_before);
    }
}
