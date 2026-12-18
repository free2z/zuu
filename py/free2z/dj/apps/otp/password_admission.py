"""Credential-stuffing control for ``POST /api/token/password/``.

The website's password login is protected against automated guessing by a
single-use reCAPTCHA grant (``g12f.captcha``); ``settings.py`` explains why
its per-address rate is not, and cannot be, that control. A native client
cannot show reCAPTCHA, and this codebase has no native app attestation to
put in its place, so the bearer-token password login carries two counters
that are not keyed on the caller's address instead:

* **Per username.** Every attempt claims one slot for the lower-cased
  username *before* any database lookup or password hash, whether or not the
  account exists, so the refusal is the same for real and unknown names and
  costs the attacker no hash. A verified password releases the account's
  slots. After :data:`USERNAME_FAILURE_LIMIT` unreleased attempts the
  username is refused on this route until the window, which starts at the
  first failure and is not extended, expires. That bounds a distributed
  guesser to that many passwords per account per window, from any number of
  addresses. The cost is that anyone can pause one account's *native
  password* sign-in for a window by failing on purpose; the website (with
  its captcha), social, Zcash and passkey sign-in are untouched.

* **Global.** Credential stuffing tries each account once, which a
  per-account limit never sees. Every attempt also claims a slot in one
  deployment-wide counter and a verified password hands it back, so the
  counter holds failed passwords only. Past :data:`global_failure_limit`
  failures in a window, every password attempt on this route is refused
  (503 ``temporarily_unavailable``) without being checked, until the window
  expires. While refusing, the route answers no password guess at all; the
  cost is a native password sign-in outage while an attack is under way,
  logged at ERROR so it pages. The limit is a setting so operators can raise
  it if real traffic ever approaches it.

Both counters live on the credential-throttle cache, which raises on an
outage (``FailClosedAuthThrottleMixin``), and a counter that cannot be read or
claimed refuses the attempt: an unavailable store must not become an
unmetered guessing lane. They share ``TOTP_ATTEMPT_NAMESPACE`` with the OTP
budgets so environments sharing a cache do not share counts.

The claim happens before the check, so concurrent attempts cannot all pass a
"read, then count later" gate: the limit holds under concurrency.
"""
from __future__ import annotations

import enum
import hashlib
import json
import logging
from dataclasses import dataclass

from django.conf import settings

from dj.free2z.throttling import _auth_throttle_cache

from .utils import TotpAttemptNamespaceUnavailable, _totp_attempt_namespace

logger = logging.getLogger(__name__)

USERNAME_FAILURE_LIMIT = 10
USERNAME_WINDOW_SECONDS = 15 * 60

GLOBAL_WINDOW_SECONDS = 10 * 60
DEFAULT_GLOBAL_FAILURE_LIMIT = 100

GLOBAL_BRAKE_EVENT = "password_token_global_brake"

_cache = _auth_throttle_cache()


def global_failure_limit() -> int:
    value = getattr(settings, "PASSWORD_TOKEN_GLOBAL_FAILURE_LIMIT", None)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return DEFAULT_GLOBAL_FAILURE_LIMIT


class Refusal(enum.Enum):
    UNAVAILABLE = "unavailable"
    USERNAME_EXHAUSTED = "username_exhausted"
    GLOBAL_BRAKE = "global_brake"


@dataclass
class Admission:
    """One admitted attempt; call exactly one of its methods afterwards."""

    username_key: str
    global_key: str

    def password_verified(self) -> None:
        """The password was right: release both slots this attempt holds."""
        _forget(self.username_key)
        _release(self.global_key)

    def password_refused(self) -> None:
        """The password was wrong: the slots stay spent. Nothing to do."""


class _Unavailable(Exception):
    pass


def _key(scope: str, identifier: str) -> str:
    return f"password-token:v1:{_totp_attempt_namespace()}:{scope}:{identifier}"


def _username_identifier(username: str) -> str:
    # Lower-cased like the lookup (``username__iexact``) and hashed so a
    # caller-chosen string never becomes part of a cache key.
    return hashlib.sha256(
        username.lower().encode("utf-8", errors="surrogatepass")
    ).hexdigest()


def _claim(key: str, timeout: int) -> int:
    try:
        if _cache.add(key, 1, timeout=timeout):
            return 1
        try:
            return int(_cache.incr(key))
        except ValueError:
            # Expired between add() and incr(): start a fresh window once.
            if _cache.add(key, 1, timeout=timeout):
                return 1
            return int(_cache.incr(key))
    except Exception as exc:
        raise _Unavailable from exc


def _release(key: str) -> None:
    try:
        _cache.decr(key)
    except ValueError:
        pass  # the window already expired
    except Exception:
        logger.warning("password-token counter release unavailable", exc_info=True)


def _forget(key: str) -> None:
    try:
        _cache.delete(key)
    except Exception:
        logger.warning("password-token counter reset unavailable", exc_info=True)


def admit(username: str) -> Admission | Refusal:
    """Claim this attempt's slots, or say why the attempt is refused."""
    try:
        username_key = _key("username", _username_identifier(username))
        global_key = _key("global", "failures")
    except TotpAttemptNamespaceUnavailable:
        logger.error("password-token counter namespace is not configured")
        return Refusal.UNAVAILABLE
    try:
        if _claim(username_key, USERNAME_WINDOW_SECONDS) > USERNAME_FAILURE_LIMIT:
            return Refusal.USERNAME_EXHAUSTED
    except _Unavailable:
        logger.exception("password-token username counter unavailable")
        return Refusal.UNAVAILABLE
    try:
        failures = _claim(global_key, GLOBAL_WINDOW_SECONDS)
    except _Unavailable:
        logger.exception("password-token global counter unavailable")
        _release(username_key)
        return Refusal.UNAVAILABLE
    limit = global_failure_limit()
    if failures > limit:
        # Not this account's fault: hand its slot back. The global slot
        # stays spent, so a sustained attack keeps the brake on.
        _release(username_key)
        if failures == limit + 1:
            logger.error(json.dumps({
                "severity": "ERROR",
                "event": GLOBAL_BRAKE_EVENT,
                "message": (
                    "Native password login refused: more than "
                    f"{limit} failed passwords within {GLOBAL_WINDOW_SECONDS}s. "
                    "Every password attempt on /api/token/password/ is "
                    "refused until the window expires."
                ),
            }, separators=(",", ":")))
        return Refusal.GLOBAL_BRAKE
    return Admission(username_key, global_key)
