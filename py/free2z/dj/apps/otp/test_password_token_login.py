"""``POST /api/token/password/`` -- the bearer-client password login (#369).

The contract under test: a Knox token for a TOTP-enrolled account exists only
after ONE request has proved both the password and the current, unspent
code. Every refusal leaves no token, no session and no exchange authority,
and carries a machine-readable ``code``. Accounts without TOTP keep a plain
password-to-token login.

Real PostgreSQL. Each request comes from its own client address unless a
test is about the per-address throttle, because the endpoint carries the
one-per-second ``brute`` brake.
"""
import base64
import itertools
from datetime import timedelta
from types import SimpleNamespace

import pyotp
import pytest
from django.core.cache import cache
from django.utils import timezone
from knox.models import AuthToken
from rest_framework.test import APIClient

from dj.apps.g12f.models import Creator
from dj.apps.identity.models import AuthContext
from dj.apps.otp import views as otp_views
from dj.apps.otp.models import OTPSecret
from dj.apps.otp.utils import factor_binding

URL = "/api/token/password/"
PASSWORD = "correct-password"
SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"

_addresses = (f"198.51.100.{i % 250 + 1}" for i in itertools.count())


@pytest.fixture(autouse=True)
def frozen_now(mocker):
    cache.clear()
    now = timezone.now().replace(microsecond=0)
    mocker.patch("dj.apps.otp.utils.timezone", SimpleNamespace(now=lambda: now))
    yield now
    cache.clear()


def fresh_client():
    return APIClient(REMOTE_ADDR=next(_addresses))


def login(user_or_name, password=PASSWORD, code=None, client=None):
    username = getattr(user_or_name, "username", user_or_name)
    data = {"username": username, "password": password}
    if code is not None:
        data["otp_token"] = code
    return (client or fresh_client()).post(URL, data, format="json")


def enroll(creator_factory, secret=SECRET):
    user = creator_factory(password=PASSWORD)
    OTPSecret.objects.create(user=user, secret=secret, is_active=True)
    return user


def bearer(token):
    client = fresh_client()
    client.credentials(HTTP_AUTHORIZATION=f"Token {token}")
    return client


def assert_refused(response, status, code, user):
    assert response.status_code == status, response.content
    assert response.json()["code"] == code, response.content
    assert "token" not in response.json()
    assert response["Cache-Control"] == "no-store"
    assert not AuthToken.objects.filter(user=user).exists()


# --------------------------------------------------------------------------- #
# Accounts without TOTP: unchanged password login
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
def test_password_only_account_gets_a_working_token(creator_factory):
    user = creator_factory(password=PASSWORD)

    response = login(user)

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["username"] == user.username and body["expiry"]
    assert response["Cache-Control"] == "no-store"
    assert bearer(body["token"]).get("/api/auth/user/").status_code == 200
    context = AuthContext.objects.get(creator=user, credential_kind=AuthContext.Kind.KNOX)
    assert "pwd" in context.amr and "otp" not in context.amr


@pytest.mark.django_db
def test_username_lookup_is_case_insensitive(creator_factory):
    user = creator_factory(password=PASSWORD)
    assert login(user.username.upper()).status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["wrong-password", "unknown-user"])
def test_bad_credentials_are_refused(creator_factory, who):
    user = creator_factory(password=PASSWORD)
    if who == "wrong-password":
        response = login(user, password="nope")
    else:
        response = login("no-such-user-369")
    assert_refused(response, 401, "invalid_credentials", user)


@pytest.mark.django_db
@pytest.mark.parametrize("data", [{}, {"username": "x"}, {"password": "x"},
                                  {"username": "", "password": ""}])
def test_incomplete_request_is_refused(data):
    response = fresh_client().post(URL, data, format="json")
    assert response.status_code == 400, response.content
    assert response.json()["code"] == "invalid_request"


