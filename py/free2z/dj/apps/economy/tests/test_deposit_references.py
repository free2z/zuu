"""Permanent account references in ZEC purchase memos, and their endpoint."""
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from django.core.management import CommandError, call_command
from django.db import OperationalError, connection, connections, transaction
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from dj.apps.economy import deposit_references
from dj.apps.economy.deposit_references import ReferenceLookupFailed
from dj.apps.economy.funding import funding_note_recipient
from dj.apps.economy.live_zec import purchase_target
from dj.apps.economy.models import FundingReservation, ZecDepositReference, ZecNoteDisposition
from dj.apps.economy.tests.test_foundation import activate_for_test
from dj.apps.economy.tests.test_integration import reset_isolated_policy  # noqa: F401
from dj.apps.economy.tests.test_live_zec import buyer, notes, price, process, receive  # noqa: F401
from dj.apps.events.models import Event
from dj.apps.g12f.paymentd_memo import parse_memo
from dj.apps.g12f.test_zec_credit_integrity import FakeWallet
from dj.apps.tuzis.models import ZecCreditReceipt

pytestmark = pytest.mark.django_db(transaction=True)
URL = '/api/economy/zec-deposit-reference/'
UNKNOWN = 'dep_' + 'a' * 32
TABLE = ZecDepositReference._meta.db_table


@pytest.fixture
def in_use(settings):
    settings.ZEC_DEPOSIT_REFERENCE_ENABLED = True


@pytest.fixture
def table_away():
    """A database this release's migration has not reached."""
    with connection.cursor() as cursor:
        cursor.execute(f'ALTER TABLE {TABLE} RENAME TO {TABLE}_away')
    yield
    with connection.cursor() as cursor:
        cursor.execute(f'ALTER TABLE {TABLE}_away RENAME TO {TABLE}')


@pytest.fixture
def wallet_cycle(mocker, capsys):
    """One pass of the wallet credit command over these notes."""
    command = 'dj.apps.g12f.management.commands.credit_creators'
    mocker.patch(f'{command}.current_tuzis_per_zec', return_value=Decimal('90000'))

    def run(*memos):
        rows = [{'txid': f'{index + 1:x}' * 64, 'amount': 0.001, 'amountZat': 100_000, 'pool': 'orchard',
            'output_index': 0, 'confirmations': 10, 'memo': text.encode().ljust(512, b'\0').hex()}
            for index, text in enumerate(memos)]
        mocker.patch(f'{command}.Client', lambda: FakeWallet(rows))
        try:
            call_command('credit_creators', no_color=True)
        except (CommandError, SystemExit):
            pass  # A held note makes the cycle report itself unfinished.
        return capsys.readouterr().out
    return run


def memo(username, reference, **extra):
    return json.dumps({'act': 'buy_2z', 'id': username, 'ref': reference, **extra}, separators=(',', ':'))


def ask(creator, **body):
    client = APIClient()
    client.force_authenticate(creator)
    return client.post(URL, {'expected_actor_id': creator.pk, **body}, format='json')


def held(note):
    result = process(note)
    assert not result.credited and result.status == 'pending_resolution'
    assert result.reason == 'unattributed_purchase'
    assert not FundingReservation.objects.exists() and not ZecCreditReceipt.objects.exists()
    return True


def test_a_reference_is_random_and_the_accounts_own_for_good(creator_factory):
    one, two = creator_factory(tuzis=0), creator_factory(tuzis=0)
    first = deposit_references.reference_for(one.pk)
    assert deposit_references.PATTERN.fullmatch(first)
    assert deposit_references.reference_for(two.pk) != first
    one.username = 'a-later-name'
    one.save(update_fields=['username'])
    assert deposit_references.reference_for(one.pk) == first


def test_simultaneous_first_requests_agree_on_one_reference(creator_factory):
    creator = creator_factory(tuzis=0)

    def first(_index):
        try:
            return deposit_references.reference_for(creator.pk)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert len(set(pool.map(first, range(6)))) == 1
    assert ZecDepositReference.objects.filter(account_id=creator.pk).count() == 1


def test_a_memo_with_the_accounts_reference_buys_like_one_without(buyer, in_use):  # noqa: F811
    price()
    reference = deposit_references.reference_for(buyer.pk)
    plain = receive(buyer, tx='a')
    referenced = receive(buyer, tx='b', memo=memo(buyer.username, reference))
    assert purchase_target(plain) == purchase_target(referenced) == buyer
    assert process(plain).receipt.tuzis_credited == process(referenced).receipt.tuzis_credited == 100
    # The same confirmed note again credits nothing more.
    process(referenced)
    buyer.refresh_from_db()
    assert buyer.tuzis == 200


def test_the_reference_and_the_username_must_name_one_account(buyer, creator_factory, in_use):  # noqa: F811
    price()
    other = creator_factory(tuzis=0)
    reference = deposit_references.reference_for(other.pk)
    note = receive(buyer, memo=memo(buyer.username, reference))
    assert purchase_target(note) is None
    assert notes.prepare_payment_notice(note_id=note.pk, confirmations=0) is None
    assert held(note)


