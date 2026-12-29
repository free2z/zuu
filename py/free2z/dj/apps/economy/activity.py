"""Read-only, actor-scoped projection of posted 2Z usage-credit journal entries.

Every row comes from ``ledger_transfer`` (posted journal legs). Nothing here
writes: no account is created, no receipt resolved, no hold released. The
only joins are owner-checked reads of the actor's own accounts, purchase
refund cursors and receipts.

Pagination is a keyset on the journal's ``(created_at, id)`` identity, newest
first. Each page reads at most ``page_size + 1`` legs per own account and side,
through the ``(debit_account_id, created_at)`` / ``(credit_account_id,
created_at)`` indexes, so the user's accounts are fixed before any monthly
partition is touched and there is no whole-ledger scan and no lifetime count.

A card or Zcash purchase posts up to two legs in one transaction: credits
added to the usage account (``purchase``) and owed balance repaid
(``debt_repay`` with ``meta.origin = 'purchase'``). They are merged into ONE
event only when the receipt's unique refund cursor proves the split: the
cursor belongs to the actor, every leg comes from that rail's clearing
account, all legs share one posting time, and their sum equals the cursor's
credited total. The merged event is emitted at its newest leg and every other
leg of the group is suppressed wherever it falls, so a group split across a
page boundary is neither duplicated nor dropped. Unproven legs are shown one
by one with ``issuance.status = 'unavailable'``.
"""
import base64
import hashlib
import json
import uuid
from datetime import datetime

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import connection
from django.db.models import Q
from django.utils.crypto import salted_hmac

from dj.apps.ledger.models import Account, Config, PurchaseRefund, Transfer


PAGE_SIZE = 25
MAX_PAGE_SIZE = 50
STATEMENT_TIMEOUT_MS = 3000
CURSOR_VERSION = 1
_CURSOR_SALT = 'dj.apps.economy.activity.cursor.v1'
_ID_SALT = 'dj.apps.economy.activity.id.v1'

_FIELDS = ('id', 'created_at', 'debit_account_id', 'credit_account_id', 'amount', 'code',
           'ref_kind', 'ref_id', 'meta')

#: Public rail names, keyed by the clearing account a purchase leg comes from.
RAILS = {'sys:clearing_stripe': 'card', 'sys:clearing_zec': 'zcash',
         'sys:clearing_iap_apple': 'apple', 'sys:clearing_iap_google': 'google'}

KINDS = ('purchase', 'sharing', 'membership', 'usage', 'grant', 'refund', 'reversal',
         'adjustment', 'other')
ACTIONS = ('ai', 'livestream', 'translation', 'comment', 'page', 'message', 'donation',
           'subscription', 'other')

_REVERSAL_CODES = ('clawback', 'clawback_debt', 'restore', 'markup_reversal')
_ADJUSTMENT_CODES = ('opening', 'legacy_adjustment', 'reservation_import', 'merge', 'writeoff')


class InvalidActivityCursor(ValueError):
    pass


def action_for(code, ref_kind):
    """A coarse, allowlisted category. The journal's own reference never leaves."""
    if code in ('ai_settle', 'ai_rollup', 'markup_reversal'):
        return 'ai'
    ref = ref_kind or ''
    if ref == 'donation':
        return 'donation'
    if ref == 'subscription':
        return 'subscription'
    if ref.startswith('ai_') or ref == 'hold':
        return 'ai'
    if ref.startswith('ppv') or ref == 'platform_fee':
        return 'livestream'
    if ref.startswith('translation'):
        return 'translation'
    if ref.startswith('comment'):
        return 'comment'
    if ref.startswith('page_'):
        return 'page'
    if ref == 'encrypted_chat_request':
        return 'message'
    return 'other'


def _public_id(actor_id, created_at, transfer_id):
    # Opaque, stable across reads, and different for every viewer: the
    # journal identity cannot be read back out of it.
    value = f'{actor_id}:{created_at.isoformat()}:{transfer_id}'
    return salted_hmac(_ID_SALT, value, algorithm='sha256').hexdigest()[:32]


