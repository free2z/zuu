"""Durable, non-financial dispositions for malformed ``buy_2z`` memos."""
import codecs
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from django.contrib import admin
from django.core.management import call_command
from django.core.management.base import CommandError

from dj.apps.events.models import Event
from dj.apps.g12f.management.commands.credit_creators import (
    PURCHASE_ACTION,
)
from dj.apps.tuzis.admin import ZecMemoDispositionAdmin
from dj.apps.tuzis.models import ZecCreditReceipt, ZecMemoDisposition
from dj.apps.tuzis.zec import (
    DISPOSITION_POOLS,
    ZecMemoDispositionConflict,
    canonical_disposition_note,
    record_zec_memo_disposition,
    record_zec_memo_observation,
)
from zcashrpc.wallet_sqlite_client import Client as WalletSQLiteClient


_COMMAND = "dj.apps.g12f.management.commands.credit_creators"
RATE = Decimal("90000.0000")


def test_wallet_adapter_pools_are_dispositionable():
    """Every wallet pool can be durably identified if its memo is malformed."""
    adapter_pools = {pool for _table, _index, pool in WalletSQLiteClient._POOLS}
    assert adapter_pools <= DISPOSITION_POOLS


def _memo_hex(payload):
    return codecs.encode(json.dumps(payload).encode("ascii"), "hex").decode()


def _malformed_purchase_memo(username="buyer"):
    return codecs.encode(
        f'{{"act": "{PURCHASE_ACTION}", "id": "{username}"'.encode(
            "ascii"
        ),
        "hex",
    ).decode()


def _note(txid, amount="0.50000000", *, pool="sapling", output_index=0,
          memo=None):
    return {
        "txid": txid,
        "amount": float(Decimal(amount)),
        "amountZat": int(Decimal(amount) * 10 ** 8),
        "pool": pool,
        "output_index": output_index,
        "memo": memo or _malformed_purchase_memo(),
    }


class FakeWallet:
    dummy = False
    pending_notes = []

    def __init__(self, notes):
        self.notes = notes

    def recieved_by(self, addr):
        return list(self.notes)


@pytest.fixture
def wallet(mocker):
    def install(notes):
        mocker.patch(f"{_COMMAND}.Client", lambda: FakeWallet(notes))

    return install


@pytest.fixture(autouse=True)
def fixed_rate(mocker):
    mocker.patch(f"{_COMMAND}.current_tuzis_per_zec", return_value=RATE)


def _balance(creator):
    creator.refresh_from_db(fields=["tuzis"])
    return creator.tuzis


def _record(txid, *, pool="sapling", output_index=0,
            amount="0.50000000", decision="ignore", reason="reviewed",
            operator="ops", yes=True):
    args = [
        txid,
        "--pool", pool,
        "--output-index", str(output_index),
        "--amount-zec", amount,
        "--decision", decision,
        "--reason", reason,
        "--operator", operator,
    ]

    if yes:
        args.append("--yes")
    call_command("dispose_zec_memo", *args, no_color=True)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "decision", [
        ZecMemoDisposition.NOT_PURCHASE,
        ZecMemoDisposition.IGNORE,
    ],
)
def test_disposition_clears_the_page_without_becoming_money(
        creator_factory, wallet, capsys, decision):
    """A handled note leaves the signal, but never creates financial state."""
    buyer = creator_factory(username="buyer", tuzis=Decimal("5"))
    txid = "a1" * 32
    wallet([_note(txid)])

    call_command("credit_creators", no_color=True)
    first = capsys.readouterr().out
    assert "CREDITING BLOCKED" in first
    assert "cycle ok" in first
    assert not ZecCreditReceipt.objects.exists()
    assert _balance(buyer) == Decimal("5")

    _record(txid, decision=decision)
    command_output = capsys.readouterr().out
    assert "no 2Z were issued or changed" in command_output
    assert ZecCreditReceipt.objects.count() == 0
    assert not Event.objects.filter(type="BOUGHT_TUZI").exists()

    wallet([_note(txid)])
    call_command("credit_creators", no_color=True)
    second = capsys.readouterr().out
    assert txid not in second
    assert "CREDITING BLOCKED" not in second
    assert "credit_creators: cycle ok" in second
    assert _balance(buyer) == Decimal("5")

    disposition = ZecMemoDisposition.objects.get()
    assert disposition.txid == txid
    assert disposition.pool == "sapling"
    assert disposition.output_index == 0
    assert disposition.amount_zec == Decimal("0.50000000")
    assert disposition.classification == "unparseable_buy_2z"
    assert disposition.decision == decision
    assert disposition.operator == "ops"
    assert disposition.reason == "reviewed"


@pytest.mark.django_db
def test_same_transaction_pool_and_output_keys_are_independent(
        wallet, capsys):
    """Sapling/Orchard and pool-local output indices never collapse."""
    txid = "b2" * 32
    notes = [
        _note(txid, pool="sapling", output_index=0,
              memo=_malformed_purchase_memo("first")),
        _note(txid, pool="orchard", output_index=0,
              memo=_malformed_purchase_memo("second")),
        _note(txid, pool="sapling", output_index=1,
              memo=_malformed_purchase_memo("third")),
    ]
    wallet(notes)

    call_command("credit_creators", no_color=True)
    capsys.readouterr()
    _record(txid, pool="sapling", output_index=0)
    capsys.readouterr()
    call_command("credit_creators", no_color=True)
    out = capsys.readouterr().out

    assert "sapling:0" not in out
    assert "orchard:0" in out
    assert "sapling:1" in out
    assert ZecMemoDisposition.objects.count() == 3
    assert ZecMemoDisposition.objects.filter(decision__isnull=True).count() == 2
    assert "CREDITING BLOCKED" in out