def test_a_memo_saved_before_a_rename_waits_for_manual_resolution(buyer, creator_factory, in_use):  # noqa: F811
    price()
    saved = memo(buyer.username, deposit_references.reference_for(buyer.pk))
    name = buyer.username
    buyer.username = 'a-later-name'
    buyer.save(update_fields=['username'])
    assert held(receive(buyer, tx='a', memo=saved))
    later = creator_factory(tuzis=0, username=name)
    assert held(receive(later, tx='b', memo=saved))


def test_a_reference_this_service_never_issued_waits_for_manual_resolution(buyer, in_use):  # noqa: F811
    price()
    assert held(receive(buyer, memo=memo(buyer.username, UNKNOWN)))


@pytest.mark.parametrize('value', ['historical', 'dep_short', '', 7, None, {'dep_': 1}, 'DEP_' + 'A' * 32])
def test_other_contents_of_the_field_stay_ordinary_memo_data(buyer, value, in_use):  # noqa: F811
    price()
    note = receive(buyer, memo=memo(buyer.username, value))
    assert process(note).receipt.creator_id == buyer.pk


def test_a_note_already_bound_to_an_account_is_not_retargeted(buyer, creator_factory, in_use):  # noqa: F811
    note = receive(buyer, memo=memo(buyer.username, deposit_references.reference_for(buyer.pk)))
    ZecNoteDisposition.objects.create(note=note, event_key=f'payment-notice:{note.pk}', kind='observed',
        actor_id=creator_factory(tuzis=0).pk, evidence={'payment_notice_eligible': True})
    assert purchase_target(note) is None


@pytest.mark.parametrize('wrap', ['{}', 'Payment: {} thanks'])
def test_the_wallet_reader_applies_the_same_rule(buyer, creator_factory, wrap, in_use):  # noqa: F811
    def recipient(reference):
        text = wrap.replace('{}', memo(buyer.username, reference))
        return funding_note_recipient(memo_plain=text, username=buyer.username)

    assert recipient(deposit_references.reference_for(buyer.pk)) == buyer
    assert recipient('historical') == buyer
    assert recipient(deposit_references.reference_for(creator_factory(tuzis=0).pk)) is None


def test_while_references_are_not_in_use_the_username_alone_names_the_account(buyer, creator_factory):  # noqa: F811
    price()
    other = deposit_references.reference_for(creator_factory(tuzis=0).pk)
    for index, reference in enumerate([UNKNOWN, other, 'historical']):
        note = receive(buyer, tx=str(index), memo=memo(buyer.username, reference))
        with CaptureQueriesContext(connection) as queries:
            assert purchase_target(note) == buyer
            assert notes.prepare_payment_notice(note_id=note.pk, confirmations=0).actor_id == buyer.pk
            assert process(note).receipt.creator_id == buyer.pk
        assert not [query for query in queries if TABLE in query['sql']]


@pytest.mark.parametrize('policy_one', [False, True])
def test_the_wallet_cycle_credits_as_before_while_references_are_not_in_use(
        creator_factory, table_away, wallet_cycle, policy_one):
    if policy_one:
        with transaction.atomic():
            activate_for_test()
    price()
    one, two = creator_factory(tuzis=0), creator_factory(tuzis=0)
    wallet_cycle(memo(one.username, UNKNOWN), memo(two.username, 'historical'))
    assert set(ZecCreditReceipt.objects.values_list('creator_id', flat=True)) == {one.pk, two.pk}


@pytest.mark.parametrize('policy_one', [False, True])
def test_an_unresolved_reference_holds_its_own_note_and_no_other(
        creator_factory, wallet_cycle, in_use, policy_one):
    if policy_one:
        with transaction.atomic():
            activate_for_test()
    price()
    one, two = creator_factory(tuzis=0), creator_factory(tuzis=0)
    reference = deposit_references.reference_for(two.pk)
    out = wallet_cycle(memo(one.username, UNKNOWN), memo(two.username, reference))
    assert list(ZecCreditReceipt.objects.values_list('creator_id', flat=True)) == [two.pk]
    assert 'BLOCKED' in out


