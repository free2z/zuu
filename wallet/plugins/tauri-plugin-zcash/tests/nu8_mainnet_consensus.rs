//! Mainnet NU8 must be known to the librustzcash this wallet builds against.
//!
//! ZIP 280 activates NU8 on Mainnet at height 3,685,000 with consensus branch
//! ID `0x42E13092`. A librustzcash without that height maps every later block
//! to NU7, so the wallet signs with the NU7 branch ID and every send is
//! rejected after activation (free2z/zuu#1759). The same activation starts
//! ZIP 219 (no new value into the Sapling pool) and ZIP 317 Revision 3 fees.
//!
//! These tests compile with no `zcash_unstable` cfg (CI sets none), so they
//! prove the shipping configuration rather than an opt-in one.

use zcash_primitives::transaction::fees::zip317::{
    FeeRule, P2PKH_STANDARD_INPUT_SIZE, REVISION_3_INPUT_BYTES_PER_ACTION,
};
use zcash_protocol::consensus::{
    BlockHeight, BranchId, MAIN_NETWORK, Network, NetworkUpgrade, Parameters,
};

const NU8_BRANCH_ID: u32 = 0x42e1_3092;
const NU8_MAINNET_ACTIVATION: u32 = 3_685_000;

#[test]
fn nu8_branch_id_parses_as_nu8() {
    assert_eq!(BranchId::try_from(NU8_BRANCH_ID), Ok(BranchId::Nu8));
    assert_eq!(u32::from(BranchId::Nu8), NU8_BRANCH_ID);
}

#[test]
fn mainnet_nu8_activation_height_is_set() {
    assert_eq!(
        MAIN_NETWORK.activation_height(NetworkUpgrade::Nu8),
        Some(BlockHeight::from_u32(NU8_MAINNET_ACTIVATION)),
    );
    assert_eq!(
        Network::MainNetwork.activation_height(NetworkUpgrade::Nu8),
        Some(BlockHeight::from_u32(NU8_MAINNET_ACTIVATION)),
    );
}

#[test]
fn mainnet_branch_switches_to_nu8_at_activation() {
    let at =
        |height: u32| BranchId::for_height(&Network::MainNetwork, BlockHeight::from_u32(height));
    assert_eq!(at(NU8_MAINNET_ACTIVATION - 1), BranchId::Nu7);
    assert_eq!(at(NU8_MAINNET_ACTIVATION), BranchId::Nu8);
    assert_eq!(at(NU8_MAINNET_ACTIVATION + 1_000), BranchId::Nu8);
}

/// The send review compares a proposal's legacy input denominator with the
/// standard schedule at the proposal's own height; the schedule must move at
/// NU8 or a post-activation proposal would be mis-priced.
#[test]
fn standard_fee_rule_moves_to_revision_3_at_nu8() {
    let rule = FeeRule::standard();
    let at = |height: u32| {
        rule.legacy_input_bytes_per_action(&Network::MainNetwork, BlockHeight::from_u32(height))
    };
    assert_eq!(at(NU8_MAINNET_ACTIVATION - 1), P2PKH_STANDARD_INPUT_SIZE);
    assert_eq!(
        at(NU8_MAINNET_ACTIVATION),
        REVISION_3_INPUT_BYTES_PER_ACTION
    );
}
