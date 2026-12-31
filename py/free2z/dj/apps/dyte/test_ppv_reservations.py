"""Paid admission and signed usage against the real PostgreSQL ledger."""
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

import pytest
import requests
from django.db import close_old_connections, connection, connections, transaction
from django.utils import timezone

from dj.apps.dyte import ppv_access
from dj.apps.dyte.models import (
    CreatorMeeting, LivestreamChargeReview, PpvCreditAdmission, PpvCreditDelivery,
    PpvParticipantRetirement, WebhookDelivery,
)
from dj.apps.dyte.ppv_credits import bind_credit_participant, release_failed_admission
from dj.apps.dyte.test_host_seat import _start, provider as provider
from dj.apps.dyte.test_platform_fee import _broadcast, _left_after
from dj.apps.dyte.test_ppv_credits import (
    credit_fixture, elapsed_admission, live_ppv_meeting, new_admission, settle,
)
from dj.apps.dyte.test_ppv_host_lifecycle import joined
from dj.apps.dyte.test_webhook_idempotency import (
    _meeting, _participant_left_payload, _post, _ppv_meeting,
    keypair as keypair, webhook_boundaries as webhook_boundaries,
)
from dj.apps.economy.services import EconomicRefusal
from dj.apps.economy.tests.test_foundation import sql
from dj.apps.ledger.models import LedgerHold
from dj.apps.tuzis import ledger

pytestmark = pytest.mark.django_db


def offer(factory, balance=110):
    host, viewer = factory(tuzis=1000), factory(tuzis=balance)
    return host, viewer, live_ppv_meeting(host, Decimal('1.23'))


def join(client, host, viewer, **changes):
    client.force_authenticate(user=viewer)
    data = dict(role='viewer', expected_actor_id=viewer.pk, price_per_minute='1.23',
        admission_idempotency_key=str(uuid.uuid4()))
    data.update(changes)
    return client.post(f'/api/dyte/{host.username}/ppv', data, format='json')


@pytest.mark.django_db(transaction=True)
def test_committed_reserve_precedes_provider_and_limits_other_spending(
        api_client, creator_factory, provider):
    host, viewer, _ = offer(creator_factory, balance=55)
    mint = provider.add_participant.side_effect

    def after_commit(*args, **kwargs):
        assert not connection.in_atomic_block
        admission = PpvCreditAdmission.objects.get()
        assert admission.pricing_version == 2
        hold = LedgerHold.objects.get(pk=admission.hold_id)
        assert hold.amount == hold.account.held == 52000
        assert hold.account.owner_id == viewer.pk
        assert ledger.debit_up_to(viewer, 10) == 3
        return mint(*args, **kwargs)

    provider.add_participant.side_effect = after_commit
    key = str(uuid.uuid4())
    assert join(api_client, host, viewer, admission_idempotency_key=key).status_code == 200
    assert join(api_client, host, viewer, admission_idempotency_key=key).status_code == 409
    refusal = join(api_client, host, viewer)
    assert refusal.status_code == 402
    assert refusal.data['balance'] == '0.000'
    assert provider.add_participant.call_count == 1
    assert PpvParticipantRetirement.objects.count() == 1


def test_missing_key_or_changed_quote_never_reserves(api_client, creator_factory, provider):
    host, viewer, _ = offer(creator_factory)
    api_client.force_authenticate(user=viewer)
    response = api_client.post(f'/api/dyte/{host.username}/ppv', {
        'role': 'viewer', 'expected_actor_id': viewer.pk}, format='json')
    assert response.status_code == 400
    assert response.data['code'] == 'admission_idempotency_key_required'
    no_quote = api_client.post(f'/api/dyte/{host.username}/ppv', {
        'role': 'viewer', 'expected_actor_id': viewer.pk,
        'admission_idempotency_key': str(uuid.uuid4())}, format='json')
    assert no_quote.status_code == 409
    assert no_quote.data['code'] == 'livestream_price_confirmation_required'
    assert join(api_client, host, viewer, price_per_minute='1.22').status_code == 409
    assert not PpvCreditAdmission.objects.exists()
    provider.add_participant.assert_not_called()


def test_paid_joins_are_open_unless_configured(settings):
    assert settings.PPV_PAID_JOINS_OPEN is True
    assert settings.PPV_PAID_JOIN_OPERATOR_IDS == frozenset()