@pytest.mark.django_db
def test_repeating_the_same_record_is_idempotent_but_a_change_is_refused(
        capsys):
    txid = "c3" * 32

    record_zec_memo_observation(
        txid=txid, pool="sapling", output_index=0,
        amount_zec=Decimal("0.50000000"))
    _record(txid, decision="ignore", reason="same decision")
    capsys.readouterr()
    _record(txid, decision="ignore", reason="same decision")
    repeated = capsys.readouterr().out
    assert "ALREADY RECORDED" in repeated
    assert ZecMemoDisposition.objects.count() == 1

    with pytest.raises(CommandError, match="already has decision"):
        _record(txid, decision="not_purchase", reason="different decision")
    assert ZecMemoDisposition.objects.get().decision == "ignore"
    assert ZecMemoDisposition.objects.get().reason == "same decision"


@pytest.mark.django_db
def test_disposition_requires_exact_positive_zec_units_and_dry_run_writes_nothing(
        capsys):
    txid = "d4" * 32
    record_zec_memo_observation(
        txid=txid, pool="sapling", output_index=0,
        amount_zec=Decimal("0.00000001"))
    _record(txid, amount="0.00000001", yes=False)
    dry_run = capsys.readouterr().out
    assert "WOULD RECORD" in dry_run
    assert "0.00000001" in dry_run
    assert ZecMemoDisposition.objects.get().decision is None

    with pytest.raises(CommandError, match="at most 8 decimal places"):
        _record(txid, amount="0.000000001")
    assert ZecMemoDisposition.objects.get().decision is None


@pytest.mark.django_db
def test_operator_cannot_preseed_an_unobserved_note():
    with pytest.raises(CommandError, match="has not been observed"):
        _record("f6" * 32)
    assert not ZecMemoDisposition.objects.exists()


@pytest.mark.django_db
def test_observations_are_durable_beyond_log_cap_and_paginated(
        wallet, capsys):
    notes = [_note(f"{index:064x}") for index in range(105)]
    wallet(notes)

    call_command("credit_creators", no_color=True)
    first = capsys.readouterr().out
    assert "105 unparseable buy_2z note(s)" in first
    assert first.count("carries 0.50000000 ZEC") == 100
    assert ZecMemoDisposition.objects.filter(decision__isnull=True).count() == 105

    first_seen = ZecMemoDisposition.objects.get(txid="0" * 64).created_at
    call_command("credit_creators", no_color=True)
    capsys.readouterr()
    assert ZecMemoDisposition.objects.filter(decision__isnull=True).count() == 105
    assert ZecMemoDisposition.objects.get(txid="0" * 64).created_at == first_seen

    call_command(
        "dispose_zec_memo", "--limit", "2",
        "--offset", "103", no_color=True,
    )
    listed = capsys.readouterr().out
    assert "Showing 104-105 of 105" in listed
    assert ("0000000000000000000000000000000000000000000000000000000000000068"
            in listed)

    _record("0" * 62 + "68")
    capsys.readouterr()
    assert ZecMemoDisposition.objects.filter(decision__isnull=True).count() == 104


def test_disposition_identity_requires_explicit_supported_aliases():
    assert canonical_disposition_note({
        "txid": "AB" * 32, "note_pool": "orchard", "outindex": 2,
    }) == ("ab" * 32, "orchard", 2)
    assert canonical_disposition_note({
        "txid": "cd" * 32, "pool": "sapling", "output_index": 0,
    }) == ("cd" * 32, "sapling", 0)

    with pytest.raises(ValueError, match="output index"):
        canonical_disposition_note({
            "txid": "ef" * 32, "pool": "sapling",
        })
    with pytest.raises(ValueError, match="output index"):
        canonical_disposition_note({
            "txid": "ef" * 32, "pool": "sapling", "output_index": 0.0,
        })


@pytest.mark.django_db
def test_missing_index_cannot_be_suppressed_by_resolved_index_zero(
        wallet, capsys):
    txid = "12" * 32
    indexed = _note(txid, output_index=0)
    wallet([indexed])
    call_command("credit_creators", no_color=True)
    capsys.readouterr()
    _record(txid)
    capsys.readouterr()

    missing_index = _note(txid)
    del missing_index["output_index"]
    wallet([missing_index])
    call_command("credit_creators", no_color=True)
    out = capsys.readouterr().out
    assert "unusable wallet identity" in out
    assert "CREDITING BLOCKED" in out
    assert "cycle ok" in out
    assert ZecMemoDisposition.objects.count() == 1


@pytest.mark.django_db
def test_bad_amount_or_identity_fails_closed_without_raw_payload(
        wallet, capsys):
    invalid_amount = _note("34" * 32)
    invalid_amount["amountZat"] = "not-an-integer"
    invalid_identity = _note("not-a-transaction-id")
    wallet([invalid_amount, invalid_identity])

    # A corrupt authoritative amount is a wallet adapter failure, not a
    # successfully scanned cycle with a usable display-float substitute.
    with pytest.raises(CommandError, match='could not be credited'):
        call_command("credit_creators", no_color=True)
    out = capsys.readouterr().out
    assert "CREDITING BLOCKED" in out
    assert "cycle ok" not in out
    assert "not-an-integer" not in out
    assert "buyer" not in out
    assert not ZecMemoDisposition.objects.exists()
    assert not ZecCreditReceipt.objects.exists()


def test_native_zatoshis_override_rounded_display_float():
    from dj.apps.g12f.management.commands.credit_creators import parse_amount
    assert parse_amount({'amount': 20999999.12345678, 'amountZat': 2099999912345679}) == Decimal('20999999.12345679')
    assert parse_amount({'amount': '0.00000001'}) == Decimal('0.00000001')


