"""A permanent account reference for ZEC purchase memos.

The purchase memo names its account by username: ``{"act":"buy_2z","id":"alice"}``.
It may also carry ``"ref"``, the account's own deposit reference. A reference is
random, belongs to one account for good and does not change when the username
does. A memo that carries one buys 2Z only for the account both fields name;
any other combination is kept for manual resolution.

``ZEC_DEPOSIT_REFERENCE_ENABLED`` governs all of it. While it is off no
reference is handed out and none is looked up: ``ref`` is ordinary memo data and
the username alone names the account. Set it on every process that reads
purchase memos before setting it on the web API.
"""
import base64
import json
import logging
import re
import secrets

from django.conf import settings
from django.db import DatabaseError, OperationalError, transaction

logger = logging.getLogger(__name__)
PATTERN = re.compile(r'dep_[a-z2-7]{32}')


class ReferenceLookupFailed(Exception):
    """The database could not say whose reference this is.

    Not the same as an unknown reference: the answer may exist. ``lasting``
    tells a failure that repeats until someone changes the deployment, such as
    a missing table, from one that passes, such as a timeout. Only the type of
    the database error is kept, because its text can quote the statement.
    """

    def __init__(self, error):
        self.lasting = not isinstance(error, OperationalError)
        super().__init__('deposit reference lookup failed '
            f'({type(error.__cause__ or error).__name__})')


def enabled():
    return settings.ZEC_DEPOSIT_REFERENCE_ENABLED


def _new_reference():
    # 160 random bits: 32 base32 characters with no padding.
    return 'dep_' + base64.b32encode(secrets.token_bytes(20)).decode('ascii').lower()


def reference_for(account_id):
    """The account's reference, made on first use and the same ever after."""
    from .models import ZecDepositReference
    row, _created = ZecDepositReference.objects.get_or_create(
        account_id=account_id, defaults={'reference': _new_reference()})
    return row.reference


def named_in(memo_plain):
    """The deposit reference in a purchase memo, or ``None``.

    ``ref`` is also a historical field with other contents. Only this module's
    own format is a deposit reference; everything else stays ordinary data.
    """
    try:
        payload = json.loads(memo_plain)
    except (ValueError, RecursionError):
        # The wallet reader also accepts an instruction with text around it.
        from dj.apps.g12f.management.commands.credit_creators import extract_json
        try:
            payload = json.loads(extract_json(memo_plain))
        except (ValueError, RecursionError):
            return None
    value = payload.get('ref') if isinstance(payload, dict) else None
    return value if isinstance(value, str) and PATTERN.fullmatch(value) else None


def _account_id(reference):
    """The account ``reference`` belongs to, or ``None`` if there is none.

    The lookup has its own savepoint, so a caller that sets one note aside goes
    on with the others in the same transaction.
    """
    from .models import ZecDepositReference
    try:
        with transaction.atomic():
            return ZecDepositReference.objects.filter(
                reference=reference).values_list('account_id', flat=True).first()
    except DatabaseError as exc:
        failure = ReferenceLookupFailed(exc)
        logger.error('zec_deposit_reference_lookup_failed: %s', failure)
        raise failure from None


def recipient(*, memo_plain, username, bound_to=None):
    """The account a purchase memo names, or ``None``.

    That is the username's account, if a reference in the memo agrees.
    ``bound_to`` is the account an earlier observation bound the note to.
    Raises :class:`ReferenceLookupFailed`; every reader of notes sets that note
    aside and goes on.
    """
    from dj.apps.g12f.models import Creator
    named = Creator.objects.filter(username=username)
    if bound_to is not None:
        named = named.filter(pk=bound_to)
    reference = named_in(memo_plain) if enabled() else None
    if reference is not None:
        account_id = _account_id(reference)
        if account_id is None:
            return None
        named = named.filter(pk=account_id)
    return named.first()
