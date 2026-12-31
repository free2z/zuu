"""Shared username namespace policy for every account-creation path."""
from unicodedata import normalize


# Reserved top-level names: a username equal to one of these would shadow a real
# page at /{username}. The site is mid-transition with BOTH UIs live, so this is
# the UNION of the real top-level route segments of the new SvelteKit UI
# (ts/svelte/free2z/src/routes/, incl. its (public)/ and (auth)/ route groups)
# and the classic React UI (ts/react/free2z/src/App.tsx), plus genuinely
# system-reserved names and nginx-owned routes. Be conservative: when unsure
# whether a name is a live route, keep it reserved.
# TODO: once the classic React UI is retired, prune the classic-only entries
# (ai, begin, events, find, micvizz, profile, secretbackdrop, storytime, tools).
# See  and.
FORBIDDEN_USERNAMES = [
    # System / backend-reserved names
    "api",
    "adminzzz",
    "feeds",
    "uploads",
    "uploadz",
    "djstatic",
    "static",
    "_app",
    "ws",
    "og",
    "sitemap",
    "docs",
    # Internal nginx locations also win route matching before creator URLs.
    "gcsproxy",
    "uploadsauth",
    "uploadsauth-uploadlimit",
    "uploadsauth-private",
    "uploadsauth-public",
    "uploadsauth-public-hls",
    # Operational endpoints owned by nginx/SvelteKit.
    "healthz",
    # CSP violation sink. nginx has an exact-match `location =
    # /csp-report` that always proxies to SvelteKit, so this name can never
    # resolve to a creator page again.
    "csp-report",
    "robots.txt",
    "sitemap.xml",
    "sitemap-v2.xml",
    "terms",
    "privacy-policy",
    # nginx UI-switch routes (only exist where both UIs are served)
    "try-new-ui",
    "classic-ui",
    # New SvelteKit UI top-level routes (routes/, (public)/, (auth)/)
    "article",
    "buy-2z",
    "checkout",
    "converse",
    "creators",
    "edit",
    "live",
    "login",
    "projects",
    "reset-password",
    "search",
    # `/tag/<slug>` topic hubs. nginx routes the whole `/tag/`
    # subtree to SvelteKit, so a creator holding this name could never be
    # reached at `/tag` again.
    "tag",
    "trending",
    # `/following`, the signed-in reader's feed. Probed 2026-12-14:
    # GET /api/creator/following/ -> 404, so no live creator holds it.
    "following",
    # The OIDC provider's pages: the consent screen at
    # `/oauth/authorize`, the account's connected apps at `/account/apps`,
    # and the developer console at `/developers/apps`. Probed 2026-09-27:
    # GET /api/creator/{oauth,account,developers}/ -> 404.
    "oauth",
    "account",
    "developers",
    # Legacy/canonical zPage route prefixes. Existing rows using these names
    # remain grandfathered; new registrations and renames into these
    # namespaces do not.
    "creator",
    "zpage",
    # Classic React UI top-level routes (App.tsx) — prune when classic retires
    "ai",
    "begin",
    "events",
    "find",
    "micvizz",
    "profile",
    "secretbackdrop",
    "storytime",
    "tools",
]


def is_forbidden_username(value: str) -> bool:
    """Check new names against the route and storage path conventions."""
    name = normalize("NFKC", value)
    return name.startswith(".") or name.endswith(".") or name.lower() in FORBIDDEN_USERNAMES


def _matching(queryset, username):
    """Rows of ``queryset`` whose ``username`` is ``username`` in any case."""
    from django.db.models import Q, Value
    from django.db.models.functions import Lower

    return queryset.alias(_username_lower=Lower("username")).filter(
        Q(username__iexact=username) | Q(_username_lower=Lower(Value(username)))
    )


def username_taken(username, *, account_id=None) -> bool:
    """Whether an account other than ``account_id`` has ``username`` now.

    Judged in the normalized form (NFKC) in which names are stored, here and in
    :func:`username_held`: a compatibility variant is the name it stands for.
    """
    from dj.apps.g12f.models import Creator

    return _matching(
        Creator.objects.all(), normalize("NFKC", username),
    ).exclude(pk=account_id).exists()