@pytest.mark.parametrize('invalid', [True, '1', None, -1, 2100000000000001])
def test_invalid_native_amount_cannot_fall_back_to_display_value(invalid):
    from dj.apps.g12f.management.commands.credit_creators import parse_amount
    assert parse_amount({'amount': 1.0, 'amountZat': invalid}) is None


@pytest.mark.django_db
def test_zero_value_malformed_purchase_memo_never_arms_an_unclearable_page(
        wallet, capsys):
    """A 0-value note moved no ZEC; it cannot be dispositioned, so no page.

    A zero-valued shielded output carrying a memo is valid on chain and the
    public receive address accepts it. A disposition row requires a positive
    amount, so paging on one would open a CRITICAL incident that no operator
    action can ever close. A 1-zatoshi note, by contrast, is real money and
    must still page -- and be clearable.
    """
    zero = _note("a0" * 32)
    zero["amount"] = 0.0
    zero["amountZat"] = 0
    dust = _note("a1" * 32, amount="0.00000001")
    wallet([zero])

    call_command("credit_creators", no_color=True)
    out = capsys.readouterr().out
    assert "CREDITING BLOCKED" not in out
    assert "no ZEC arrived" in out
    assert "cycle ok" in out
    assert not ZecMemoDisposition.objects.exists()
    assert not ZecCreditReceipt.objects.exists()

    wallet([zero, dust])
    call_command("credit_creators", no_color=True)
    out = capsys.readouterr().out
    assert "CREDITING BLOCKED" in out
    row = ZecMemoDisposition.objects.get()
    assert row.txid == "a1" * 32
    _record("a1" * 32, amount="0.00000001")
    capsys.readouterr()
    call_command("credit_creators", no_color=True)
    assert "CREDITING BLOCKED" not in capsys.readouterr().out


@pytest.mark.django_db
def test_helper_refuses_credited_manually_without_a_receipt():
    """The write helper holds the receipt invariant even without the command."""
    txid = "a2" * 32
    record_zec_memo_observation(
        txid=txid, pool="sapling", output_index=0,
        amount_zec=Decimal("0.50000000"))
    with pytest.raises(ValueError, match="canonical same-note"):
        record_zec_memo_disposition(
            txid=txid, pool="sapling", output_index=0,
            amount_zec=Decimal("0.50000000"),
            decision=ZecMemoDisposition.CREDITED_MANUALLY,
            operator="ops", reason="bypassing the command")
    assert ZecMemoDisposition.objects.get().decision is None


@pytest.mark.django_db
def test_non_indexed_same_amount_notes_never_share_a_disposition(
        wallet, capsys):
    """A synthetic index zero cannot retire two distinct malformed notes."""
    txid = "45" * 32
    notes = [
        _note(txid, output_index=0, memo=_malformed_purchase_memo("first")),
        _note(txid, output_index=0, memo=_malformed_purchase_memo("second")),
    ]
    for note in notes:
        note["output_index_reliable"] = False
    wallet(notes)

    call_command("credit_creators", no_color=True)
    out = capsys.readouterr().out

    assert "could not be durably identified" in out
    assert "CREDITING BLOCKED" in out
    assert "cycle ok" in out
    assert not ZecMemoDisposition.objects.exists()

    # Once the adapter reports real pool-local indices, both observations get
    # independent durable identities even though their amounts still match.
    for index, note in enumerate(notes):
        note["output_index"] = index
        note["output_index_reliable"] = True
    wallet(notes)
    call_command("credit_creators", no_color=True)
    capsys.readouterr()
    assert set(ZecMemoDisposition.objects.values_list("output_index", flat=True)) == {0, 1}


@pytest.mark.django_db
def test_resolution_does_not_suppress_later_parseable_purchase(
        creator_factory, wallet, capsys):
    buyer = creator_factory(username="buyer", tuzis=Decimal("0"))
    txid = "56" * 32
    malformed = _note(txid)
    wallet([malformed])
    call_command("credit_creators", no_color=True)
    capsys.readouterr()
    with pytest.raises(CommandError, match="canonical same-note"):
        _record(txid, decision="credited_manually")
    capsys.readouterr()

    wallet([_note(
        txid, memo=_memo_hex({"act": PURCHASE_ACTION, "id": "buyer"}),
    )])
    call_command("credit_creators", no_color=True)
    out = capsys.readouterr().out
    assert "ACTION=buy_2z" in out
    assert ZecCreditReceipt.objects.count() == 1
    assert _balance(buyer) > 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    "receipt_changes", [
        {"amount_zec": Decimal("0.40000000")},
        {"pool": "orchard"},
        {"output_index": 1},
        {"backfilled": True},
    ],
)
def test_credited_manually_requires_exact_non_backfilled_receipt(
        creator_factory, receipt_changes):
    """A near-match receipt cannot authorize an audit-only disposition."""
    buyer = creator_factory(username="receipt-proof-buyer", tuzis=Decimal("0"))
    txid = "9b" * 32
    record_zec_memo_observation(
        txid=txid, pool="sapling", output_index=0,
        amount_zec=Decimal("0.50000000"))
    receipt = dict(
        txid=txid,
        pool="sapling",
        output_index=0,
        creator=buyer,
        amount_zec=Decimal("0.50000000"),
        tuzis_credited=Decimal("45000.000"),
        tuzis_per_zec=RATE,
        backfilled=False,
    )
    receipt.update(receipt_changes)
    ZecCreditReceipt.objects.create(**receipt)

    with pytest.raises(CommandError, match="canonical same-note"):
        _record(txid, decision="credited_manually")
    assert ZecMemoDisposition.objects.get().decision is None


