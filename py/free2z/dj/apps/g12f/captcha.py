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
from django.core.cache import cache
from django.utils import timezone
from django.utils.crypto import salted_hmac

logger = logging.getLogger(__name__)

CAPTCHA_TOKEN_LIFETIME_SECONDS = 120
# Registration, login and up to eight second-factor attempts.
CAPTCHA_GRANT_MAX_USES = 10
DUPLICATE_ERROR_CODE = "timeout-or-duplicate"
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


def _charge_grant(key, *, ttl=None):
    """Create on verified success only, or spend one existing use.

    django-redis's client preserves the default cache's key transformation
    and serialization while surfacing failures hidden by IGNORE_EXCEPTIONS.
    The local Django cache provides the same add/get/incr contract directly.
    """
    operation = "open" if ttl is not None else "consume"
    try:
        store = getattr(cache, "client", cache)
        if ttl is not None:
            created = store.add(key, 1, timeout=ttl)
            if created is True:
                return True
            if created is not False:
                raise ValueError
            # Another writer already recorded this solve. Preserve its
            # original expiry and charge the same counter.

        missing = object()
        current = store.get(key, missing)
        if current is missing:
            return False
        if type(current) is not int or current < 1:
            raise ValueError
        if current >= CAPTCHA_GRANT_MAX_USES:
            return False
        if hasattr(store, "pttl"):
            remaining_ms = store.pttl(key)
            if type(remaining_ms) is not int or not (
                0 <= remaining_ms <= CAPTCHA_TOKEN_LIFETIME_SECONDS * 1000
            ):
                raise ValueError
            if remaining_ms == 0:
                return False

        # Both django-redis and LocMemCache atomically increment only an
        # existing key. Concurrent continuations can advance it between the
        # read above and this call, so the returned count decides admission.
        try:
            uses = store.incr(key)
        except ValueError:
            return False  # expired before the increment
        if type(uses) is not int or uses <= current:
            raise ValueError
        return uses <= CAPTCHA_GRANT_MAX_USES
    except Exception:
        raise _unavailable("captcha_grant_unavailable", operation) from None


def siteverify(token):
    """Request a bounded verification and surface interruptions as 503s."""
    if not isinstance(token, str) or not token.strip():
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
        return response.json()
    except (requests.RequestException, ValueError):
        raise _unavailable("captcha_siteverify_unavailable", "verify") from None


def verify_captcha_response(payload, token, *, username, password, allow_replay):
    """Return a verification decision or raise CaptchaUnavailable."""
    if not isinstance(payload, dict) or not all(
        isinstance(value, str) and value.strip() for value in (token, username, password)
    ):
        return False

    success = payload.get("success")
    errors = payload.get("error-codes", [])
    if success is True and errors == []:
        ttl = _grant_ttl(payload)
        if ttl > 0:
            return _charge_grant(_grant_key(token, username, password), ttl=ttl)
    elif allow_replay and success is False and errors == [DUPLICATE_ERROR_CODE]:
        return _charge_grant(_grant_key(token, username, password))
    return False
