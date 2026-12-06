use zcash_client_backend::data_api::wallet::{
    ConfirmationsPolicy, CreateErrT, LockRequest, ProposeTransferErrT, SpendingKeys,
    create_proposed_transactions,
    input_selection::{GreedyInputSelector, SpendPolicy},
    propose_transfer,
};
use zcash_client_backend::data_api::{
    InputSource, WalletCommitmentTrees, WalletRead, WalletSummary, WalletWrite,
};
use zcash_client_backend::fees::DustOutputPolicy;
use zcash_client_backend::fees::zip317::SingleOutputChangeStrategy;
use zcash_client_backend::proposal::Proposal;
use zcash_client_backend::util::SystemClock;
use zcash_client_backend::wallet::OvkPolicy;
use zcash_primitives::transaction::{TxVersion, fees::zip317::FeeRule as Zip317FeeRule};
use zcash_proofs::prover::LocalTxProver;
use zcash_protocol::consensus;
use zcash_protocol::{ShieldedPool, TxId};

fn proposal_lock_request() -> Option<LockRequest> {
    // The process-local send state machine already serializes proposal and
    // execution. Preserve the pre-locking API behavior until durable owner and
    // unlock recovery semantics are designed together.
    None
}

fn proposed_transaction_version() -> Option<TxVersion> {
    // Let librustzcash select the consensus transaction version for the target
    // height, matching the behavior before this argument was introduced.
    None
}

/// The one confirmation-depth decision used by proposal construction and the
/// send-all spendable-balance read.
fn confirmations_policy() -> ConfirmationsPolicy {
    ConfirmationsPolicy::default()
}

/// Apply the shared depth decision without making the policy type or value
/// available to orchestration.
pub(super) fn wallet_summary_with_policy<DbT>(
    db: &DbT,
) -> std::result::Result<
    Option<WalletSummary<<DbT as WalletRead>::AccountId>>,
    <DbT as WalletRead>::Error,
>
where
    DbT: WalletRead,
{
    db.get_wallet_summary(confirmations_policy())
}

/// Derive the minimum standard ZIP-317 fee from the fee rule at the height a
/// transaction is expected to be mined. ZIP 2009 makes that marginal fee
/// height-dependent, so a caller must pass the same target height the proposal
/// uses. Returning `None` keeps an impossible future arithmetic overflow on the
/// ordinary error path instead of turning a send request into a process panic.
pub(super) fn standard_minimum_fee(
    params: &impl consensus::Parameters,
    target_height: consensus::BlockHeight,
) -> Option<u64> {
    let rule = Zip317FeeRule::standard();
    (rule.marginal_fee(params, target_height) * rule.grace_actions()).map(u64::from)
}

type NativeSendChangeStrategy<DbT> = SingleOutputChangeStrategy<Zip317FeeRule, DbT>;
type NativeSendProposalError<DbT> = ProposeTransferErrT<
    DbT,
    zcash_client_sqlite::wallet::commitment_tree::Error,
    GreedyInputSelector<DbT>,
    NativeSendChangeStrategy<DbT>,
>;

/// The private production authority for money-affecting proposal policy.
/// Parent orchestration can reach only the behavior-tested fixed and send-all
/// entry points below, never this policy-bearing core or its types.
#[allow(clippy::type_complexity)]
fn propose_with_policy<DbT, ParamsT>(
    db: &mut DbT,
    params: &ParamsT,
    account_id: <DbT as InputSource>::AccountId,
    request: zip321::TransactionRequest,
    spend_policy: &SpendPolicy,
) -> std::result::Result<
    Proposal<Zip317FeeRule, <DbT as InputSource>::NoteRef>,
    NativeSendProposalError<DbT>,
>
where
    DbT: WalletWrite + InputSource<Error = <DbT as WalletRead>::Error>,
    <DbT as InputSource>::NoteRef: Copy + Eq + Ord,
    ParamsT: consensus::Parameters + Clone,
{
    let input_selector = GreedyInputSelector::new();
    let change_strategy = SingleOutputChangeStrategy::new(
        Zip317FeeRule::standard(),
        None,
        ShieldedPool::Orchard,
        DustOutputPolicy::default(),
    );

    propose_transfer::<_, _, _, _, zcash_client_sqlite::wallet::commitment_tree::Error>(
        db,
        params,
        account_id,
        &input_selector,
        &change_strategy,
        request,
        confirmations_policy(),
        spend_policy,
        proposal_lock_request(),
        proposed_transaction_version(),
    )
}