@pytest.mark.parametrize('balance', [0, 110])
def test_closed_paid_joins_refuse_before_any_hold_or_provider_call(
        api_client, creator_factory, provider, settings, balance):
    settings.PPV_PAID_JOINS_OPEN = False
    host, viewer, _ = offer(creator_factory, balance=balance)
    key = str(uuid.uuid4())
    response = join(api_client, host, viewer, admission_idempotency_key=key)
    assert response.status_code == 409
    assert response.data == {'code': 'livestream_paid_joins_closed',
        'error': 'Paid livestream access is temporarily unavailable.'}
    assert not PpvCreditAdmission.objects.exists()
    assert not LedgerHold.objects.exists()
    provider.add_participant.assert_not_called()
    viewer.refresh_from_db()
    assert viewer.tuzis == balance
    if balance:
        # The switch is read on each request, and a refusal leaves the key usable.
        settings.PPV_PAID_JOINS_OPEN = True
        assert join(api_client, host, viewer, admission_idempotency_key=key).status_code == 200


def test_listed_operator_joins_while_others_are_closed(
        api_client, creator_factory, provider, settings):
    host, operator, _ = offer(creator_factory)
    settings.PPV_PAID_JOINS_OPEN = False
    settings.PPV_PAID_JOIN_OPERATOR_IDS = frozenset({operator.pk})
    assert join(api_client, host, creator_factory(tuzis=110)).data['code'] == (
        'livestream_paid_joins_closed')
    assert join(api_client, host, operator).status_code == 200
    admission = PpvCreditAdmission.objects.get()
    assert admission.viewer_id == operator.pk
    assert LedgerHold.objects.get(pk=admission.hold_id).amount == 52000
    # The list only matters while joins are closed.
    settings.PPV_PAID_JOINS_OPEN = True
    assert join(api_client, host, creator_factory(tuzis=110)).status_code == 200


def test_closed_paid_joins_leave_hosts_and_free_streams_open(
        api_client, creator_factory, provider, settings):
    settings.PPV_PAID_JOINS_OPEN = False
    paid_host, _, _ = offer(creator_factory)
    api_client.force_authenticate(user=paid_host)
    own_page = f'/api/dyte/{paid_host.username}/ppv'
    assert api_client.post(own_page, {'role': 'viewer'}, format='json').status_code == 200
    new_host, free_host = creator_factory(tuzis=1000), creator_factory(tuzis=1000)
    assert _start(api_client, new_host, meeting_type='ppv', price_per_minute='1.23').status_code == 200
    assert _start(api_client, free_host).status_code == 200
    CreatorMeeting.objects.filter(creator=free_host).update(live_now=True)
    api_client.force_authenticate(user=creator_factory())
    assert api_client.post(f'/api/dyte/{free_host.username}/broadcast',
        {'role': 'viewer'}, format='json').status_code == 200


@pytest.mark.django_db(transaction=True)
def test_closed_paid_joins_still_renew_admitted_viewers(creator_factory, mocker, settings):
    *_, access = due_access(creator_factory)
    settings.PPV_PAID_JOINS_OPEN = False
    retire = mocker.patch.object(ppv_access._RetirementClient, 'retire_participant')
    sweep()
    access.refresh_from_db()
    assert access.reserved_minutes == 60
    retire.assert_not_called()


@pytest.mark.parametrize(('value', 'is_open'), [
    (None, True), ('true', True), ('false', False), ('', False), (' ', False), ('flase', False)])
def test_paid_join_switch_closes_on_an_unreadable_value(monkeypatch, value, is_open):
    from dj.free2z.settings import _open_unless_env

    monkeypatch.delenv('_F2Z_TEST_SWITCH', raising=False)
    if value is not None:
        monkeypatch.setenv('_F2Z_TEST_SWITCH', value)
    assert _open_unless_env('_F2Z_TEST_SWITCH') is is_open


def test_operator_list_keeps_only_account_ids(monkeypatch, capsys):
    from dj.free2z.settings import _account_ids_env

    monkeypatch.setenv('_F2Z_TEST_IDS', ' 12, someone,34,,-5')
    assert _account_ids_env('_F2Z_TEST_IDS') == {12, 34}
    assert "'someone'" in capsys.readouterr().err
    monkeypatch.delenv('_F2Z_TEST_IDS')
    assert _account_ids_env('_F2Z_TEST_IDS') == frozenset()


