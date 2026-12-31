"""Shared reCAPTCHA verification for registration, login and MFA.

A successful verification starts a short-lived counter at one. Registration
requires a fresh solve. Immediate login and subsequent MFA attempts can use
the same token and sign-in details while the grant has time and uses left.

All workers must share Django's SECRET_KEY and the grant cache. Workers
using token-only grants and workers using bound grants cannot share an
in-flight verification. Switching versions can require a fresh challenge.
"""

import json
import logging
from datetime import datetime, timezone as dt_timezone

import requests
from django.conf import settings
from django.core.cache import caches
from django.core.cache.backends.locmem import LocMemCache
from django.utils import timezone
from django.utils.crypto import salted_hmac

logger = logging.getLogger(__name__)

CAPTCHA_TOKEN_LIFETIME_SECONDS = 120
# Registration, login and up to eight second-factor attempts.
CAPTCHA_GRANT_MAX_USES = 10
DUPLICATE_ERROR_CODE = "timeout-or-duplicate"
# Far above any token the provider issues. Longer input is refused unsent.
CAPTCHA_TOKEN_MAX_LENGTH = 16 * 1024
# The provider's documented answers about the token. Anything else is not
# repeated in a log.
PROVIDER_ERROR_CODES = frozenset({
    "missing-input-response", "invalid-input-response", "bad-request",
    DUPLICATE_ERROR_CODE,
})
# Its answers about this deployment's own key: the token was never judged.
PROVIDER_KEY_ERROR_CODES = frozenset({"missing-input-secret", "invalid-input-secret"})
CAPTCHA_UNAVAILABLE_MESSAGE = (
    "reCAPTCHA verification is temporarily unavailable. Please try again."
)


class CaptchaUnavailable(Exception):
    """The caller should return a retryable 503 for this verification."""


def _unavailable(event, operation):
    # Provider errors and cache exceptions can contain tokens or connection
    # details. Keep the log fields independent of the request and exception.
    logger.warning(json.dumps(
        {
            "severity": "WARNING",
            "message": "reCAPTCHA verification unavailable",
            "event": event,
            "operation": operation,
        },
        separators=(",", ":"),
    ))
    return CaptchaUnavailable(CAPTCHA_UNAVAILABLE_MESSAGE)


def _rejected(reason, errors=()):
    """Record a token that was judged and refused, and return the refusal.

    The caller answers the client with its usual 4xx. This is the client's
    mistake, not an outage, so it never shares an event name with
    :func:`_unavailable`, whose events page an operator.
    """
    logger.info(json.dumps(
        {
            "severity": "INFO",
            "message": "reCAPTCHA answer rejected",
            "event": "captcha_response_rejected",
            "reason": reason,
            "errors": sorted(
                code for code in PROVIDER_ERROR_CODES if code in errors
            ),
        },
        separators=(",", ":"),
    ))
    return False


def _well_formed(token):
    """Whether ``token`` could have come from the provider's widget.

    Its tokens are short and ASCII. Anything else is refused as the client's
    mistake, without asking the provider.
    """
    return (
        isinstance(token, str)
        and bool(token.strip())
        and len(token) <= CAPTCHA_TOKEN_MAX_LENGTH
        and token.isascii()
    )


def _grant_key(token, username, password):
    """Bind one solve to the primary fields, excluding the changing OTP.

    Registration receives raw fields before validation. Match the surrounding
    whitespace trimming of the login serializer. Only the combined keyed
    digest goes into the cache key.
    """
    namespace = getattr(settings, "CAPTCHA_GRANT_NAMESPACE", "free2z")
    digest = salted_hmac(
        "free2z.captcha.grant.v2",
        json.dumps([token, username.strip(), password.strip()], separators=(",", ":")),
        algorithm="sha256",
    ).hexdigest()
    return f"captcha-grant:{namespace}:v2:{digest}"


def _grant_ttl(payload, now=None):
    """Bound retention by the remaining challenge lifetime, when supplied."""
    if "challenge_ts" not in payload:
        return CAPTCHA_TOKEN_LIFETIME_SECONDS
    try:
        challenge = datetime.fromisoformat(payload["challenge_ts"])
    except (TypeError, ValueError):
        return 0
    if challenge.tzinfo is None:
        challenge = challenge.replace(tzinfo=dt_timezone.utc)
    elapsed = ((now or timezone.now()) - challenge).total_seconds()
    remaining = CAPTCHA_TOKEN_LIFETIME_SECONDS - elapsed
    if remaining <= 0:
        return 0
    return max(1, min(CAPTCHA_TOKEN_LIFETIME_SECONDS, int(remaining)))


