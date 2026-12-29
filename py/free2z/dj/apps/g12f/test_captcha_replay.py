"""Registration, sign-in and second-factor flows sharing one verification."""

from datetime import datetime, timezone as dt_timezone
from types import SimpleNamespace
from unittest import mock

import pyotp
import pyotp.totp
import pytest
from django.core.cache import cache
from django.utils import timezone

from dj.apps.otp.models import OTPSecret
from dj.apps.otp.test_clock import pin_pyotp_212_clock

SITEVERIFY = "https://www.google.com/recaptcha/api/siteverify"


@pytest.fixture(autouse=True)
def _clear_grant_store():
    """Grants live in the process-local cache and leak between tests."""
    cache.clear()
    yield
    cache.clear()


class _google:
    """Return success once per token and the duplicate response on later calls."""

    def __init__(self, *, already_redeemed=(), challenge_ts=None):
        self.redeemed = list(already_redeemed)
        self.challenge_ts = challenge_ts

    def __call__(self, url, **kwargs):
        assert url == SITEVERIFY, url
        token = kwargs.get("data", {}).get("response", "")
        if token in self.redeemed:
            payload = {
                "success": False,
                "error-codes": ["timeout-or-duplicate"],
            }
        else:
            self.redeemed.append(token)
            payload = {
                "success": True,
                "challenge_ts": self.challenge_ts or (
                    timezone.now().isoformat().replace("+00:00", "Z")
                ),
                "hostname": "free2z.cash",
            }
        return SimpleNamespace(status_code=200, json=lambda: payload)


class _MultiPatch:
    """Share a stateful provider across registration and login."""

    def __init__(self, google):
        self._patches = [
            mock.patch("dj.apps.g12f.captcha.requests.post", google),
        ]

    def __enter__(self):
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self._patches:
            p.stop()
        return False


def _login(api_client, username, password, token, otp=None):
    body = {
        "username": username,
        "password": password,
        "captcha_result": token,
    }
    if otp is not None:
        body["otp_token"] = otp
    return api_client.post("/api/auth/login/", body, format="json")


def _freeze_totp_clock(monkeypatch):
    """Pin PyOTP's clock and the OTP verifier to one stable TOTP step."""
    frozen_now = datetime(2030, 1, 1, 12, 34, 15, tzinfo=dt_timezone.utc)
    frozen_timestamp = int(frozen_now.timestamp())

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return cls.fromtimestamp(frozen_timestamp)
            return cls.fromtimestamp(frozen_timestamp, tz)

    # PyOTP's at()/verify() isinstance-checks for_time against the class it
    # imports as pyotp.totp.datetime.datetime.
    monkeypatch.setattr(
        pyotp.totp, "datetime", SimpleNamespace(datetime=FrozenDateTime)
    )
    pin_pyotp_212_clock(monkeypatch, FrozenDateTime, frozen_timestamp)

    import dj.apps.otp.utils as otp_utils

    class FrozenTimezone:
        @staticmethod
        def now():
            return FrozenDateTime.fromtimestamp(
                frozen_timestamp, tz=dt_timezone.utc
            )

    # the verifier captures this instant and passes it to PyOTP;
    # keep generation and verification on the same instant for this test.
    monkeypatch.setattr(otp_utils, "timezone", FrozenTimezone)
    return pyotp.TOTP("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ")


@pytest.mark.django_db
def test_a_captcha_token_this_server_never_granted_is_refused(
    api_client, creator_factory
):
    """A duplicate response without a grant cannot continue a sign-in."""
    user = creator_factory(password="correct-password")
    google = _google(already_redeemed=["stolen-token"])

    with _MultiPatch(google):
        response = _login(
            api_client, user.username, "correct-password", "stolen-token"
        )

    assert response.status_code == 400, response.content
    assert "Invalid captcha" in response.content.decode(), response.content
    assert google.redeemed == ["stolen-token"], (
        "siteverify should still have been consulted exactly once"
    )