@pytest.mark.django_db
def test_exact_receipt_makes_manual_disposition_idempotent_and_blocks_recredit(
        creator_factory, wallet, capsys):
    """A proven manual credit can be recorded and replayed without reissue."""
    buyer = creator_factory(username="manual-proof-buyer", tuzis=Decimal("7"))
    txid = "9c" * 32
    wallet([_note(txid)])
    call_command("credit_creators", no_color=True)
    capsys.readouterr()
    ZecCreditReceipt.objects.create(
        txid=txid,
        pool="sapling",
        output_index=0,
        creator=buyer,
        amount_zec=Decimal("0.50000000"),
        tuzis_credited=Decimal("45000.000"),
        tuzis_per_zec=RATE,
        backfilled=False,
    )

    _record(txid, decision="credited_manually")
    _record(txid, decision="credited_manually")
    assert ZecMemoDisposition.objects.get().decision == "credited_manually"
    before = _balance(buyer)

    wallet([_note(
        txid, memo=_memo_hex({"act": PURCHASE_ACTION, "id": buyer.username}),
    )])
    call_command("credit_creators", no_color=True)
    capsys.readouterr()
    assert ZecCreditReceipt.objects.count() == 1
    assert _balance(buyer) == before


@pytest.mark.django_db(transaction=True)
def test_two_database_connections_have_one_observation_and_one_resolution():
    txid = "78" * 32

    def observe():
        from django.db import close_old_connections, connection
        close_old_connections()
        try:
            return record_zec_memo_observation(
                txid=txid, pool="sapling", output_index=0,
                amount_zec=Decimal("0.50000000"))
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        observed = list(pool.map(lambda _unused: observe(), range(2)))
    assert len(observed) == 2
    assert ZecMemoDisposition.objects.count() == 1

    def resolve(decision):
        from django.db import close_old_connections, connection
        close_old_connections()
        try:
            return record_zec_memo_disposition(
                txid=txid, pool="sapling", output_index=0,
                amount_zec=Decimal("0.50000000"), decision=decision,
                operator=decision, reason=f"reason-{decision}")
        except Exception as exc:  # assert the authoritative result below
            return exc
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        resolved = list(pool.map(resolve, ("ignore", "not_purchase")))
    assert sum(isinstance(result, tuple) and result[1] for result in resolved) == 1
    assert sum(isinstance(result, ZecMemoDispositionConflict) for result in resolved) == 1
    row = ZecMemoDisposition.objects.get()
    assert row.decision in {"ignore", "not_purchase"}
    assert row.operator == row.decision
    assert row.reason == f"reason-{row.decision}"


@pytest.mark.django_db
def test_empty_purchase_identity_pages_without_crediting(
        creator_factory, wallet, capsys):
    """A malformed recipient identity is never treated as a credit target."""
    creator = creator_factory(username="not-the-empty-identity",
                              tuzis=Decimal("5"))
    txid = "e5" * 32
    wallet([_note(
        txid,
        memo=_memo_hex({"act": PURCHASE_ACTION, "id": ""}),
    )])

    call_command("credit_creators", no_color=True)
    out = capsys.readouterr().out
    assert "missing or invalid recipient identity" in out
    assert "CREDITING BLOCKED" in out
    assert not ZecCreditReceipt.objects.exists()
    assert _balance(creator) == Decimal("5")


def test_disposition_admin_is_read_only():
    model_admin = ZecMemoDispositionAdmin(ZecMemoDisposition, admin.site)
    assert model_admin.has_add_permission(None) is False
    assert model_admin.has_change_permission(None) is False
    assert model_admin.has_delete_permission(None) is False


@pytest.mark.django_db
@pytest.mark.parametrize('decision', ['ignore', 'not_purchase'])
def test_acknowledged_unknown_note_then_hydration_uses_normal_credit(
        creator_factory, wallet, capsys, decision):
    """`ignore`/`not_purchase` on an unavailable note only acknowledge it.

    No ZEC went anywhere, so once the full transaction hydrates into a valid
    purchase it follows normal, idempotent receipt issuance -- exactly once.
    """
    buyer = creator_factory(username='recovered-buyer', tuzis=Decimal('5'))
    unknown = _note('bc' * 32, memo='')
    unknown.update(memo='', memo_available=False)
    valid = _note('bd' * 32, memo=_memo_hex({'act': 'buy_2z', 'id': buyer.username}))
    wallet([unknown, valid, unknown])
    call_command('credit_creators', no_color=True)
    assert 'CREDITING BLOCKED' in capsys.readouterr().out
    assert ZecMemoDisposition.objects.get(txid=unknown['txid']).classification == 'transaction_unavailable'
    assert ZecCreditReceipt.objects.filter(txid=valid['txid']).count() == 1
    assert not ZecCreditReceipt.objects.filter(txid=unknown['txid']).exists()
    _record(unknown['txid'], decision=decision)
    wallet([unknown])
    call_command('credit_creators', no_color=True)
    assert 'CREDITING BLOCKED' not in capsys.readouterr().out
    hydrated = dict(unknown, memo_available=True,
                    memo=_memo_hex({'act': 'buy_2z', 'id': buyer.username}))
    wallet([hydrated, valid, hydrated])
    call_command('credit_creators', no_color=True)
    wallet([valid, hydrated])
    call_command('credit_creators', no_color=True)
    assert ZecCreditReceipt.objects.filter(txid=unknown['txid']).count() == 1
    assert ZecCreditReceipt.objects.count() == 2


def _refunded_unknown_note(buyer, wallet, capsys, txid='be' * 32):
    """Unknown observation -> recorded refund; returns the hydrated note."""
    unknown = _note(txid, memo='')
    unknown.update(memo='', memo_available=False)
    wallet([unknown])
    call_command('credit_creators', no_color=True)
    assert 'CREDITING BLOCKED' in capsys.readouterr().out
    _record(txid, decision='refunded', reason='ZEC returned to payer')
    wallet([unknown])
    call_command('credit_creators', no_color=True)
    assert 'CREDITING BLOCKED' not in capsys.readouterr().out
    return dict(unknown, memo_available=True,
                memo=_memo_hex({'act': 'buy_2z', 'id': buyer.username}))