# django-redis stores integers directly. Check the lifetime and spend a use in
# one command. The high-level incr() can fall back to GET and SET on a Redis
# command error, losing atomicity and changing the expiry.
_CONSUME_GRANT = """
local ttl = redis.call("PTTL", KEYS[1])
if ttl == -2 or ttl == 0 then return 0 end
if ttl < 0 or ttl > tonumber(ARGV[1]) then return -1 end
local count = redis.call("GET", KEYS[1])
if not count or not string.match(count, "^[1-9]%d*$") then return -1 end
if tonumber(count) >= tonumber(ARGV[2]) then return 0 end
return redis.call("INCR", KEYS[1])
"""


def _consume_local(store, key):
    """LocMemCache enforces expiry on both reads and atomic increments."""
    missing = object()
    current = store.get(key, missing)
    if current is missing:
        return False
    if type(current) is not int or current < 1:
        raise ValueError
    if current >= CAPTCHA_GRANT_MAX_USES:
        return False
    try:
        uses = store.incr(key)
    except ValueError:
        return False  # expired before the increment
    if type(uses) is not int or uses <= current:
        raise ValueError
    # Concurrent requests may have spent the last available use.
    return uses <= CAPTCHA_GRANT_MAX_USES


def _charge_grant(key, *, ttl=None):
    """Create on verified success only, or spend one existing use."""
    operation = "open" if ttl is not None else "consume"
    try:
        backend = caches["default"]
        local = isinstance(backend, LocMemCache)
        # Use django-redis's client so IGNORE_EXCEPTIONS cannot hide failures.
        store = backend if local else backend.client
        if ttl is not None:
            created = store.add(key, 1, timeout=ttl)
            if created is True:
                return True
            if created is not False:
                raise ValueError
            # Another writer recorded this solve. Charge the same counter
            # without extending its original expiry.

        if local:
            return _consume_local(store, key)
        uses = store.get_client(write=True).eval(
            _CONSUME_GRANT, 1, store.make_key(key),
            CAPTCHA_TOKEN_LIFETIME_SECONDS * 1000, CAPTCHA_GRANT_MAX_USES,
        )
        if type(uses) is int and uses == 0:
            return False  # missing, expired or exhausted
        if type(uses) is not int or not 2 <= uses <= CAPTCHA_GRANT_MAX_USES:
            raise ValueError
        return True
    except Exception:
        raise _unavailable("captcha_grant_unavailable", operation) from None


def siteverify(token):
    """Ask the provider about ``token``; ``None`` for one it cannot have issued.

    Raises :class:`CaptchaUnavailable` only when the provider could not be
    reached, gave no readable answer, or did not accept this deployment's key.
    """
    if not _well_formed(token):
        return None
    try:
        response = requests.post(
            settings.RECAPTCHA_SITEVERIFY_URL,
            data={
                'secret': settings.RECAPTCHA_SECRET_KEY,
                'response': token,
            },
            timeout=settings.RECAPTCHA_SITEVERIFY_TIMEOUT,
        )
        if getattr(response, "status_code", None) != 200:
            raise requests.HTTPError
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError
        errors = payload.get("error-codes")
        if isinstance(errors, list) and any(
            code in errors for code in PROVIDER_KEY_ERROR_CODES
        ):
            raise ValueError
        return payload
    except (requests.RequestException, ValueError):
        raise _unavailable("captcha_siteverify_unavailable", "verify") from None


def verify_captcha_response(payload, token, *, username, password, allow_replay):
    """Return a verification decision or raise CaptchaUnavailable."""
    if not isinstance(payload, dict) or not _well_formed(token) or not all(
        isinstance(value, str) and value.strip() for value in (username, password)
    ):
        return _rejected("malformed")

    success = payload.get("success")
    errors = payload.get("error-codes", [])
    if success is True and errors == []:
        ttl = _grant_ttl(payload)
        if ttl > 0:
            return _charge_grant(
                _grant_key(token, username, password), ttl=ttl,
            ) or _rejected("used")
        return _rejected("expired")
    if allow_replay and success is False and errors == [DUPLICATE_ERROR_CODE]:
        return _charge_grant(_grant_key(token, username, password)) or _rejected("used")
    return _rejected("provider", errors if isinstance(errors, list) else ())