@pytest.mark.django_db
def test_basic_auth_header_is_not_a_login(creator_factory):
    user = enroll(creator_factory)
    client = fresh_client()
    header = base64.b64encode(f"{user.username}:{PASSWORD}".encode()).decode()
    client.credentials(HTTP_AUTHORIZATION=f"Basic {header}")
    response = client.post(URL, {}, format="json")
    assert response.status_code == 400, response.content
    assert not AuthToken.objects.filter(user=user).exists()


# --------------------------------------------------------------------------- #
# TOTP-enrolled accounts
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
def test_password_alone_never_issues_a_token_for_an_enrolled_account(creator_factory):
    user = enroll(creator_factory)
    response = login(user)
    assert_refused(response, 401, "otp_required", user)
    assert response.json()["detail"]


@pytest.mark.django_db
def test_wrong_password_on_enrolled_account_does_not_reveal_mfa(creator_factory):
    user = enroll(creator_factory)
    assert_refused(login(user, password="nope"), 401, "invalid_credentials", user)
    assert_refused(login(user, password="nope", code="123456"), 401,
                   "invalid_credentials", user)


@pytest.mark.django_db
def test_password_and_current_code_issue_an_mfa_bound_token(creator_factory, frozen_now):
    user = enroll(creator_factory)

    response = login(user, code=pyotp.TOTP(SECRET).at(frozen_now))

    assert response.status_code == 200, response.content
    token = response.json()["token"]
    assert AuthToken.objects.filter(user=user).count() == 1
    context = AuthContext.objects.get(creator=user, credential_kind=AuthContext.Kind.KNOX)
    assert {"pwd", "otp", "mfa"} <= set(context.amr)
    factor = OTPSecret.objects.get(user=user)
    assert context.otp_binding == factor_binding(factor)
    client = bearer(token)
    assert client.get("/api/auth/user/").status_code == 200
    # The token proved the CURRENT factor, so the Knox exchange accepts it.
    assert client.post("/api/token/login/").status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize("bad", ["wrong", "expired", "cross-user", "malformed"])
def test_invalid_codes_fail_closed(creator_factory, frozen_now, bad):
    user = enroll(creator_factory)
    if bad == "wrong":
        code = "000000"
    elif bad == "expired":
        code = pyotp.TOTP(SECRET).at(frozen_now - timedelta(seconds=60))
    elif bad == "cross-user":
        seed = pyotp.random_base32()
        enroll(creator_factory, secret=seed)
        code = pyotp.TOTP(seed).at(frozen_now)
    else:
        code = "abc"
    if code == pyotp.TOTP(SECRET).at(frozen_now):
        pytest.skip("generated code collided with the current one")
    response = login(user, code=code)
    assert_refused(response, 400, "invalid_otp", user)
    # Wording kept: the web clients classify OTP failures by this message.
    assert response.json()["detail"] == "Invalid OTP token."


@pytest.mark.django_db
def test_replayed_code_issues_exactly_one_token(creator_factory, frozen_now):
    user = enroll(creator_factory)
    code = pyotp.TOTP(SECRET).at(frozen_now)
    assert login(user, code=code).status_code == 200
    replay = login(user, code=code)
    assert replay.status_code == 400, replay.content
    assert replay.json()["code"] == "invalid_otp"
    assert AuthToken.objects.filter(user=user).count() == 1


@pytest.mark.django_db
def test_code_spent_on_another_route_cannot_be_reused_here(
    creator_factory, frozen_now, mocker,
):
    mocker.patch("dj.apps.g12f.serializers.creator.siteverify",
                 return_value={"success": True})
    user = enroll(creator_factory)
    code = pyotp.TOTP(SECRET).at(frozen_now)
    web = fresh_client().post("/api/auth/login/", {
        "username": user.username, "password": PASSWORD,
        "captcha_result": "fixture", "otp_token": code,
    }, format="json")
    assert web.status_code == 204, web.content
    assert_refused(login(user, code=code), 400, "invalid_otp", user)