@pytest.mark.django_db
def test_refunded_unknown_note_is_never_issued_after_hydration(
        creator_factory, wallet, capsys):
    """Unknown -> refunded -> valid hydrated buy_2z -> repeated cycles: no 2Z.

    The refund is terminal. A later valid purchase of the same buyer still
    credits normally, and the original disposition evidence is unchanged.
    """
    buyer = creator_factory(username='refunded-buyer', tuzis=Decimal('5'))
    hydrated = _refunded_unknown_note(buyer, wallet, capsys)
    valid = _note('bf' * 32, memo=_memo_hex({'act': 'buy_2z', 'id': buyer.username}))
    before = ZecMemoDisposition.objects.values().get(txid=hydrated['txid'])
    for notes in ([hydrated, valid], [valid, hydrated], [hydrated]):
        wallet(notes)
        call_command('credit_creators', no_color=True)
        out = capsys.readouterr().out
        assert 'was refunded' in out
        assert 'CREDITING BLOCKED' not in out
    assert not ZecCreditReceipt.objects.filter(txid=hydrated['txid']).exists()
    assert ZecCreditReceipt.objects.filter(txid=valid['txid']).count() == 1
    assert _balance(buyer) == Decimal('5') + Decimal('45000.000')
    assert Event.objects.filter(type='BOUGHT_TUZI').count() == 1
    assert ZecMemoDisposition.objects.values().get(txid=hydrated['txid']) == before


@pytest.mark.django_db
def test_direct_legacy_helpers_refuse_refunded_note_and_write_nothing(
        creator_factory, wallet, capsys, monkeypatch):
    """credit_zec_purchase and its instant helper honour the refund too."""
    from dj.apps.tuzis.zec import (
        RefundedZecNote, credit_zec_purchase, credit_zec_purchase_instantly,
        instant_credit_policy,
    )
    buyer = creator_factory(username='direct-refund', tuzis=Decimal('5'))
    hydrated = _refunded_unknown_note(buyer, wallet, capsys)
    kwargs = dict(creator=buyer, txid=hydrated['txid'], output_index=0,
                  pool='sapling', amount_zec=Decimal('0.5'),
                  tuzis_per_zec=RATE, memo=hydrated['memo'],
                  memo_plain=json.dumps({'act': 'buy_2z', 'id': buyer.username}),
                  confirmations=3)
    with pytest.raises(RefundedZecNote):
        credit_zec_purchase(**kwargs)
    # Same note, wallet spelling of the identity differs only in case.
    with pytest.raises(RefundedZecNote):
        credit_zec_purchase(**dict(kwargs, txid=hydrated['txid'].upper(),
                                   pool='SAPLING'))
    monkeypatch.setenv('ZEC_INSTANT_CREDIT_MAX_ZATOSHI', '100000000')
    monkeypatch.setenv('ZEC_INSTANT_CREDIT_DAILY_MAX_ZATOSHI', '100000000')
    with pytest.raises(RefundedZecNote):
        credit_zec_purchase_instantly(
            amount_zat=50_000_000, policy=instant_credit_policy(),
            **dict(kwargs, confirmations=0))
    assert not ZecCreditReceipt.objects.exists()
    assert _balance(buyer) == Decimal('5')
    assert not Event.objects.filter(type='BOUGHT_TUZI').exists()
    # A different output of the same transaction is a different note.
    receipt = credit_zec_purchase(**dict(kwargs, output_index=1))
    assert receipt.output_index == 1


@pytest.mark.django_db
def test_refund_cannot_be_recorded_after_same_note_issuance(creator_factory):
    """The decision side of the boundary: issued first means never refunded."""
    buyer = creator_factory(username='issued-first', tuzis=Decimal('5'))
    txid = 'c0' * 32
    record_zec_memo_observation(
        txid=txid, pool='sapling', output_index=0,
        amount_zec=Decimal('0.50000000'),
        classification=ZecMemoDisposition.TRANSACTION_UNAVAILABLE)
    ZecCreditReceipt.objects.create(
        txid=txid, pool='sapling', output_index=0, creator=buyer,
        amount_zec=Decimal('0.50000000'), tuzis_credited=Decimal('45000.000'),
        tuzis_per_zec=RATE)
    with pytest.raises(CommandError, match='already has a 2Z issuance'):
        _record(txid, decision='refunded')
    assert ZecMemoDisposition.objects.get(txid=txid).decision is None
    _record(txid, decision='ignore', reason='refund ref; escalated')
    assert ZecMemoDisposition.objects.get(txid=txid).decision == 'ignore'


