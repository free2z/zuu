"""Read-only credit activity (#1300) against real PostgreSQL and the real ledger."""
import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from dj.apps.economy import activity
from dj.apps.ledger import api
from dj.apps.ledger.models import Account, PurchaseRefund, Transfer
from dj.apps.tuzis import ledger

URL = '/api/economy/credit-activity/'


def read(client, actor, **params):
    response = client.get(URL, {'expected_actor_id': actor.pk, **params})
    assert response.status_code == 200, response.data
    assert response.data['actor_id'] == actor.pk
    assert response['Cache-Control'] == 'no-store'
    return response.data


def read_all(client, actor, page_size):
    seen, token = [], None
    for _ in range(100):
        data = read(client, actor, page_size=page_size, **({'cursor': token} if token else {}))
        seen.extend(data['results'])
        token = data['next_cursor']
        if token is None:
            return seen
    raise AssertionError('pagination did not terminate')


def card_purchase(creator, m2z, idem):
    from dj.apps.ztripe.models import StripeTransaction
    row = StripeTransaction.objects.create(user=creator, amount=m2z // 1000 * 2, tuzis_credited=m2z // 1000,
                                           stripe_charge_id=f'pi_{idem}')
    api.credit_purchase(creator.pk, m2z, 'stripe', 'stripe_transaction', str(row.pk), idem)
    return row


def owe(creator, m2z, idem):
    api.ensure_account(creator.pk)
    api.clawback(creator.pk, m2z, 'sys:clearing_stripe', 'clawback', 'dispute', 'stripe_transaction', f'old-{idem}', idem)


@pytest.fixture
def actor(api_client, creator_factory):
    creator = creator_factory(tuzis=0)
    api_client.force_authenticate(creator)
    return creator


@pytest.mark.django_db
def test_card_purchase_is_one_proven_event_with_received_amount(api_client, actor):
    card_purchase(actor, 100_000, 'plain')
    [item] = read(api_client, actor)['results']
    assert item['kind'] == 'purchase' and item['direction'] == 'in' and item['rail'] == 'card'
    assert item['amount_m2z'] == '100000' and item['unit'] == 'm2Z' and item['owed_balance'] is False
    assert item['issuance'] == {'status': 'credited', 'credited_m2z': '100000',
                                'usage_credited_m2z': '100000', 'usage_debt_repaid_m2z': '0'}
    assert item['received'] == {'currency': 'USD', 'amount_minor': '200', 'unit': 'cent'}
    assert item['counterparty'] is None and len(item['id']) == 32


@pytest.mark.django_db
@pytest.mark.parametrize('debt,added,repaid', [(40_000, '60000', '40000'), (150_000, '0', '100000')])
def test_purchase_repaying_owed_balance_merges_legs_and_sums(api_client, actor, debt, added, repaid):
    owe(actor, debt, f'debt-{debt}')
    card_purchase(actor, 100_000, f'split-{debt}')
    purchases = [item for item in read(api_client, actor)['results'] if item['kind'] == 'purchase']
    assert len(purchases) == 1
    issuance = purchases[0]['issuance']
    assert issuance['status'] == 'credited' and purchases[0]['amount_m2z'] == '100000'
    assert (issuance['usage_credited_m2z'], issuance['usage_debt_repaid_m2z']) == (added, repaid)
    assert int(issuance['usage_credited_m2z']) + int(issuance['usage_debt_repaid_m2z']) == int(issuance['credited_m2z'])


@pytest.mark.django_db
def test_compound_purchase_split_across_page_boundary_appears_once(api_client, actor):
    owe(actor, 40_000, 'boundary-debt')
    card_purchase(actor, 100_000, 'boundary')
    items = read_all(api_client, actor, page_size=1)
    purchases = [item for item in items if item['kind'] == 'purchase']
    assert len(purchases) == 1 and purchases[0]['issuance']['credited_m2z'] == '100000'
    assert len({item['id'] for item in items}) == len(items)


@pytest.mark.django_db
def test_unproven_purchase_legs_render_unavailable_never_credited(api_client, actor):
    api.ensure_account(actor.pk)
    user = Account.objects.get(key=f'user:{actor.pk}')
    # A posted purchase leg with no refund cursor (e.g. a historical import).
    api.post_transfer(api.system_account_id('sys:clearing_stripe'), user.pk, 5_000, 'purchase',
                      'stripe_transaction', '999999', None, None)
    # A nominal backfill cursor whose journal does not add up is not proof either.
    row = card_purchase(actor, 7_000, 'nominal')
    PurchaseRefund.objects.filter(ref_kind='stripe_transaction', ref_id=str(row.pk)).update(credited_m2z=9_000)
    items = read(api_client, actor)['results']
    assert [item['kind'] for item in items] == ['purchase', 'purchase']
    for item in items:
        assert item['issuance'] == {'status': 'unavailable', 'credited_m2z': None,
                                    'usage_credited_m2z': None, 'usage_debt_repaid_m2z': None}
    assert {item['amount_m2z'] for item in items} == {'5000', '7000'}
    # No owner-checked receipt exists for the import: the amount received is unavailable.
    assert [item['received'] for item in items if item['amount_m2z'] == '5000'] == [None]