def username_held(username, *, account_id=None) -> bool:
    """Whether ``username`` is reserved for an account other than ``account_id``."""
    from django.utils import timezone

    from dj.apps.g12f.models import UsernameHold

    return _matching(
        UsernameHold.objects.filter(held_until__gt=timezone.now()),
        normalize("NFKC", username),
    ).exclude(creator_id=account_id).exists()


def username_unavailable(username, *, account_id=None) -> bool:
    """Whether ``account_id`` (or a new account) may not have ``username``.

    A name an account renamed away from stays reserved for that account
    (:class:`~dj.apps.g12f.models.UsernameHold`), so to everybody else it reads
    exactly like a name in use. Every path that gives an account a name asks
    here.

    Accounts are read before holds. A rename moves its old name from one to the
    other in one transaction, so a name already gone from the first read is
    found by the second.
    """
    return username_taken(username, account_id=account_id) or username_held(
        username, account_id=account_id,
    )


def release_expired_holds() -> int:
    """Delete the rows of names that are no longer reserved."""
    from django.utils import timezone

    from dj.apps.g12f.models import UsernameHold

    return UsernameHold.objects.filter(held_until__lte=timezone.now()).delete()[0]


class RenameLimitReached(Exception):
    """The account already holds as many earlier names as it may."""

    def __init__(self, next_release):
        self.next_release = next_release
        super().__init__(
            "You have changed your username too many times recently. Your "
            "earlier names are still reserved for you. You can go back to one "
            f"of them, or choose a new name after {next_release:%B %-d, %Y}."
        )


def record_rename(account_id, old, new, *, limited=True) -> None:
    """Reserve ``old`` for the account that just changed its name to ``new``.

    Both are names as stored, and are compared as stored.

    Call it in the transaction that writes the rename, with the account row
    locked and ``old`` read from that row. A change of case alone releases
    nothing. Going back to a held name ends its hold.

    One account may hold :data:`settings.USERNAME_HOLD_MAX_PER_ACCOUNT` names;
    past that the rename is refused (:class:`RenameLimitReached`) rather than
    an earlier name given up, so a released name is always held. ``limited``
    is false for staff.
    """
    from datetime import timedelta

    from django.conf import settings
    from django.utils import timezone

    from dj.apps.g12f.models import UsernameHold

    if old.lower() == new.lower():
        return
    now = timezone.now()
    # The new name is in use now, whoever it was held for before.
    _matching(UsernameHold.objects.all(), new).delete()
    _matching(UsernameHold.objects.all(), old).delete()
    if settings.USERNAME_HOLD_DAYS <= 0:
        return
    live = UsernameHold.objects.filter(
        creator_id=account_id, held_until__gt=now,
    ).order_by("held_until")
    if limited and live.count() >= settings.USERNAME_HOLD_MAX_PER_ACCOUNT:
        raise RenameLimitReached(live.first().held_until)
    UsernameHold.objects.create(
        creator_id=account_id, username=old, released_at=now,
        held_until=now + timedelta(days=settings.USERNAME_HOLD_DAYS),
    )


def username_status(value, *, account=None):
    """Apply the Creator field's NFKC normalization and the naming policy.

    Returns the normalized name, the one to store, and ``available``,
    ``taken`` or ``invalid``. ``account`` is the account that is renaming: its
    own name and the names held for it are not taken, and it may change the
    case of a name that was reserved for the site after it had it.
    """
    from django.core.exceptions import ValidationError as DjangoValidationError
    from dj.apps.g12f.models import Creator

    if not isinstance(value, str) or len(value) > 150:
        return None, "invalid"
    username = Creator.normalize_username(value.strip())
    try:
        Creator._meta.get_field("username").clean(username, None)
    except DjangoValidationError:
        return username, "invalid"
    keeping = account is not None and account.username.lower() == username.lower()
    account_id = account.pk if account is not None else None
    if username_taken(username, account_id=account_id) or (
        not keeping and username_held(username, account_id=account_id)
    ):
        return username, "taken"
    if not keeping and is_forbidden_username(username):
        return username, "invalid"
    return username, "available"