@pytest.mark.django_db(transaction=True)
def test_refund_decision_and_issuance_serialize_on_one_note(creator_factory):
    """An issuance in flight holds the per-note lock; a refund waits, then refuses."""
    import threading

    from django.db import close_old_connections, connection, transaction

    from dj.apps.tuzis.zec import (
        RefundedZecNote, credit_zec_purchase, take_note_disposition_lock,
    )
    buyer = creator_factory(username='serialized-buyer', tuzis=Decimal('5'))
    txid = 'c1' * 32
    identity = dict(txid=txid, pool='sapling', output_index=0,
                    amount_zec=Decimal('0.50000000'))
    record_zec_memo_observation(
        **identity, classification=ZecMemoDisposition.TRANSACTION_UNAVAILABLE)
    locked, release = threading.Event(), threading.Event()
    outcome = {}

    def issuer():
        close_old_connections()
        try:
            with transaction.atomic():
                take_note_disposition_lock(txid, 'sapling', 0)
                locked.set()
                release.wait(10)
                outcome['receipt'] = credit_zec_purchase(
                    creator=buyer, txid=txid, output_index=0, pool='sapling',
                    amount_zec=Decimal('0.5'), tuzis_per_zec=RATE)
        finally:
            connection.close()

    def refunder():
        close_old_connections()
        try:
            outcome['refund'] = record_zec_memo_disposition(
                **identity, decision='refunded', operator='ops', reason='r')
        except Exception as exc:  # asserted below
            outcome['refund'] = exc
        finally:
            connection.close()

    first = threading.Thread(target=issuer)
    first.start()
    assert locked.wait(10)
    second = threading.Thread(target=refunder)
    second.start()
    second.join(0.5)
    assert second.is_alive(), 'refund decision must wait for the issuing transaction'
    release.set()
    first.join(10)
    second.join(10)
    assert outcome['receipt'].txid == txid
    assert isinstance(outcome['refund'], ValueError)
    assert ZecMemoDisposition.objects.get(txid=txid).decision is None

    # And the other order: refunded first, the issuer is refused afterwards.
    other = dict(identity, txid='c2' * 32)
    record_zec_memo_observation(
        **other, classification=ZecMemoDisposition.TRANSACTION_UNAVAILABLE)
    record_zec_memo_disposition(**other, decision='refunded',
                                operator='ops', reason='r')
    with pytest.raises(RefundedZecNote):
        credit_zec_purchase(creator=buyer, txid=other['txid'], output_index=0,
                            pool='sapling', amount_zec=Decimal('0.5'),
                            tuzis_per_zec=RATE)
    assert ZecCreditReceipt.objects.filter(txid__in=[txid, other['txid']]).count() == 1


@pytest.mark.django_db
def test_refunded_note_gets_no_pending_notice_when_its_memo_hydrates(
        creator_factory, wallet, capsys, mocker):
    """A young hydrated note that was refunded is never announced as coming."""
    from dj.apps.tuzis.models import ZecPendingNotice
    buyer = creator_factory(username='quiet-refund', tuzis=Decimal('5'))
    hydrated = _refunded_unknown_note(buyer, wallet, capsys)
    young = dict(hydrated, confirmations=0)
    holding = FakeWallet([])
    holding.pending_notes = [young]
    mocker.patch(f"{_COMMAND}.Client", lambda: holding)
    call_command('credit_creators', no_color=True)
    capsys.readouterr()
    assert not ZecPendingNotice.objects.exists()
    assert not Event.objects.filter(type='ZEC_PENDING').exists()
    assert not ZecCreditReceipt.objects.exists()


@pytest.mark.django_db
def test_refund_is_refused_once_page_funding_is_recorded(creator_factory):
    """A funded page and a refund of the same payment would pay twice."""
    from dj.apps.g12f.models import zPage
    from dj.apps.g12f.models.transaction import Transaction
    owner = creator_factory(username='page-owner')
    page = zPage.objects.create(creator=owner, title='t', free2zaddr='pagefund1')
    txid = 'c5' * 32
    record_zec_memo_observation(
        txid=txid, pool='sapling', output_index=0,
        amount_zec=Decimal('0.50000000'),
        classification=ZecMemoDisposition.PAGE_TARGET_NOT_FOUND)
    Transaction.objects.create(txid=txid, zpage=page,
                               amount=Decimal('0.50000000'), action='page_fund')
    with pytest.raises(CommandError, match='already has a 2Z issuance'):
        _record(txid, decision='refunded')
    assert ZecMemoDisposition.objects.get(txid=txid).decision is None


@pytest.mark.django_db
def test_page_funding_rechecks_the_refund_under_the_note_lock(
        creator_factory, mocker, capsys):
    """A refund committed between the scan's check and the write wins."""
    from dj.apps.g12f.models import zPage
    from dj.apps.g12f.models.transaction import Transaction
    owner = creator_factory(username='page-owner2')
    page = zPage.objects.create(creator=owner, title='t', free2zaddr='pagefund2')
    note = _note('c6' * 32, memo=_memo_hex({'act': 'page_fund', 'id': page.free2zaddr}))
    pages = 'dj.apps.g12f.management.commands.credit_pages_unified'
    mocker.patch(f'{pages}.Client', lambda: FakeWallet([note]))
    # First answer: the scan's pre-check (no refund yet). Second: the
    # re-check under the lock, after the refund committed.
    mocker.patch(f'{pages}._refunded', side_effect=[False, True])
    call_command('credit_pages_unified', no_color=True)
    capsys.readouterr()
    assert not Transaction.objects.filter(txid=note['txid']).exists()


@pytest.mark.django_db
def test_poolless_note_in_a_refunded_transaction_is_refused_and_pages(
        creator_factory, wallet, capsys):
    """A pool-less report cannot be matched to the refunded output, so it is
    neither issued nor skipped silently, and never announced."""
    from dj.apps.tuzis.models import ZecPendingNotice
    from dj.apps.tuzis.zec import (
        AmbiguousRefundedNote, credit_zec_purchase, notify_pending_note,
    )
    buyer = creator_factory(username='poolless-buyer', tuzis=Decimal('5'))
    hydrated = _refunded_unknown_note(buyer, wallet, capsys)
    with pytest.raises(AmbiguousRefundedNote):
        credit_zec_purchase(creator=buyer, txid=hydrated['txid'],
                            output_index=0, pool='', amount_zec=Decimal('0.5'),
                            tuzis_per_zec=RATE)
    assert notify_pending_note(creator=buyer, txid=hydrated['txid'],
                               output_index=0, pool='',
                               amount_zec=Decimal('0.5')) is None
    poolless = {k: v for k, v in hydrated.items() if k != 'pool'}
    wallet([poolless])
    with pytest.raises(CommandError, match='could not be credited'):
        call_command('credit_creators', no_color=True)
    out = capsys.readouterr().out
    assert 'CREDITING BLOCKED' in out and 'AmbiguousRefundedNote' in out
    assert not ZecCreditReceipt.objects.exists()
    assert not ZecPendingNotice.objects.exists()
    assert _balance(buyer) == Decimal('5')
    # A pool-less note of an unrelated transaction still credits.
    receipt = credit_zec_purchase(creator=buyer, txid='c7' * 32,
                                  output_index=0, pool='',
                                  amount_zec=Decimal('0.5'),
                                  tuzis_per_zec=RATE)
    assert receipt.pool == ''