def _fernet():
    key = hashlib.sha256(f'{_CURSOR_SALT}:{settings.SECRET_KEY}'.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encode_cursor(actor_id, created_at, transfer_id):
    payload = json.dumps({'v': CURSOR_VERSION, 'a': actor_id, 't': created_at.isoformat(),
                          'i': transfer_id}, separators=(',', ':'))
    return _fernet().encrypt(payload.encode()).decode()


def decode_cursor(token, actor_id):
    """``(created_at, id)`` of the last row of the previous page, bound to ``actor_id``."""
    try:
        value = json.loads(_fernet().decrypt(token.encode()))
        if (not isinstance(value, dict) or value.get('v') != CURSOR_VERSION
                or type(value.get('a')) is not int or value['a'] != actor_id
                or type(value.get('i')) is not int or value['i'] <= 0
                or not isinstance(value.get('t'), str)):
            raise InvalidActivityCursor
        created_at = datetime.fromisoformat(value['t'])
        if created_at.tzinfo is None:
            raise InvalidActivityCursor
        return created_at, value['i']
    except (InvalidToken, TypeError, ValueError, UnicodeError):
        raise InvalidActivityCursor from None


def _older_than(boundary):
    if boundary is None:
        return Q()
    at, transfer_id = boundary
    # The redundant upper bound lets the (account, created_at) index bound
    # the scan; the OR then breaks ties on the journal id.
    return Q(created_at__lte=at) & (Q(created_at__lt=at) | Q(created_at=at, id__lt=transfer_id))


def _key(row):
    return row['created_at'], row['id']


def _is_purchase_leg(row):
    return row['code'] == 'purchase' or (
        row['code'] == 'debt_repay' and (row['meta'] or {}).get('origin') == 'purchase')


def _unavailable():
    return {'status': 'unavailable', 'credited_m2z': None, 'usage_credited_m2z': None,
            'usage_debt_repaid_m2z': None}


def _prove_purchases(refs, *, user_id, debt_id, clearing):
    """``{(ref_kind, ref_id): proof}`` for groups whose split the cursor proves."""
    if not refs or user_id is None:
        return {}
    match = Q(pk__in=[])
    for ref_kind, ref_id in refs:
        match |= Q(ref_kind=ref_kind, ref_id=ref_id)
    cursors = {(row.ref_kind, row.ref_id): row for row in PurchaseRefund.objects.filter(
        match, account_id=user_id)}
    if not cursors:
        return {}
    match = Q(pk__in=[])
    for ref_kind, ref_id in cursors:
        match |= Q(ref_kind=ref_kind, ref_id=ref_id)
    own = [account for account in (user_id, debt_id) if account is not None]
    legs = {}
    # Only fulfilment legs: a later dispute restore under the same receipt
    # (code 'restore' / debt_repay origin 'restore') is its own event.
    for row in Transfer.objects.filter(match, credit_account_id__in=own).filter(
            Q(code='purchase') | Q(code='debt_repay', meta__origin='purchase')).values(*_FIELDS):
        legs.setdefault((row['ref_kind'], row['ref_id']), []).append(row)
    proven = {}
    for ref, cursor in cursors.items():
        group = legs.get(ref, [])
        source = clearing.get(f'sys:clearing_{cursor.rail}')
        added = sum(row['amount'] for row in group
                    if row['code'] == 'purchase' and row['credit_account_id'] == user_id)
        repaid = sum(row['amount'] for row in group
                     if row['code'] == 'debt_repay' and row['credit_account_id'] == debt_id
                     and (row['meta'] or {}).get('origin') == 'purchase')
        if (not group or source is None
                or any(row['debit_account_id'] != source or not _is_purchase_leg(row) for row in group)
                or len({row['created_at'] for row in group}) != 1
                or added + repaid != cursor.credited_m2z):
            continue
        proven[ref] = {
            'anchor': max(_key(row) for row in group),
            'members': {_key(row) for row in group},
            'rail': RAILS[f'sys:clearing_{cursor.rail}'],
            'issuance': {'status': 'credited', 'credited_m2z': str(added + repaid),
                         'usage_credited_m2z': str(added), 'usage_debt_repaid_m2z': str(repaid)},
        }
    return proven


def _received(actor_id, refs):
    """Owner-checked amount the provider actually received, keyed by receipt ref."""
    ids = {}
    for ref_kind, ref_id in refs:
        if ref_kind in ('stripe_transaction', 'zec_receipt') and ref_id.isdigit() and len(ref_id) < 19:
            ids.setdefault(ref_kind, set()).add(int(ref_id))
    result = {}
    if ids.get('stripe_transaction'):
        from dj.apps.ztripe.models import StripeTransaction
        for pk, amount in StripeTransaction.objects.filter(
                user_id=actor_id, pk__in=ids['stripe_transaction']).values_list('pk', 'amount'):
            result[('stripe_transaction', str(pk))] = {
                'currency': 'USD', 'amount_minor': str(amount), 'unit': 'cent'}
    if ids.get('zec_receipt'):
        from dj.apps.tuzis.models import ZecCreditReceipt
        for pk, amount in ZecCreditReceipt.objects.filter(
                creator_id=actor_id, pk__in=ids['zec_receipt']).values_list('pk', 'amount_zec'):
            zatoshi = amount * 100_000_000
            if zatoshi == zatoshi.to_integral_value() and zatoshi > 0:
                result[('zec_receipt', str(pk))] = {
                    'currency': 'ZEC', 'amount_minor': str(int(zatoshi)), 'unit': 'zatoshi'}
    return result


def _visible_counterparties(account_ids):
    """Usernames of active, undeleted user accounts only (moderation deactivates)."""
    if not account_ids:
        return {}
    return dict(Account.objects.filter(
        pk__in=account_ids, kind='user', owner__is_active=True,
        owner__deleted_at__isnull=True).values_list('pk', 'owner__username'))


def _ppv_debits(actor_id, rows):
    """Fixed reservations share one ledger code. Match only this viewer's PPV receipts."""
    from dj.apps.dyte.models import PpvCreditDelivery

    holds = []
    for row in rows:
        if row['code'] == 'ai_settle' and row['ref_kind'] == 'hold':
            try:
                holds.append(uuid.UUID(str(row['ref_id'])))
            except ValueError:
                continue
    if not holds:
        return set()
    return {(str(hold), transfer) for hold, transfer in PpvCreditDelivery.objects.filter(
        admission__viewer_id=actor_id, admission__hold_id__in=holds,
    ).values_list('admission__hold_id', 'evidence__hold_transfer_id')}


def page(*, actor_id, cursor=None, page_size=PAGE_SIZE):
    """One page of the actor's posted activity. Read-only; bounded per statement."""
    page_size = min(max(int(page_size), 1), MAX_PAGE_SIZE)
    boundary = decode_cursor(cursor, actor_id) if cursor else None
    with connection.cursor() as raw:
        # Transaction-local (the caller holds the transaction), so PgBouncer's
        # transaction pooling never carries it to another client.
        raw.execute("SELECT set_config('statement_timeout', %s, true)", [f'{STATEMENT_TIMEOUT_MS}ms'])
    own = dict(Account.objects.filter(owner_id=actor_id, kind__in=('user', 'user_debt'))
               .values_list('pk', 'kind'))
    user_id = next((pk for pk, kind in own.items() if kind == 'user'), None)
    debt_id = next((pk for pk, kind in own.items() if kind == 'user_debt'), None)
    coverage = Config.objects.filter(pk=True).values_list('dual_write_since', flat=True).first()
    if not own:
        return {'results': [], 'next_cursor': None, 'page_size': page_size, 'coverage_since': coverage}

    # One index-ordered, bounded read per own account and side; merged here.
    candidates = {}
    for account_id in own:
        for side in ('debit_account_id', 'credit_account_id'):
            for row in (Transfer.objects.filter(_older_than(boundary), **{side: account_id})
                        .order_by('-created_at', '-id').values(*_FIELDS)[:page_size + 1]):
                candidates[_key(row)] = row
    ordered = sorted(candidates.values(), key=_key, reverse=True)
    has_more = len(ordered) > page_size
    rows = ordered[:page_size]

    clearing = dict(Account.objects.filter(key__in=tuple(RAILS)).values_list('key', 'pk'))
    purchase_refs = {(row['ref_kind'], row['ref_id']) for row in rows if _is_purchase_leg(row)}
    proven = _prove_purchases(purchase_refs, user_id=user_id, debt_id=debt_id, clearing=clearing)
    received = _received(actor_id, purchase_refs)
    rail_by_account = {pk: RAILS[key] for key, pk in clearing.items()}
    others = {row['credit_account_id'] if row['debit_account_id'] in own else row['debit_account_id']
              for row in rows if row['code'] in ('transfer', 'debt_repay')} - set(own)
    counterparty_kinds = dict(Account.objects.filter(pk__in=others).values_list('pk', 'kind')) if others else {}
    visible = _visible_counterparties({pk for pk, kind in counterparty_kinds.items() if kind == 'user'})

    ppv_debits = _ppv_debits(actor_id, rows)
    results = []
    for row in rows:
        item = _entry(actor_id, row, own=own, proven=proven, received=received,
                      rail_by_account=rail_by_account, counterparty_kinds=counterparty_kinds,
                      visible=visible)
        if item is not None:
            if (row['ref_id'], row['id']) in ppv_debits:
                item['action'] = 'livestream'
            results.append(item)
    next_cursor = encode_cursor(actor_id, *_key(rows[-1])) if has_more and rows else None
    return {'results': results, 'next_cursor': next_cursor, 'page_size': page_size,
            'coverage_since': coverage}


def _entry(actor_id, row, *, own, proven, received, rail_by_account, counterparty_kinds, visible):
    debit_own = row['debit_account_id'] in own
    own_account = row['debit_account_id'] if debit_own else row['credit_account_id']
    other = row['credit_account_id'] if debit_own else row['debit_account_id']
    meta = row['meta'] if isinstance(row['meta'], dict) else {}
    code = row['code']
    item = {
        'id': _public_id(actor_id, *_key(row)), 'occurred_at': row['created_at'],
        'kind': 'other', 'action': None, 'direction': 'out' if debit_own else 'in',
        'amount_m2z': str(row['amount']), 'unit': 'm2Z',
        'owed_balance': own[own_account] == 'user_debt', 'rail': None, 'issuance': None,
        'received': None, 'counterparty': None,
    }
    if _is_purchase_leg(row) and not debit_own:
        ref = (row['ref_kind'], row['ref_id'])
        proof = proven.get(ref)
        if proof is not None and _key(row) in proof['members']:
            if _key(row) != proof['anchor']:
                return None   # emitted once, at the group's newest leg
            # Field assignment, not dict.update(): the URL-write guard cannot
            # tell that apart from QuerySet.update(), and this projection is a read.
            item['amount_m2z'] = proof['issuance']['credited_m2z']
            item['owed_balance'] = False
            item['issuance'] = proof['issuance']
        else:
            item['issuance'] = _unavailable()
        item['kind'] = 'purchase'
        item['rail'] = rail_by_account.get(row['debit_account_id'])
        item['received'] = received.get(ref)
        return item
    if code == 'transfer' or (code == 'debt_repay' and meta.get('origin') == 'transfer'):
        action = action_for(code, row['ref_kind'])
        item['action'] = action
        if counterparty_kinds.get(other) == 'user':
            item['kind'] = 'membership' if action == 'subscription' else 'sharing'
            # Anonymous donations are recorded only on notification events,
            # never in the journal, so an incoming row cannot tell a named
            # sender from an anonymous one: incoming senders stay hidden,
            # except membership charges, which already show the member.
            if debit_own or action == 'subscription':
                item['counterparty'] = visible.get(other)
        else:
            item['kind'] = 'sharing'   # e.g. a host's share of a livestream's charges
        return item
    if code == 'debt_repay':
        origin = meta.get('origin')
        item['kind'] = {'grant': 'grant', 'refund': 'refund', 'restore': 'reversal'}.get(origin, 'other')
        return item
    if code in ('spend', 'spend_up_to', 'ai_settle', 'ai_rollup'):
        item['kind'] = 'usage'
        item['action'] = action_for(code, row['ref_kind'])
    elif code == 'grant':
        item['kind'] = 'grant'
    elif code == 'refund':
        item['kind'] = 'refund'
        item['action'] = action_for(code, row['ref_kind'])
    elif code in _REVERSAL_CODES:
        item['kind'] = 'reversal'
    elif code in _ADJUSTMENT_CODES:
        item['kind'] = 'adjustment'
    return item