@pytest.mark.parametrize('failure', ['timeout', 'no_token', 'seat_changed'])
def test_mint_failure_releases_and_consumes_key(api_client, creator_factory, provider, failure):
    host, viewer, cm = offer(creator_factory)
    mint = provider.add_participant.side_effect

    def fail(*args, **kwargs):
        if failure == 'timeout':
            raise requests.Timeout()
        if failure == 'no_token':
            return None
        cm.host_session_id = uuid.uuid4()
        cm.save(update_fields=['host_session_id'])
        return mint(*args, **kwargs)

    provider.add_participant.side_effect = fail
    key = str(uuid.uuid4())
    assert join(api_client, host, viewer, admission_idempotency_key=key).status_code == 503
    assert join(api_client, host, viewer, admission_idempotency_key=key).status_code == 409
    admission = PpvCreditAdmission.objects.get()
    assert not LedgerHold.objects.filter(pk=admission.hold_id).exists()
    assert sql('SELECT outcome, charged FROM ledger_ai_usage WHERE hold_id=%s',
        [admission.hold_id]) == [('released', 0)]
    assert not PpvParticipantRetirement.objects.exists()
    assert provider.add_participant.call_count == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('same_key', [True, False])
def test_parallel_admissions_consume_one_available_reserve(creator_factory, same_key):
    host, viewer, cm = offer(creator_factory, balance=52)
    barrier = Barrier(2)

    def admit(key):
        close_old_connections()
        try:
            barrier.wait(timeout=5)
            try:
                return new_admission(host, viewer, cm, key)
            except (EconomicRefusal, ledger.InsufficientFunds) as refusal:
                return refusal
        finally:
            connection.close()

    key = uuid.uuid4()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(admit, [key, key if same_key else uuid.uuid4()]))
    assert sum(isinstance(r, PpvCreditAdmission) for r in results) == 1
    expected = EconomicRefusal if same_key else ledger.InsufficientFunds
    assert sum(isinstance(r, expected) for r in results) == 1
    admission = PpvCreditAdmission.objects.get()
    assert LedgerHold.objects.get(pk=admission.hold_id).account.held == 52000


def sweep():
    ppv_access.maintain_access(deadline=time.monotonic() + 5)


def due_access(factory, *, balance=110, minutes=26, joined=True):
    host, viewer, cm = offer(factory, balance=balance)
    admission = new_admission(host, viewer, cm)
    bind_credit_participant(admission, str(uuid.uuid4()))
    start = timezone.now()-timedelta(minutes=minutes)
    elapsed_admission(admission, start)
    access = PpvParticipantRetirement.objects.get(admission=admission)
    access.next_attempt_at = start + timedelta(minutes=25)
    access.joined_at = start if joined else None
    access.save(update_fields=['next_attempt_at', 'joined_at'])
    return host, viewer, cm, admission, access


@pytest.mark.django_db(transaction=True)
def test_authoritative_join_renews_once_and_only_bills_actual_time(
        creator_factory, api_client, keypair, mocker):
    host, viewer, cm, admission, access = due_access(creator_factory, joined=False)
    room = dict(_meeting(cm.meeting_id), sessionId=str(cm.provider_session_id),
        startedAt=cm.provider_session_started_at.isoformat())
    assert joined(api_client, keypair, room, 'pc_' + admission.pk.hex).status_code == 200
    retire = mocker.patch.object(ppv_access._RetirementClient, 'retire_participant')
    sweep()
    sweep()
    access.refresh_from_db()
    assert access.joined_at and access.reserved_minutes == 60
    assert LedgerHold.objects.get(pk=admission.hold_id).account.held == 104000
    retire.assert_not_called()
    # Advance past the original 30-minute boundary.
    elapsed_admission(admission, timezone.now() - timedelta(minutes=35))
    delivery, _ = settle(admission, access.binding, seconds=31 * 60)
    assert delivery.collection_reason == 'settled'
    assert delivery.uncollected_m2z == 0
    assert delivery.evidence['billed_minutes'] == 31
    assert delivery.creator_collected_m2z == 39000
    assert delivery.platform_collected_m2z == 15000
    host.refresh_from_db()
    viewer.refresh_from_db()
    assert host.tuzis == 1039 and viewer.tuzis == 56
    assert not LedgerHold.objects.filter(pk=admission.hold_id).exists()
    retire.return_value = True
    sweep()
    retire.assert_called_once_with(cm.meeting_id, access.binding.participant_id)


