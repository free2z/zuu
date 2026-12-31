"""A permanent account reference for ZEC purchase memos.

The purchase memo names its account by username: ``{"act":"buy_2z","id":"alice"}``.
It may also carry ``"ref"``, the account's own deposit reference. A reference is
random, belongs to one account for good and does not change when the username
does. A memo that carries one buys 2Z only for the account both fields name;
any other combination is kept for manual resolution, never credited elsewhere.

References are handed out only while ``ZEC_DEPOSIT_REFERENCE_ENABLED`` is on.
Enable it once every reader of purchase memos supports them. Reading one from a
memo does not depend on that setting.
"""
import base64
import json
import re
import secrets

from django.conf import settings

PATTERN = re.compile(r'dep_[a-z2-7]{32}')


def issuing_enabled():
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


def recipients(*, memo_plain, username):
    """The account a purchase memo names, as a queryset of one or none.

    That is the username's account, if a reference in the memo agrees.
    """
    from dj.apps.g12f.models import Creator
    from .models import ZecDepositReference
    named = Creator.objects.filter(username=username)
    reference = named_in(memo_plain)
    if reference is None:
        return named
    return named.filter(pk__in=ZecDepositReference.objects.filter(
        reference=reference).values('account_id'))