@pytest.mark.django_db(transaction=True)
def test_credit_zec_purchase_and_refund_serialize_on_their_own_locks(creator_factory):
    """Neither side takes the lock in test code: each real writer pauses
    while holding it, and the other real writer waits, then honours it."""
    from dj.apps.g12f.test_paymentd_credit import _race
    from dj.apps.tuzis.zec import RefundedZecNote, credit_zec_purchase
    buyer = creator_factory(username='own-lock-buyer', tuzis=Decimal('5'))

    def identity(txid):
        ident = dict(txid=txid, pool='sapling', output_index=0,
                     amount_zec=Decimal('0.50000000'))
        record_zec_memo_observation(
            **ident, classification=ZecMemoDisposition.TRANSACTION_UNAVAILABLE)
        return ident

    def issue(txid):
        return lambda: credit_zec_purchase(
            creator=buyer, txid=txid, output_index=0, pool='sapling',
            amount_zec=Decimal('0.5'), tuzis_per_zec=RATE)

    def refund(ident):
        return lambda: record_zec_memo_disposition(
            **ident, decision='refunded', operator='ops', reason='r')

    # Issuance first: credit_zec_purchase pauses holding its own lock.
    first = identity('c8' * 32)
    receipt, refused = _race(issue(first['txid']), refund(first),
                             'dj.apps.tuzis.zec.refunded_note_disposition',
                             lambda f: f)
    assert isinstance(receipt, ZecCreditReceipt), receipt
    assert isinstance(refused, ValueError)
    assert ZecMemoDisposition.objects.get(txid=first['txid']).decision is None

    # Refund first: the disposition writer pauses holding its own lock.
    second = identity('c9' * 32)
    recorded, issued = _race(refund(second), issue(second['txid']),
                             'dj.apps.tuzis.zec._note_has_issuance',
                             lambda f: f)
    assert recorded[0].decision == 'refunded'
    assert isinstance(issued, RefundedZecNote), issued
    assert ZecCreditReceipt.objects.filter(txid=second['txid']).count() == 0
    assert _balance(buyer) == Decimal('5') + Decimal('45000.000')


@pytest.mark.django_db
def test_zero_unknown_note_has_no_positive_observation(wallet, capsys):
    note = _note('cd' * 32, amount='0')
    note.update(memo='', memo_available=False)
    wallet([note])
    call_command('credit_creators', no_color=True)
    assert not ZecMemoDisposition.objects.exists()
    assert 'CREDITING BLOCKED' not in capsys.readouterr().out


def _page_fund(txid, page_id, *, output_index=0, reliable=True):
    note = _note(
        txid, amount='0.25000000', output_index=output_index,
        memo=_memo_hex({'act': 'page_fund', 'id': page_id}))
    if reliable:
        note['output_index_reliable'] = True
    else:
        note['output_index_reliable'] = False
    return note


@pytest.mark.django_db
def test_unreliable_index_is_not_credited_for_a_refunded_output(
        creator_factory, wallet, capsys):
    """A refund at the real index must not be missed when the wallet
    later substitutes index 0. A reliable sibling still credits."""
    from dj.apps.g12f.models.transaction import Transaction
    from dj.apps.tuzis.zec import (
        RefundedZecNote, UnreliableOutputIndex, credit_zec_purchase,
    )

    buyer = creator_factory(username='unreliable-buyer', tuzis=Decimal('5'))
    txid = 'd0' * 32
    unknown = _note(txid, output_index=3, memo='')
    unknown.update(memo='', memo_available=False)
    wallet([unknown])
    call_command('credit_creators', no_color=True)
    capsys.readouterr()
    _record(txid, output_index=3, decision='refunded',
            reason='ZEC returned to payer')
    capsys.readouterr()

    with pytest.raises(UnreliableOutputIndex):
        credit_zec_purchase(
            creator=buyer, txid=txid, output_index=0, pool='sapling',
            amount_zec=Decimal('0.5'), tuzis_per_zec=RATE,
            output_index_reliable=False)
    with pytest.raises(RefundedZecNote):
        credit_zec_purchase(
            creator=buyer, txid=txid, output_index=3, pool='sapling',
            amount_zec=Decimal('0.5'), tuzis_per_zec=RATE,
            output_index_reliable=True)
    assert not ZecCreditReceipt.objects.filter(txid=txid).exists()
    assert _balance(buyer) == Decimal('5')

    fallback = _note(
        txid, output_index=0,
        memo=_memo_hex({'act': 'buy_2z', 'id': buyer.username}))
    fallback['output_index_reliable'] = False
    sibling = _note(
        'd1' * 32, output_index=1,
        memo=_memo_hex({'act': 'buy_2z', 'id': buyer.username}))
    wallet([fallback, sibling])
    call_command('credit_creators', no_color=True)
    out = capsys.readouterr().out
    assert 'unreliable output index' in out
    assert 'CREDITING BLOCKED' in out
    assert 'cycle ok' in out
    assert not ZecCreditReceipt.objects.filter(txid=txid).exists()
    assert not Transaction.objects.filter(txid=txid).exists()
    assert ZecCreditReceipt.objects.filter(txid=sibling['txid']).count() == 1
    assert _balance(buyer) == Decimal('5') + Decimal('45000.000')
    assert Event.objects.filter(type='BOUGHT_TUZI').count() == 1

    exact = dict(fallback, output_index=3, output_index_reliable=True)
    wallet([exact, sibling])
    call_command('credit_creators', no_color=True)
    out = capsys.readouterr().out
    assert 'was refunded' in out
    assert 'CREDITING BLOCKED' not in out
    assert 'cycle ok' in out
    assert not ZecCreditReceipt.objects.filter(txid=txid).exists()
    assert ZecCreditReceipt.objects.filter(txid=sibling['txid']).count() == 1
    assert _balance(buyer) == Decimal('5') + Decimal('45000.000')