@pytest.mark.parametrize('policy_one', [False, True])
def test_a_failed_lookup_holds_its_own_note_and_is_resolved_on_a_later_cycle(
        creator_factory, wallet_cycle, in_use, caplog, policy_one):
    if policy_one:
        with transaction.atomic():
            activate_for_test()
    price()
    one, two = creator_factory(tuzis=0), creator_factory(tuzis=0)
    reference = deposit_references.reference_for(one.pk)
    memos = memo(one.username, reference), memo(two.username, 'historical')
    with connection.cursor() as cursor:
        cursor.execute(f'ALTER TABLE {TABLE} RENAME TO {TABLE}_away')
    try:
        with caplog.at_level(logging.ERROR):
            out = wallet_cycle(*memos)
    finally:
        with connection.cursor() as cursor:
            cursor.execute(f'ALTER TABLE {TABLE}_away RENAME TO {TABLE}')
    assert list(ZecCreditReceipt.objects.values_list('creator_id', flat=True)) == [two.pk]
    assert 'BLOCKED' in out
    assert 'deposit reference lookup failed (UndefinedTable)' in caplog.text
    assert reference not in out + caplog.text

    wallet_cycle(*memos)
    assert set(ZecCreditReceipt.objects.values_list('creator_id', flat=True)) == {one.pk, two.pk}


def test_a_failed_lookup_leaves_the_surrounding_transaction_usable(buyer, table_away, in_use):  # noqa: F811
    price()
    note = receive(buyer, tx='a', memo=memo(buyer.username, UNKNOWN))
    plain = receive(buyer, tx='b')
    with transaction.atomic():
        with pytest.raises(ReferenceLookupFailed):
            purchase_target(note)
        assert purchase_target(plain) == buyer
    assert notes.prepare_payment_notice(note_id=note.pk, confirmations=0) is None
    assert process(note).reason == 'deposit_reference_unavailable'
    assert process(plain).receipt.creator_id == buyer.pk


def test_a_passing_failure_is_left_to_the_callers_retry(buyer, in_use, monkeypatch):  # noqa: F811
    price()
    note = receive(buyer, memo=memo(buyer.username, deposit_references.reference_for(buyer.pk)))

    def busy(**_kwargs):
        raise OperationalError('canceling statement due to lock timeout')

    with monkeypatch.context() as patched:
        patched.setattr(ZecDepositReference.objects, 'filter', busy)
        with pytest.raises(ReferenceLookupFailed) as failed:
            process(note)
        assert not failed.value.lasting
    assert not note.dispositions.filter(kind='pending_resolution').exists()
    assert process(note).receipt.creator_id == buyer.pk


def test_an_announcement_is_deferred_not_finished_when_the_lookup_fails(buyer, in_use, monkeypatch):  # noqa: F811
    price()
    note = receive(buyer, memo=memo(buyer.username, deposit_references.reference_for(buyer.pk)))
    assert notes.prepare_payment_notice(note_id=note.pk, confirmations=0)

    def busy(**_kwargs):
        raise OperationalError('canceling statement due to lock timeout')

    with monkeypatch.context() as patched:
        patched.setattr(ZecDepositReference.objects, 'filter', busy)
        assert not notes.deliver_payment_notice(note_id=note.pk)
    assert notes.recover_payment_notices() == 1
    assert Event.objects.filter(type='ZEC_PENDING', receiving_user=buyer).count() == 1


def test_the_longest_memo_with_a_reference_is_accepted_by_the_shared_parser():
    text = memo('u' * 150, UNKNOWN, promo='P' * 64)
    instruction = parse_memo(text.encode().ljust(512, b'\0'))
    assert instruction.buy and instruction.username == 'u' * 150
    assert deposit_references.named_in(instruction.memo_plain) == UNKNOWN


def test_the_endpoint_hands_out_nothing_by_default(creator_factory):
    response = ask(creator_factory(tuzis=0))
    assert response.status_code == 503
    assert response.data['code'] == 'deposit_reference_unavailable'
    assert not ZecDepositReference.objects.exists()


def test_the_endpoint_answers_the_same_reference_every_time(creator_factory, settings):
    settings.ZEC_DEPOSIT_REFERENCE_ENABLED = True
    creator = creator_factory(tuzis=0)
    first, again = ask(creator), ask(creator)
    assert first.status_code == again.status_code == 200
    assert first.data == again.data == {
        'actor_id': creator.pk, 'reference': deposit_references.reference_for(creator.pk)}
    assert first['Cache-Control'] == 'no-store'


def test_the_endpoint_serves_only_the_signed_in_account(creator_factory, settings):
    settings.ZEC_DEPOSIT_REFERENCE_ENABLED = True
    creator, other = creator_factory(tuzis=0), creator_factory(tuzis=0)
    assert APIClient().post(URL, {'expected_actor_id': creator.pk}, format='json').status_code in (401, 403)
    changed = ask(creator, expected_actor_id=other.pk)
    assert (changed.status_code, changed.data['code']) == (409, 'actor_changed')
    assert ask(creator, expected_actor_id='x').status_code == 400
    assert not ZecDepositReference.objects.exists()


def test_closing_an_account_leaves_its_reference_unassigned_to_anyone(buyer, creator_factory, in_use):  # noqa: F811
    price()
    gone = creator_factory(tuzis=0)
    name, reference = gone.username, deposit_references.reference_for(gone.pk)
    gone.delete()
    later = creator_factory(tuzis=0, username=name)
    assert deposit_references.reference_for(later.pk) != reference
    assert held(receive(later, memo=memo(name, reference)))