@pytest.mark.django_db
def test_pending_enrolment_does_not_require_a_code(creator_factory):
    user = creator_factory(password=PASSWORD)
    OTPSecret.objects.create(user=user, secret=SECRET, is_active=False)
    assert login(user).status_code == 200


# --------------------------------------------------------------------------- #
# Rate limiting
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
def test_missing_code_spends_no_attempt(creator_factory, frozen_now):
    user = enroll(creator_factory)
    for _ in range(otp_views.PASSWORD_TOKEN_MFA_ATTEMPT_LIMIT + 3):
        assert login(user).json()["code"] == "otp_required"
    assert login(user, code=pyotp.TOTP(SECRET).at(frozen_now)).status_code == 200


@pytest.mark.django_db
def test_attempt_budget_is_per_account_across_client_addresses(creator_factory, frozen_now):
    user = enroll(creator_factory)
    limit = otp_views.PASSWORD_TOKEN_MFA_ATTEMPT_LIMIT
    statuses = [login(user, code="000000").status_code for _ in range(limit)]
    assert statuses == [400] * (limit - 1) + [429]

    # Even the right code from a brand-new address is refused now.
    response = login(user, code=pyotp.TOTP(SECRET).at(frozen_now))
    assert_refused(response, 429, "otp_attempts_exhausted", user)


@pytest.mark.django_db
def test_success_resets_the_route_budget(creator_factory, frozen_now, mocker):
    user = enroll(creator_factory)
    for _ in range(3):
        login(user, code="000000")
    assert login(user, code=pyotp.TOTP(SECRET).at(frozen_now)).status_code == 200
    clear = mocker.spy(otp_views, "clear_totp_attempt")
    later = frozen_now + timedelta(seconds=30)
    mocker.patch("dj.apps.otp.utils.timezone", SimpleNamespace(now=lambda: later))
    assert login(user, code=pyotp.TOTP(SECRET).at(later)).status_code == 200
    clear.assert_called_with("password-token", user.pk)


@pytest.mark.django_db
def test_counter_outage_fails_closed(creator_factory, frozen_now, mocker):
    user = enroll(creator_factory)
    mocker.patch.object(otp_views, "claim_totp_attempt", return_value=None)
    response = login(user, code=pyotp.TOTP(SECRET).at(frozen_now))
    assert_refused(response, 503, "temporarily_unavailable", user)


@pytest.mark.django_db
def test_per_address_brute_throttle(creator_factory):
    user = creator_factory(password=PASSWORD)
    client = fresh_client()
    assert login(user, password="nope", client=client).status_code == 401
    throttled = login(user, client=client)
    assert throttled.status_code == 429, throttled.content
    assert not AuthToken.objects.filter(user=user).exists()


# --------------------------------------------------------------------------- #
# Account states
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
def test_inactive_account_is_refused_only_after_the_password(creator_factory):
    user = creator_factory(password=PASSWORD)
    Creator.objects.filter(pk=user.pk).update(is_active=False)
    assert_refused(login(user, password="nope"), 401, "invalid_credentials", user)
    assert_refused(login(user), 403, "account_inactive", user)


@pytest.mark.django_db
def test_pending_deletion_answers_keep_token_only_after_totp(creator_factory, frozen_now):
    user = enroll(creator_factory)
    Creator.objects.filter(pk=user.pk).update(
        is_active=False, deletion_requested_at=timezone.now(),
        purge_after=timezone.now() + timedelta(days=30),
    )
    assert_refused(login(user), 401, "otp_required", user)

    response = login(user, code=pyotp.TOTP(SECRET).at(frozen_now))

    assert response.status_code == 409, response.content
    assert response.json()["code"] == "deletion_pending"
    assert response.json()["keep_token"]
    assert not AuthToken.objects.filter(user=user).exists()