@pytest.mark.parametrize('condition', ['unfunded', 'missing_join', 'ended'])
@pytest.mark.django_db(transaction=True)
def test_refused_renewal_keeps_paid_time_then_retries_exact_retirement(
        creator_factory, mocker, condition):
    _, _, cm, admission, access = due_access(creator_factory,
        balance=52 if condition == 'unfunded' else 110, joined=condition != 'missing_join')
    if condition == 'ended':
        cm.live_now = False
        cm.save(update_fields=['live_now'])
    retire = mocker.patch.object(ppv_access._RetirementClient, 'retire_participant',
        side_effect=[False, True])
    sweep()
    access.refresh_from_db()
    retire.assert_not_called()
    assert access.next_attempt_at == admission.admitted_at + timedelta(minutes=30)
    assert access.reserved_minutes == 30
    assert LedgerHold.objects.get(pk=admission.hold_id).amount == 52000
    elapsed_admission(admission, timezone.now() - timedelta(minutes=31))
    PpvParticipantRetirement.objects.filter(pk=access.pk).update(next_attempt_at=timezone.now())
    sweep()
    sweep()
    retire.assert_called_once_with(cm.meeting_id, access.binding.participant_id)
    access.refresh_from_db()
    assert access.attempts == 1 and not access.retired_at
    PpvParticipantRetirement.objects.filter(pk=access.pk).update(next_attempt_at=timezone.now())
    sweep()
    access.refresh_from_db()
    assert access.attempts == 2 and access.retired_at
    assert not PpvCreditDelivery.objects.exists()


def test_overrun_and_reuse_never_draw_unreserved_funds(creator_factory):
    host, viewer, _, admission, access = due_access(creator_factory, minutes=36)
    # 31 minutes delivered, with only the first 30 reserved.
    end = timezone.now() - timedelta(minutes=4)
    elapsed_admission(admission, end - timedelta(minutes=31))
    from dj.apps.dyte.test_ppv_credits import evidence_for
    from dj.apps.dyte.credit_recovery import capture_observation
    from dj.apps.dyte.ppv_credits import settle_credit_delivery
    key, evidence = evidence_for(admission, access.binding, joined=admission.admitted_at)
    evidence['left_at'] = end.isoformat()
    capture_observation(admission_id=admission.pk, event_key=key, evidence=evidence)
    delivery = settle_credit_delivery(admission_id=admission.pk, event_key=key, evidence=evidence)
    assert delivery.collection_reason == 'overrun'
    assert delivery.uncollected_m2z == 2000
    assert delivery.creator_collected_m2z == 37000
    assert delivery.platform_collected_m2z == 15000
    later, _ = settle(admission, access.binding, seconds=60)
    assert later.collection_reason == 'consumed' and later.uncollected_m2z == 2000
    host.refresh_from_db()
    viewer.refresh_from_db()
    assert host.tuzis == 1037 and viewer.tuzis == 58


@pytest.mark.parametrize('outcome', ['expired', 'released'])
def test_closed_hold_records_uncollected_delivery_without_debit(creator_factory, outcome):
    host, viewer, _, admission, binding = credit_fixture(creator_factory)
    if outcome == 'released':
        release_failed_admission(admission)
    else:
        LedgerHold.objects.filter(pk=admission.hold_id).update(
            expires_at=timezone.now()-timedelta(seconds=10))
    delivery, _ = settle(admission, binding)
    assert delivery.collection_reason == outcome
    assert not LedgerHold.objects.filter(pk=admission.hold_id).exists()
    assert delivery.uncollected_m2z == 4000
    host.refresh_from_db()
    viewer.refresh_from_db()
    assert host.tuzis == 0 and viewer.tuzis == 100


def test_unbound_viewer_has_no_financial_effect(creator_factory, api_client, keypair):
    cm, host, viewer = _ppv_meeting(creator_factory)
    event = uuid.uuid4()
    response = _post(api_client, keypair[0], _participant_left_payload(cm, viewer), event)
    assert response.status_code == 503
    assert not WebhookDelivery.objects.filter(pk=event).exists()
    host.refresh_from_db()
    viewer.refresh_from_db()
    assert host.tuzis == viewer.tuzis == 100