@pytest.mark.django_db
def test_zcash_purchase_reports_zatoshi(api_client, actor):
    from decimal import Decimal
    from dj.apps.tuzis.models import ZecCreditReceipt
    fields = {field.name for field in ZecCreditReceipt._meta.get_fields()}
    values = {'creator': actor, 'txid': 'ab' * 32, 'pool': 'orchard', 'output_index': 0,
              'amount_zec': Decimal('0.01234567'), 'tuzis_credited': 3}
    receipt = ZecCreditReceipt.objects.create(**{key: value for key, value in values.items() if key in fields})
    api.credit_purchase(actor.pk, 3_000, 'zec', 'zec_receipt', str(receipt.pk), 'zec-1')
    [item] = read(api_client, actor)['results']
    assert item['rail'] == 'zcash' and item['issuance']['status'] == 'credited'
    assert item['received'] == {'currency': 'ZEC', 'amount_minor': '1234567', 'unit': 'zatoshi'}


@pytest.mark.django_db
def test_sharing_hides_incoming_senders_and_inactive_recipients(api_client, actor, creator_factory):
    fan = creator_factory(tuzis=0)
    card_purchase(fan, 50_000, 'fan-funds')
    card_purchase(actor, 50_000, 'actor-funds')
    ledger.transfer(fan, actor, 3, action='donation')        # might have been anonymous
    star = creator_factory(tuzis=0)
    ledger.transfer(actor, star, 2, action='donation')
    gone = creator_factory(tuzis=0)
    ledger.transfer(actor, gone, 1, action='donation')
    type(gone).objects.filter(pk=gone.pk).update(is_active=False)

    shared = [item for item in read(api_client, actor)['results'] if item['kind'] == 'sharing']
    by_amount = {item['amount_m2z']: item for item in shared}
    assert by_amount['3000']['direction'] == 'in' and by_amount['3000']['counterparty'] is None
    assert by_amount['2000']['direction'] == 'out' and by_amount['2000']['counterparty'] == star.username
    assert by_amount['1000']['counterparty'] is None
    assert {item['action'] for item in shared} == {'donation'}
    assert fan.username not in str(read(api_client, actor))


@pytest.mark.django_db
def test_membership_charge_and_usage_classification(api_client, actor, creator_factory):
    member = creator_factory(tuzis=0)
    card_purchase(member, 50_000, 'member-funds')
    ledger.transfer(member, actor, 5, action='subscription')
    ledger.debit(member, 1, action='ai_completion')
    api_client.force_authenticate(member)
    items = read(api_client, member)['results']
    usage = next(item for item in items if item['kind'] == 'usage')
    assert (usage['action'], usage['direction'], usage['amount_m2z']) == ('ai', 'out', '1000')
    charge = next(item for item in items if item['kind'] == 'membership')
    assert (charge['direction'], charge['counterparty']) == ('out', actor.username)
    api_client.force_authenticate(actor)
    [received] = read(api_client, actor)['results']
    assert (received['kind'], received['direction'], received['counterparty']) == ('membership', 'in', member.username)


@pytest.mark.django_db(transaction=True)
def test_keyset_equal_timestamps_and_inserts_during_paging(api_client, actor):
    card_purchase(actor, 100_000, 'keyset-funds')
    with transaction.atomic():   # one transaction: every leg shares created_at
        for _ in range(7):
            ledger.debit(actor, 1, action='comment_vote')
    stamps = Transfer.objects.filter(code='spend').values_list('created_at', flat=True)
    assert len(set(stamps)) == 1
    first = read(api_client, actor, page_size=3)
    for _ in range(4):                       # newer rows arrive mid-paging
        ledger.debit(actor, 1, action='page_vote')
    seen = list(first['results'])
    token = first['next_cursor']
    while token:
        data = read(api_client, actor, page_size=3, cursor=token)
        seen.extend(data['results'])
        token = data['next_cursor']
    ids = [item['id'] for item in seen]
    assert len(ids) == len(set(ids)) == 8    # 7 equal-timestamp spends + 1 purchase; no late inserts
    stamps = [item['occurred_at'] for item in seen]
    assert stamps == sorted(stamps, reverse=True)
    assert len(read_all(api_client, actor, page_size=2)) == 12


@pytest.mark.django_db
def test_other_accounts_history_and_cursors_are_refused(api_client, actor, creator_factory):
    other = creator_factory(tuzis=0)
    card_purchase(other, 10_000, 'other-1')
    card_purchase(other, 10_000, 'other-2')
    assert read(api_client, actor)['results'] == []
    api_client.force_authenticate(other)
    token = read(api_client, other, page_size=1)['next_cursor']
    assert token
    api_client.force_authenticate(actor)
    stolen = api_client.get(URL, {'cursor': token})
    assert stolen.status_code == 400 and stolen.data['code'] == 'invalid_cursor'
    switched = api_client.get(URL, {'expected_actor_id': other.pk})
    assert switched.status_code == 409 and switched.data['code'] == 'actor_changed'
    assert 'results' not in switched.data