# --------------------------------------------------------------------------- #
# Enrolment after a password-only token
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
def test_pre_enrolment_token_cannot_be_exchanged_after_enrolment(creator_factory):
    user = creator_factory(password=PASSWORD)
    token = login(user).json()["token"]
    OTPSecret.objects.create(user=user, secret=SECRET, is_active=True)
    exchange = bearer(token).post("/api/token/login/")
    assert exchange.status_code == 403, exchange.content
    assert AuthToken.objects.filter(user=user).count() == 1
    assert_refused_login = login(user)
    assert assert_refused_login.json()["code"] == "otp_required"


# --------------------------------------------------------------------------- #
# Codex review of #1760
# --------------------------------------------------------------------------- #
NEW_PASSWORD = "brand-new-password"


def _outdated_hashers(settings):
    settings.PASSWORD_HASHERS = [
        "pytest_settings.FastPBKDF2Hasher",
        "django.contrib.auth.hashers.MD5PasswordHasher",
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("enrolled", [False, True])
def test_password_check_never_rewrites_the_stored_hash(
    creator_factory, settings, enrolled,
):
    """``user.check_password()`` upgrades and SAVES an outdated encoding."""
    from django.contrib.auth.hashers import make_password

    _outdated_hashers(settings)
    user = enroll(creator_factory) if enrolled else creator_factory(password=PASSWORD)
    outdated = make_password(PASSWORD, hasher="md5")
    Creator.objects.filter(pk=user.pk).update(password=outdated)

    response = login(user, code="000000" if enrolled else None)

    assert response.status_code == (400 if enrolled else 200), response.content
    assert Creator.objects.get(pk=user.pk).password == outdated


@pytest.mark.django_db
def test_password_reset_between_check_and_lock_wins(creator_factory, settings, mocker):
    """A login that verified the OLD password must not undo a reset.

    Concurrency-shaped: the reset commits after this request has verified
    the old hash and before it takes the account lock. The request is
    refused, and the account keeps the new password (the old code path
    could write an upgraded hash of the old password back over it).
    """
    from django.contrib.auth.hashers import make_password

    _outdated_hashers(settings)
    user = creator_factory(password=PASSWORD)
    Creator.objects.filter(pk=user.pk).update(
        password=make_password(PASSWORD, hasher="md5"))
    real_lock = otp_views.lock_factor

    def reset_then_lock(locked_user):
        account = Creator.objects.get(pk=locked_user.pk)
        account.set_password(NEW_PASSWORD)
        account.save(update_fields=["password"])
        return real_lock(locked_user)

    mocker.patch.object(otp_views, "lock_factor", side_effect=reset_then_lock)

    response = login(user)

    assert_refused(response, 401, "invalid_credentials", user)
    account = Creator.objects.get(pk=user.pk)
    assert account.check_password(NEW_PASSWORD)
    assert not account.check_password(PASSWORD)


@pytest.mark.django_db
def test_username_failures_lock_the_name_across_addresses(creator_factory):
    from dj.apps.otp import password_admission

    user = creator_factory(password=PASSWORD)
    for _ in range(password_admission.USERNAME_FAILURE_LIMIT):
        assert login(user, password="nope").json()["code"] == "invalid_credentials"

    # Even the right password, from a new address, is refused unchecked.
    response = login(user.username.upper())
    assert_refused(response, 429, "password_attempts_exhausted", user)
    assert int(response["Retry-After"]) == password_admission.USERNAME_WINDOW_SECONDS
    # Other accounts are unaffected.
    assert login(creator_factory(password=PASSWORD)).status_code == 200


@pytest.mark.django_db
def test_unknown_username_is_locked_exactly_like_a_real_one(creator_factory):
    from dj.apps.otp import password_admission

    for _ in range(password_admission.USERNAME_FAILURE_LIMIT):
        assert login("nobody-369").json()["code"] == "invalid_credentials"
    assert login("nobody-369").json()["code"] == "password_attempts_exhausted"


@pytest.mark.django_db
def test_a_verified_password_clears_the_username_budget(creator_factory):
    from dj.apps.otp import password_admission

    user = creator_factory(password=PASSWORD)
    for _ in range(password_admission.USERNAME_FAILURE_LIMIT - 1):
        login(user, password="nope")
    assert login(user).status_code == 200
    for _ in range(password_admission.USERNAME_FAILURE_LIMIT - 1):
        login(user, password="nope")
    assert login(user).status_code == 200


@pytest.mark.django_db
def test_global_failure_brake_pauses_every_password_attempt(creator_factory, settings):
    settings.PASSWORD_TOKEN_GLOBAL_FAILURE_LIMIT = 3
    victim = creator_factory(password=PASSWORD)
    # Successes hand their slot back: they never trip the brake.
    for _ in range(5):
        assert login(creator_factory(password=PASSWORD)).status_code == 200
    # Stuffing: one try per name, each name different.
    for i in range(3):
        assert login(f"stuffed-{i}", password="leaked").status_code == 401

    response = login(victim)

    assert_refused(response, 503, "temporarily_unavailable", victim)
    assert response["Retry-After"]


@pytest.mark.django_db
def test_brake_refusal_does_not_spend_the_accounts_own_budget(creator_factory, settings):
    from dj.apps.otp import password_admission

    settings.PASSWORD_TOKEN_GLOBAL_FAILURE_LIMIT = 1
    user = creator_factory(password=PASSWORD)
    login("someone-else", password="nope")
    for _ in range(password_admission.USERNAME_FAILURE_LIMIT + 2):
        assert login(user).status_code == 503
    settings.PASSWORD_TOKEN_GLOBAL_FAILURE_LIMIT = 10_000
    assert login(user).status_code == 200


@pytest.mark.parametrize("limit,window,expected", [
    (None, None, (100, 600)),
    ("250", "120", (250, 120)),
    # Unusable values keep the defaults rather than disabling the control.
    ("0", "0", (100, 600)),
    ("lots", "-1", (100, 600)),
])
def test_the_brake_reads_its_limits_from_the_environment(limit, window, expected):
    import os
    import subprocess
    import sys

    names = ("PASSWORD_TOKEN_GLOBAL_FAILURE_LIMIT", "PASSWORD_TOKEN_GLOBAL_WINDOW_SECONDS")
    env = {k: v for k, v in os.environ.items() if k not in names}
    env.update({k: v for k, v in zip(names, (limit, window)) if v is not None})
    env["DJANGO_SETTINGS_MODULE"] = "pytest_settings"
    result = subprocess.run(
        [sys.executable, "-c", (
            "from django.conf import settings as s;"
            f"print(s.{names[0]}, s.{names[1]})"
        )],
        env=env, capture_output=True, text=True, timeout=120, check=True,
    )
    assert tuple(map(int, result.stdout.split()[-2:])) == expected


@pytest.mark.django_db
def test_the_brake_uses_the_configured_window(creator_factory, settings, mocker):
    from dj.apps.otp import password_admission

    settings.PASSWORD_TOKEN_GLOBAL_WINDOW_SECONDS = 42
    claim = mocker.spy(password_admission, "_claim")
    login(creator_factory(password=PASSWORD))
    assert [call.args[1] for call in claim.call_args_list] == [
        password_admission.USERNAME_WINDOW_SECONDS, 42,
    ]


@pytest.mark.django_db
def test_admission_counter_outage_fails_closed(creator_factory, mocker):
    from dj.apps.otp import password_admission

    user = creator_factory(password=PASSWORD)
    mocker.patch.object(password_admission._cache, "add", side_effect=RuntimeError("down"))
    assert_refused(login(user), 503, "temporarily_unavailable", user)


@pytest.mark.django_db
def test_the_knox_token_limit_is_enforced_before_a_code_is_spent(
    creator_factory, frozen_now,
):
    from knox.settings import knox_settings

    user = enroll(creator_factory)
    limit = knox_settings.TOKEN_LIMIT_PER_USER
    for _ in range(limit):
        AuthToken.objects.create(user)
    code = pyotp.TOTP(SECRET).at(frozen_now)

    response = login(user, code=code)

    assert response.status_code == 403, response.content
    assert response.json()["code"] == "token_limit_reached"
    assert AuthToken.objects.filter(user=user).count() == limit
    # The code was not burned: once a slot frees up, it still signs in.
    AuthToken.objects.filter(user=user).first().delete()
    assert login(user, code=code).status_code == 200


@pytest.mark.django_db
def test_expired_tokens_do_not_count_toward_the_limit(creator_factory):
    from knox.settings import knox_settings

    user = creator_factory(password=PASSWORD)
    for _ in range(knox_settings.TOKEN_LIMIT_PER_USER):
        AuthToken.objects.create(user, expiry=timedelta(seconds=-1))
    assert login(user).status_code == 200


def _case_colliding_pair(creator_factory):
    """Two legacy accounts equal under LOWER(), as migration 0110 keeps them."""
    richer = creator_factory(username="CaseTwin", password="richer-password")
    other = creator_factory(username="casetwin-tmp", password=PASSWORD)
    # The exemption the migration records for the non-earliest account.
    Creator.objects.filter(pk=other.pk).update(
        username="casetwin", username_ci_legacy="casetwin", total=0)
    Creator.objects.filter(pk=richer.pk).update(total=10**6)
    return richer, Creator.objects.get(pk=other.pk)


@pytest.mark.django_db
def test_exact_username_selects_its_own_account_among_case_twins(creator_factory):
    richer, other = _case_colliding_pair(creator_factory)

    response = login("casetwin")

    assert response.status_code == 200, response.content
    assert response.json()["username"] == "casetwin"
    assert AuthToken.objects.filter(user=other).count() == 1
    assert not AuthToken.objects.filter(user=richer).exists()


@pytest.mark.django_db
def test_ambiguous_case_insensitive_username_fails_closed(creator_factory):
    richer, other = _case_colliding_pair(creator_factory)
    for password in (PASSWORD, "richer-password"):
        response = login("CASETWIN", password=password)
        assert response.status_code == 401, response.content
        assert response.json()["code"] == "invalid_credentials"
    assert not AuthToken.objects.exists()


@pytest.mark.django_db
def test_final_wrong_code_reports_the_lockout_not_a_retry(creator_factory, frozen_now):
    user = enroll(creator_factory)
    limit = otp_views.PASSWORD_TOKEN_MFA_ATTEMPT_LIMIT
    codes = [login(user, code="000000").json()["code"] for _ in range(limit)]
    assert codes == ["invalid_otp"] * (limit - 1) + ["otp_attempts_exhausted"]


@pytest.mark.django_db
def test_shared_budget_spent_elsewhere_reports_the_lockout(creator_factory, frozen_now):
    from dj.apps.otp.utils import TOTP_ATTEMPT_LIMIT, check_user_totp

    user = enroll(creator_factory)
    for _ in range(TOTP_ATTEMPT_LIMIT):
        check_user_totp(user, "000000")

    response = login(user, code=pyotp.TOTP(SECRET).at(frozen_now))

    assert_refused(response, 429, "otp_attempts_exhausted", user)


@pytest.mark.django_db
def test_throttle_refusals_carry_the_published_error_code(creator_factory, mocker):
    from dj.free2z.throttling import AuthThrottleUnavailable

    user = creator_factory(password=PASSWORD)
    client = fresh_client()
    login(user, password="nope", client=client)
    throttled = login(user, client=client)
    assert throttled.status_code == 429
    assert throttled.json()["code"] == "rate_limited"
    assert throttled["Retry-After"]
    assert throttled["Cache-Control"] == "no-store"

    mocker.patch.object(
        otp_views.BruteRateThrottle, "allow_request",
        side_effect=AuthThrottleUnavailable(),
    )
    unavailable = login(user)
    assert unavailable.status_code == 503
    assert unavailable.json()["code"] == "temporarily_unavailable"