def test_broadcast_shortfall_recorded_once(creator_factory, api_client, keypair):
    cm, host = _broadcast(creator_factory, tuzis='1.5')
    body = _left_after(cm, 'Guest', 600)
    for _ in range(2):
        assert _post(api_client, keypair[0], body, uuid.uuid4()).status_code == 200
    review = LivestreamChargeReview.objects.get()
    assert review.host_id == host.pk and review.reason == 'host_fee_write_off'
    assert review.requested_m2z == 5000 and review.collected_m2z == 1500
    host.refresh_from_db()
    assert host.tuzis == 0


@pytest.mark.django_db(transaction=True)
def test_maintenance_requires_a_committed_claim_before_retirement(creator_factory, mocker):
    _, _, cm, _, access = due_access(creator_factory, minutes=36)
    due = access.next_attempt_at

    def retire_after_commit(*args):
        assert connection.get_autocommit()
        access.refresh_from_db()
        assert access.attempts == 1
        return True

    retire = mocker.patch.object(ppv_access._RetirementClient, 'retire_participant',
        side_effect=retire_after_commit)
    with transaction.atomic():
        sweep()
        access.refresh_from_db()
        assert access.next_attempt_at == due
        retire.assert_not_called()
    # A manually managed transaction has no enclosing atomic() block.
    assert not connection.in_atomic_block
    with patch.object(connections['default'], 'get_autocommit', return_value=False):
        sweep()
    access.refresh_from_db()
    assert access.next_attempt_at == due
    retire.assert_not_called()
    sweep()
    retire.assert_called_once_with(cm.meeting_id, access.binding.participant_id)
    access.refresh_from_db()
    assert access.retired_at is not None


@pytest.mark.django_db(transaction=True)
def test_due_item_error_cannot_starve_next_or_retry_forever(creator_factory, mocker):
    _, _, _, _, first = due_access(creator_factory, minutes=36)
    _, _, _, _, last = due_access(creator_factory, minutes=35)
    claim = ppv_access._claim

    def broken(admission, lease):
        if lease.pk == first.pk:
            raise RuntimeError('unavailable')
        return claim(admission, lease)

    mocker.patch.object(ppv_access, '_claim', side_effect=broken)
    retire = mocker.patch.object(ppv_access._RetirementClient, 'retire_participant', return_value=False)
    PpvParticipantRetirement.objects.filter(pk=last.pk).update(attempts=ppv_access.MAX_ATTEMPTS-1)
    sweep()
    first.refresh_from_db()
    last.refresh_from_db()
    assert first.next_attempt_at > timezone.now()
    assert last.review_required_at is not None
    sweep()
    retire.assert_called_once()


@pytest.mark.django_db(transaction=True)
def test_tick_and_request_deadlines_prevent_extra_provider_calls(mocker):
    due = mocker.patch.object(ppv_access, '_lease')
    request = mocker.patch.object(ppv_access.DyteClient, 'request')
    deadline = time.monotonic() - 1
    ppv_access.maintain_access(deadline=deadline)
    due.assert_not_called()
    with pytest.raises(TimeoutError):
        ppv_access._RetirementClient(deadline).request('DELETE', 'synthetic')
    request.assert_not_called()


def test_pre_reservation_credit_receipt_has_no_new_debit(creator_factory):
    # Test owner models an immutable version-one row to exercise forward recovery.
    host, viewer, _, admission, binding = credit_fixture(creator_factory)
    release_failed_admission(admission)
    sql('SET CONSTRAINTS ALL IMMEDIATE')
    sql('ALTER TABLE dyte_ppvcreditadmission DISABLE TRIGGER dyte_ppv_credit_admission_immutable')
    try:
        PpvCreditAdmission.objects.filter(pk=admission.pk).update(pricing_version=1, hold_id=None)
    finally:
        sql('ALTER TABLE dyte_ppvcreditadmission ENABLE TRIGGER dyte_ppv_credit_admission_immutable')
    delivery, _ = settle(admission, binding)
    assert delivery.collection_reason == 'unreserved' and delivery.uncollected_m2z == 4000
    host.refresh_from_db()
    viewer.refresh_from_db()
    assert host.tuzis == 0 and viewer.tuzis == 100