@pytest.mark.django_db
@pytest.mark.parametrize('query', [{'page_size': '0'}, {'page_size': '51'}, {'page_size': 'x'},
                                   {'cursor': 'not-a-cursor'}])
def test_invalid_paging_input_is_refused(api_client, actor, query):
    response = api_client.get(URL, query)
    assert response.status_code == 400 and response.data['code'] in ('invalid_request', 'invalid_cursor')


@pytest.mark.django_db
def test_read_and_retry_never_write(api_client, actor, creator_factory):
    # An account with no ledger rows: the read must not open one.
    assert read(api_client, actor)['results'] == []
    assert not Account.objects.filter(owner_id=actor.pk).exists()
    owe(actor, 1_000, 'rw-debt')
    card_purchase(actor, 5_000, 'rw')
    before = (Transfer.objects.count(), list(Account.objects.order_by('pk').values_list('balance', 'held')),
              list(PurchaseRefund.objects.order_by('pk').values_list('credited_m2z', 'refunded_m2z')))
    with CaptureQueriesContext(connection) as queries:
        for _ in range(2):
            read(api_client, actor, page_size=1)
        api_client.get(URL, {'cursor': 'bad'})
    statements = [query['sql'].lstrip().upper() for query in queries.captured_queries]
    writes = [sql for sql in statements if not sql.startswith(('SELECT', 'SAVEPOINT', 'RELEASE SAVEPOINT', 'ROLLBACK TO SAVEPOINT'))]
    assert writes == []
    after = (Transfer.objects.count(), list(Account.objects.order_by('pk').values_list('balance', 'held')),
             list(PurchaseRefund.objects.order_by('pk').values_list('credited_m2z', 'refunded_m2z')))
    assert before == after


@pytest.mark.django_db
def test_database_failure_is_unavailable_not_empty(api_client, actor, monkeypatch):
    from django.db import DatabaseError

    def broken(**kwargs):
        raise DatabaseError('canceling statement due to statement timeout')
    monkeypatch.setattr(activity, 'page', broken)
    response = api_client.get(URL)
    assert response.status_code == 503 and response.data['code'] == 'activity_unavailable'
    assert 'results' not in response.data


@pytest.mark.django_db
def test_delegated_bearer_is_refused(api_client, actor):
    response = api_client.get(URL, HTTP_AUTHORIZATION='Bearer sdk-token')
    assert response.status_code == 403


def test_cursor_is_actor_bound_and_tamper_evident():
    from datetime import datetime, timezone
    token = activity.encode_cursor(7, datetime(2026, 1, 2, tzinfo=timezone.utc), 42)
    assert activity.decode_cursor(token, 7) == (datetime(2026, 1, 2, tzinfo=timezone.utc), 42)
    # Fernet ciphertext is urlsafe base64, so digits can appear by chance.
    # Quotes and colons are outside that alphabet: plaintext JSON still fails.
    assert '"i":42' not in token
    assert 'T00:00:00' not in token
    assert '"' not in token and ':' not in token
    for actor, value in ((8, token), (7, token[:-2] + 'AA'), (7, 'x')):
        with pytest.raises(activity.InvalidActivityCursor):
            activity.decode_cursor(value, actor)


@pytest.mark.parametrize('code,ref,expected', [
    ('spend', 'ai_completion', 'ai'), ('ai_settle', 'hold', 'ai'), ('spend_up_to', 'ppv_credit_platform', 'livestream'),
    ('spend_up_to', 'platform_fee', 'livestream'), ('spend', 'translation', 'translation'),
    ('spend', 'comment_reply', 'comment'), ('spend', 'page_fund', 'page'),
    ('transfer', 'encrypted_chat_request', 'message'), ('spend', 'stripe_transaction', 'other'),
    ('spend', '', 'other')])
def test_action_categories_are_allowlisted(code, ref, expected):
    assert activity.action_for(code, ref) == expected


@pytest.mark.django_db
def test_dispute_and_restore_do_not_unprove_the_original_purchase(api_client, actor):
    row = card_purchase(actor, 10_000, 'disputed')
    ledger.debit(actor, 10, action='ai_completion')               # spent: the clawback becomes owed
    api.refund_purchase(actor.pk, 'stripe_transaction', str(row.pk), 10_000, 'dispute', 'dispute-lost')
    api.restore_purchase(actor.pk, 'stripe_transaction', str(row.pk), 0, 'dispute-won')
    items = read(api_client, actor)['results']
    [purchase] = [item for item in items if item['kind'] == 'purchase']
    assert purchase['issuance']['status'] == 'credited' and purchase['amount_m2z'] == '10000'
    reversals = [item for item in items if item['kind'] == 'reversal']
    assert {item['direction'] for item in reversals} == {'in', 'out'}
    assert any(item['owed_balance'] for item in reversals)