#[allow(clippy::type_complexity)]
fn propose_default<DbT, ParamsT>(
    db: &mut DbT,
    params: &ParamsT,
    account_id: <DbT as InputSource>::AccountId,
    request: zip321::TransactionRequest,
) -> std::result::Result<
    Proposal<Zip317FeeRule, <DbT as InputSource>::NoteRef>,
    NativeSendProposalError<DbT>,
>
where
    DbT: WalletWrite + InputSource<Error = <DbT as WalletRead>::Error>,
    <DbT as InputSource>::NoteRef: Copy + Eq + Ord,
    ParamsT: consensus::Parameters + Clone,
{
    propose_with_policy(db, params, account_id, request, &SpendPolicy::default())
}

#[allow(clippy::type_complexity)]
pub(super) fn propose_fixed_validated<DbT, ParamsT>(
    db: &mut DbT,
    params: &ParamsT,
    account_id: <DbT as InputSource>::AccountId,
    _validated_amount: u64,
    request: zip321::TransactionRequest,
) -> std::result::Result<
    Proposal<Zip317FeeRule, <DbT as InputSource>::NoteRef>,
    NativeSendProposalError<DbT>,
>
where
    DbT: WalletWrite + InputSource<Error = <DbT as WalletRead>::Error>,
    <DbT as InputSource>::NoteRef: Copy + Eq + Ord,
    ParamsT: consensus::Parameters + Clone,
{
    propose_default(db, params, account_id, request)
}

#[allow(clippy::type_complexity)]
pub(super) fn propose_send_all_validated<DbT, ParamsT>(
    db: &mut DbT,
    params: &ParamsT,
    account_id: <DbT as InputSource>::AccountId,
    _validated_amount: u64,
    request: zip321::TransactionRequest,
) -> std::result::Result<
    Proposal<Zip317FeeRule, <DbT as InputSource>::NoteRef>,
    NativeSendProposalError<DbT>,
>
where
    DbT: WalletWrite + InputSource<Error = <DbT as WalletRead>::Error>,
    <DbT as InputSource>::NoteRef: Copy + Eq + Ord,
    ParamsT: consensus::Parameters + Clone,
{
    propose_default(db, params, account_id, request)
}

type NativeSendCreationError<DbT> = CreateErrT<
    DbT,
    std::convert::Infallible,
    Zip317FeeRule,
    std::convert::Infallible,
    <DbT as InputSource>::NoteRef,
>;