def test_live_sweep_shares_its_probe_budget_after_producer_recovery(mocker, settings):
    from dj.apps.dyte.tasks import sweep_live_meetings
    from dj.apps.dyte.test_sweep_bounds import _live_rooms
    settings.DYTE_LIVE_SWEEP_BUDGET_SECONDS = 45
    _live_rooms('share', [timezone.now()] * 5)
    clock = [100.0]
    order = []
    mocker.patch('dj.apps.dyte.tasks.time.monotonic', side_effect=lambda: clock[0])
    mocker.patch('dj.apps.dyte.producer.recover', side_effect=lambda: order.append('producer'))

    def maintain(*, deadline):
        assert deadline == 105.0
        order.append('paid')
        clock[0] = deadline

    def probe(*args, **kwargs):
        clock[0] += 10
        return 1

    mocker.patch.object(ppv_access, 'maintain_access', side_effect=maintain)
    count = mocker.patch('dj.apps.dyte.client.DyteClient.get_participants_count', side_effect=probe)
    sweep_live_meetings(timestamp=0)
    assert order == ['producer', 'paid']
    assert count.call_count == 4


@pytest.mark.parametrize('version', [0, 1])
def test_platform_net_creator_debt_and_fixed_hold_allocation(creator_factory, version):
    from dj.apps.economy.tests.test_foundation import activate_for_test
    from dj.apps.ledger.rollup import consume_split_batch
    from dj.apps.ledger.tests.test_spend_and_credit import in_debt

    def net(account):
        return sql('''SELECT coalesce(sum(
            CASE WHEN credit_account_id=ledger.sys(%s) THEN amount ELSE -amount END
        ),0) FROM ledger_transfer WHERE ledger.sys(%s) IN (debit_account_id,credit_account_id)''',
            [account, account])[0][0]

    host, viewer = creator_factory(tuzis=0), creator_factory(tuzis=100)
    if version:
        activate_for_test()
    in_debt(host, 1500)
    cm = live_ppv_meeting(host, Decimal('1.23'))
    admission = new_admission(host, viewer, cm)
    binding = bind_credit_participant(admission, str(uuid.uuid4()))
    elapsed_admission(admission, timezone.now()-timedelta(minutes=5))
    revenue = net('sys:platform_revenue')
    clearing = net('sys:ai_clearing')
    delivery, _ = settle(admission, binding)
    assert delivery.creator_credited_m2z == delivery.creator_debt_repaid_m2z == 1500
    assert delivery.platform_collected_m2z == 1000
    # The SQL settlement owns both creator legs, including debt repayment.
    assert sql("""SELECT t.code, src.key, dst.owner_id, dst.kind, t.amount
        FROM ledger_transfer t
        JOIN ledger_account src ON src.id=t.debit_account_id
        JOIN ledger_account dst ON dst.id=t.credit_account_id
        WHERE t.ref_kind='ppv_credit' AND t.ref_id=%s ORDER BY t.code""",
        [delivery.provider_key]) == [
            ('debt_repay', 'sys:platform_revenue', host.pk, 'user_debt', 1500),
            ('transfer', 'sys:platform_revenue', host.pk, 'user', 1500),
        ]
    assert sql('''SELECT usage->>'ppv_delivery', model_id, provider_m2z, developer_m2z,
            platform_m2z, cost_nusd FROM ledger_ai_usage WHERE hold_id=%s''',
        [admission.hold_id]) == [(delivery.provider_key, None, 0, 0, 4000, 0)]
    assert not sql('SELECT 1 FROM ledger_gateway_attempt WHERE hold_id=%s', [admission.hold_id])
    if version == 1:
        assert not sql('SELECT 1 FROM ledger_ai_split_queue')
        assert consume_split_batch() == 0
    else:
        assert net('sys:ai_clearing') - clearing == 4000
        assert consume_split_batch() == 1
    assert net('sys:ai_clearing') == clearing
    assert net('sys:platform_revenue') - revenue == 1000
    from dj.apps.economy.activity import page
    debits = [item for item in page(actor_id=viewer.pk)['results'] if item['direction']=='out']
    assert [(item['action'], item['amount_m2z']) for item in debits] == [('livestream', '4000')]
    viewer.refresh_from_db()
    host.refresh_from_db()
    assert viewer.tuzis == 96 and host.tuzis == Decimal('1.5')