@pytest.mark.django_db
def test_unreliable_buy_is_credited_once_the_index_is_reported(
        creator_factory, wallet, capsys):
    """No refund yet: still do not credit the fallback index. The same
    note credits once the wallet reports the real index."""
    buyer = creator_factory(username='later-exact-buyer', tuzis=Decimal('5'))
    txid = 'd2' * 32
    note = _note(
        txid, output_index=0,
        memo=_memo_hex({'act': 'buy_2z', 'id': buyer.username}))
    note['output_index_reliable'] = False
    wallet([note])
    call_command('credit_creators', no_color=True)
    out = capsys.readouterr().out
    assert 'unreliable output index' in out
    assert 'CREDITING BLOCKED' in out
    assert not ZecCreditReceipt.objects.filter(txid=txid).exists()
    assert _balance(buyer) == Decimal('5')

    exact = dict(note, output_index=4, output_index_reliable=True)
    wallet([exact])
    call_command('credit_creators', no_color=True)
    out = capsys.readouterr().out
    assert 'CREDITING BLOCKED' not in out
    assert 'cycle ok' in out
    receipt = ZecCreditReceipt.objects.get(txid=txid)
    assert receipt.output_index == 4
    assert receipt.pool == 'sapling'
    assert _balance(buyer) == Decimal('5') + Decimal('45000.000')


@pytest.mark.django_db
def test_unreliable_index_does_not_fund_a_refunded_page(
        creator_factory, mocker, capsys):
    """Page funding must not record a fallback index over a refund at
    the real index. A reliable fund of a different note still records."""
    from dj.apps.g12f.models import zPage
    from dj.apps.g12f.models.transaction import Transaction

    owner = creator_factory(username='page-unrel-owner')
    page = zPage.objects.create(
        creator=owner, title='t', free2zaddr='page-unrel')
    txid = 'd3' * 32
    amount = Decimal('0.25000000')
    record_zec_memo_observation(
        txid=txid, pool='sapling', output_index=3, amount_zec=amount,
        classification=ZecMemoDisposition.PAGE_TARGET_NOT_FOUND,
        memo_action='page_fund', memo_target=page.free2zaddr)
    record_zec_memo_disposition(
        txid=txid, pool='sapling', output_index=3, amount_zec=amount,
        decision='refunded', operator='ops', reason='returned to payer')
    pages = 'dj.apps.g12f.management.commands.credit_pages_unified'
    other_id = 'd4' * 32
    mocker.patch(
        f'{pages}.Client',
        lambda: FakeWallet([
            _page_fund(txid, page.free2zaddr, reliable=False),
            _page_fund(other_id, page.free2zaddr, output_index=1),
        ]))
    call_command('credit_pages_unified', no_color=True)
    out = capsys.readouterr().out
    assert 'unreliable output index' in out
    assert 'CREDITING BLOCKED' in out
    assert not Transaction.objects.filter(txid=txid).exists()
    assert Transaction.objects.filter(txid=other_id).exists()

    mocker.patch(
        f'{pages}.Client',
        lambda: FakeWallet([
            _page_fund(txid, page.free2zaddr, output_index=3),
            _page_fund(other_id, page.free2zaddr, output_index=1),
        ]))
    call_command('credit_pages_unified', no_color=True)
    out = capsys.readouterr().out
    assert 'CREDITING BLOCKED' not in out
    assert not Transaction.objects.filter(txid=txid).exists()
    assert Transaction.objects.filter(txid=other_id).count() == 1


@pytest.mark.django_db
def test_unreliable_page_is_funded_once_the_index_is_reported(
        creator_factory, mocker, capsys):
    from dj.apps.g12f.models import zPage
    from dj.apps.g12f.models.transaction import Transaction

    owner = creator_factory(username='page-later-owner')
    page = zPage.objects.create(
        creator=owner, title='t', free2zaddr='page-later')
    txid = 'd5' * 32
    pages = 'dj.apps.g12f.management.commands.credit_pages_unified'
    mocker.patch(
        f'{pages}.Client',
        lambda: FakeWallet([
            _page_fund(txid, page.free2zaddr, reliable=False),
        ]))
    call_command('credit_pages_unified', no_color=True)
    out = capsys.readouterr().out
    assert 'unreliable output index' in out
    assert 'CREDITING BLOCKED' in out
    assert not Transaction.objects.filter(txid=txid).exists()

    mocker.patch(
        f'{pages}.Client',
        lambda: FakeWallet([
            _page_fund(txid, page.free2zaddr, output_index=4),
        ]))
    call_command('credit_pages_unified', no_color=True)
    out = capsys.readouterr().out
    assert 'CREDITING BLOCKED' not in out
    funded = Transaction.objects.get(txid=txid)
    assert funded.zpage_id == page.pk
    assert funded.action == 'page_fund'