/// The private production authority for transaction creation and outgoing
/// viewing-key retention.
#[allow(clippy::type_complexity)]
pub(super) fn create_transactions<DbT, ParamsT>(
    db: &mut DbT,
    params: &ParamsT,
    prover: &LocalTxProver,
    spending_keys: &SpendingKeys,
    proposal: &Proposal<Zip317FeeRule, <DbT as InputSource>::NoteRef>,
) -> std::result::Result<nonempty::NonEmpty<TxId>, NativeSendCreationError<DbT>>
where
    DbT: WalletWrite + WalletCommitmentTrees + InputSource,
    ParamsT: consensus::Parameters + Clone,
{
    create_proposed_transactions::<_, _, std::convert::Infallible, _, std::convert::Infallible, _>(
        db,
        params,
        // Wall-clock time; librustzcash checks it against recipient address
        // expiry-time metadata.
        &SystemClock,
        &mut super::super::os_rng(),
        prover,
        prover,
        spending_keys,
        OvkPolicy::Sender,
        proposal,
        // Preserve the builder-derived expiry height for every proposal step.
        None,
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;
    use transparent::bundle::{OutPoint, TxOut};
    use zcash_client_backend::data_api::Account;
    use zcash_client_backend::data_api::testing::{
        orchard::OrchardPoolTester,
        pool::{ShieldedPoolTester, dsl::TestDsl},
    };
    use zcash_client_backend::data_api::wallet::input_selection::TransparentSpendPolicy;
    use zcash_client_backend::decrypt_transaction;
    use zcash_client_backend::wallet::WalletTransparentOutput;
    use zcash_client_sqlite::testing::{BlockCache, db::TestDbFactory};
    use zcash_keys::keys::transparent::TransparentKeyScope;
    use zcash_protocol::PoolType;
    use zcash_protocol::consensus::default_tx_expiry_delta;
    use zcash_protocol::memo::Memo;
    use zcash_protocol::value::Zatoshis;

    fn payment_request(
        network: &impl consensus::Parameters,
        recipient: &zcash_keys::address::Address,
        amount: u64,
    ) -> zip321::TransactionRequest {
        zip321::TransactionRequest::new(vec![zip321::Payment::without_memo(
            recipient.to_zcash_address(network),
            Zatoshis::const_from_u64(amount),
        )])
        .expect("the independently fixed test payment is valid")
    }

    fn independently_derived_standard_minimum_fee(
        params: &impl consensus::Parameters,
        target_height: consensus::BlockHeight,
    ) -> u64 {
        let rule = Zip317FeeRule::standard();
        u64::from(
            (rule.marginal_fee(params, target_height) * rule.grace_actions())
                .expect("the standard ZIP-317 fee constants fit in the monetary range"),
        )
    }

    #[test]
    fn production_send_boundaries_preserve_pool_depth_fee_and_sender_recovery() {
        const NOTE_VALUE: u64 = 60_000;
        const FIXED_SEND_VALUE: u64 = 10_000;
        const SEND_ALL_VALUE: u64 = 50_000;
        // NU7 never activates on the default test network, so the ZIP 317
        // schedule is the pre-reduction fee at every height. Mainnet at height
        // 1 is the same rate and does not depend on the test chain.
        let fee_height = consensus::BlockHeight::from_u32(1);
        let expected_fee = independently_derived_standard_minimum_fee(
            &consensus::Network::MainNetwork,
            fee_height,
        );
        assert_eq!(
            standard_minimum_fee(&consensus::Network::MainNetwork, fee_height),
            Some(expected_fee)
        );

        let mut st =
            TestDsl::with_sapling_birthday_account(TestDbFactory::default(), BlockCache::new())
                .build::<OrchardPoolTester>();
        let (_, _, _) = st.add_a_single_note_checking_balance(Zatoshis::const_from_u64(NOTE_VALUE));

        let recipient_key = OrchardPoolTester::sk(&[0xf5; 32]);
        let recipient = OrchardPoolTester::sk_default_address(&recipient_key);
        let account = st.get_account();
        let account_id = account.id();
        let network = *st.network();

        let immature = propose_fixed_validated(
            st.wallet_mut(),
            &network,
            account_id,
            FIXED_SEND_VALUE,
            payment_request(&network, &recipient, FIXED_SEND_VALUE),
        );
        assert!(
            immature.is_err(),
            "an externally received Orchard note must not be spendable after one confirmation"
        );

        st.add_empty_blocks(9);
        let proposal = propose_fixed_validated(
            st.wallet_mut(),
            &network,
            account_id,
            FIXED_SEND_VALUE,
            payment_request(&network, &recipient, FIXED_SEND_VALUE),
        )
        .expect("the same Orchard note must be spendable after ten confirmations");
        assert_eq!(proposal.steps().len(), 1);
        assert_eq!(proposal.input_count_in_pool(PoolType::ORCHARD), 1);
        assert_eq!(proposal.input_count_in_pool(PoolType::SAPLING), 0);
        assert_eq!(
            proposal
                .steps()
                .head
                .change_count_in_pool(PoolType::ORCHARD),
            1
        );
        assert_eq!(
            proposal
                .steps()
                .head
                .change_count_in_pool(PoolType::SAPLING),
            0
        );
        assert_eq!(
            u64::from(proposal.steps().head.balance().fee_required()),
            expected_fee
        );

        let send_all_proposal = propose_send_all_validated(
            st.wallet_mut(),
            &network,
            account_id,
            SEND_ALL_VALUE,
            payment_request(&network, &recipient, SEND_ALL_VALUE),
        )
        .expect("the send-all-shaped request must be proposed by the shared boundary");
        assert_eq!(send_all_proposal.input_count_in_pool(PoolType::ORCHARD), 1);
        assert_eq!(
            u64::from(send_all_proposal.steps().head.balance().fee_required()),
            expected_fee
        );
        assert_eq!(
            send_all_proposal
                .steps()
                .head
                .balance()
                .proposed_change()
                .iter()
                .map(|change| u64::from(change.value()))
                .sum::<u64>(),
            0
        );

        let spending_keys = SpendingKeys::from_unified_spending_key(account.usk().clone());
        let prover = LocalTxProver::bundled();
        let recovery_height: consensus::BlockHeight = proposal.min_target_height().into();
        let txids = create_transactions(
            st.wallet_mut(),
            &network,
            &prover,
            &spending_keys,
            &proposal,
        )
        .expect("the production creation boundary must build and persist the transaction");
        let tx = st
            .wallet()
            .get_transaction(txids.head)
            .expect("the test wallet database remains readable")
            .expect("the created transaction is persisted");
        assert_eq!(
            tx.expiry_height(),
            recovery_height
                + default_tx_expiry_delta(consensus::BranchId::for_height(
                    &network,
                    recovery_height
                )),
            "the created transaction must retain the builder-derived expiry height",
        );

        let viewing_keys: HashMap<_, _> =
            [(account_id, account.usk().to_unified_full_viewing_key())]
                .into_iter()
                .collect();
        let decrypted =
            decrypt_transaction(&network, None, Some(recovery_height), &tx, &viewing_keys);
        let mut wallet_output_memos = Vec::new();
        OrchardPoolTester::with_decrypted_pool_memos(&decrypted, |memo| {
            wallet_output_memos.push(
                Memo::try_from(memo).expect("a transaction built by the wallet has a valid memo"),
            );
        });
        assert_eq!(
            wallet_output_memos,
            vec![Memo::Empty, Memo::Empty],
            "the recipient fixture is memo-free, so the other decrypted output proves change is empty",
        );
        let sender_fvk = OrchardPoolTester::test_account_fvk(&st);
        let (_, recovered_recipient, _) =
            OrchardPoolTester::try_output_recovery(&network, recovery_height, &tx, &sender_fvk)
                .expect("the sender OVK must recover the external Orchard output");
        assert_eq!(recovered_recipient, recipient);
    }

    #[test]
    fn production_transparent_spend_shields_change_to_orchard() {
        const UTXO_VALUE: u64 = 60_000;
        const PAYMENT_VALUE: u64 = 10_000;
        const EXPECTED_CHANGE: u64 = 35_000;

        let mut st =
            TestDsl::with_sapling_birthday_account(TestDbFactory::default(), BlockCache::new())
                .build::<OrchardPoolTester>();
        let account = st.get_account();
        let account_id = account.id();
        let network = *st.network();
        let (transparent_recipient, _) = account.usk().default_transparent_address();
        let received_height = st.add_empty_blocks(1);
        let utxo = WalletTransparentOutput::from_parts(
            OutPoint::fake(),
            TxOut::new(
                Zatoshis::const_from_u64(UTXO_VALUE),
                transparent_recipient.script().into(),
            ),
            Some(received_height),
            Some(account_id),
            Some(TransparentKeyScope::EXTERNAL),
            None,
        )
        .expect("the independently constructed transparent UTXO is valid");
        st.wallet_mut()
            .put_received_transparent_utxo(&utxo)
            .expect("the real wallet database accepts the transparent UTXO");
        st.add_empty_blocks(9);

        let spend_policy =
            SpendPolicy::default().with_transparent(TransparentSpendPolicy::any_account_addr());
        let proposal = propose_with_policy(
            st.wallet_mut(),
            &network,
            account_id,
            payment_request(
                &network,
                &zcash_keys::address::Address::from(transparent_recipient),
                PAYMENT_VALUE,
            ),
            &spend_policy,
        )
        .expect("the private production proposal core proposes the mature transparent spend");
        assert_eq!(proposal.input_count_in_pool(PoolType::TRANSPARENT), 1);
        assert_eq!(
            proposal
                .steps()
                .head
                .change_count_in_pool(PoolType::ORCHARD),
            1
        );
        assert_eq!(
            proposal
                .steps()
                .head
                .change_count_in_pool(PoolType::SAPLING),
            0
        );
        assert_eq!(
            proposal
                .steps()
                .head
                .balance()
                .proposed_change()
                .iter()
                .map(|change| u64::from(change.value()))
                .sum::<u64>(),
            EXPECTED_CHANGE
        );
    }
}