@pytest.mark.django_db
def test_an_expired_grant_ends_the_replay(api_client, creator_factory):
    """Clearing the grant simulates expiry between requests."""
    user = creator_factory(password="correct-password")
    google = _google()
    token = "aging-token"

    with _MultiPatch(google):
        first = _login(api_client, user.username, "correct-password", token)
        assert first.status_code == 204, first.content

        cache.clear()

        second = _login(api_client, user.username, "correct-password", token)

    assert second.status_code == 400, second.content
    assert "Invalid captcha" in second.content.decode(), second.content


@pytest.mark.django_db
def test_the_two_request_sign_in_dance_still_works(
    api_client, creator_factory
):
    """An existing username at registration leads to login with the same token."""
    user = creator_factory(password="correct-password")
    google = _google()
    token = "one-token-two-legs"

    with _MultiPatch(google):
        signup = api_client.post(
            "/api/start/",
            {
                "username": user.username,
                "password": "correct-password",
                "captcha_result": token,
            },
            format="json",
        )
        # The exact refusal the two-request dance depends on: the
        # captcha PASSED (not 406) and signup then refused only because the
        # username is taken -- which is what makes both UIs fall through to
        # /api/auth/login/. "not 200/201 and not 406" also passed on a 404
        # (route moved), a 405 or a 500, none of which the UIs fall through on.
        # The body is what the UIs actually match on to fall through
        # (`isAccountExistsError` in ts/svelte/free2z/src/lib/stores/auth.ts).
        assert signup.status_code == 400 and (
            b"A user with that username already exists." in signup.content
        ), (
            "fixture user should already exist, so /api/start/ must refuse "
            "with the username-taken 400 after the captcha passed: "
            f"{signup.status_code} {signup.content!r}"
        )

        login = _login(api_client, user.username, "correct-password", token)

    assert login.status_code == 204, (
        "the second leg of the sign-in dance was refused. In production this "
        "is every existing account unable to log in at all: "
        f"{login.status_code} {login.content!r}"
    )
    assert google.redeemed == [token]


@pytest.mark.django_db
def test_mfa_can_retry_the_otp_code_on_one_captcha(
    api_client, creator_factory, monkeypatch
):
    """The OTP dialog reuses the same CAPTCHA token on each retry."""
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    totp = _freeze_totp_clock(monkeypatch)
    user = creator_factory(password="correct-password")
    OTPSecret.objects.create(user=user, secret=secret, is_active=True)

    google = _google()
    token = "mfa-token"

    with _MultiPatch(google):
        # Leg 1 + leg 2 of the dance, then two fumbled codes, then the code.
        api_client.post(
            "/api/start/",
            {
                "username": user.username,
                "password": "correct-password",
                "captcha_result": token,
            },
            format="json",
        )
        no_code = _login(
            api_client, user.username, "correct-password", token
        )
        assert no_code.status_code == 400, no_code.content
        assert "OTP" in no_code.content.decode(), no_code.content

        for wrong in ("000000", "111111"):
            bad = _login(
                api_client, user.username, "correct-password", token, otp=wrong
            )
            assert bad.status_code == 400, bad.content
            assert "Invalid captcha" not in bad.content.decode(), (
                "an OTP retry was refused for the CAPTCHA. The user has no "
                f"way out of that loop: {bad.content!r}"
            )

        good = _login(
            api_client,
            user.username,
            "correct-password",
            token,
            otp=totp.now(),
        )

    assert good.status_code == 204, good.content


@pytest.mark.django_db
def test_signup_still_refuses_a_duplicate_token(api_client):
    """Registration requires a fresh verification even when a grant exists."""
    google = _google()
    token = "signup-token"
    body = {
        "username": "brand-new-816",
        "password": "a-perfectly-fine-password",
        "captcha_result": token,
    }

    with _MultiPatch(google):
        first = api_client.post("/api/start/", body, format="json")
        assert first.status_code == 201, first.content

        second = api_client.post(
            "/api/start/", {**body, "username": "another-new-816"},
            format="json",
        )

    assert second.status_code == 406, second.content
    assert b"ReCAPTCHA not verified" in second.content
