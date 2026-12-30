"""Per-account budgets on the signed-in routes that check a code or password.

Turning two-factor on, turning it off, and changing a password each compare
something the caller typed with something the account holds. Every comparison
spends a budget that belongs to the account, before it is made:

* codes: turning two-factor on and off share one, separate from the one
  sign-in and credential routes share
  (``dj.apps.otp.utils.check_locked_factor``);
* current passwords: one budget shared by the three routes that ask for it
  (``dj.apps.otp.password_admission.check_current_password``).

Real PostgreSQL. Each request comes from its own client address, so nothing
here passes because of an address, and the per-request pacers are switched off
except where a test is about one.
"""
import itertools
from types import SimpleNamespace

import pyotp
import pytest
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from dj.apps.g12f.models import Creator
from dj.apps.otp import password_admission, utils, views
from dj.apps.otp.models import OTPSecret
from dj.free2z import throttling

pytestmark = pytest.mark.django_db

PASSWORD = "correct-password"
NEW_PASSWORD = "an-entirely-new-passphrase-9271"
SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"

DISABLE = "/api/otp/disable/"
ENABLE = "/api/otp/enable/"
EMAILS_CHANGE = "/api/emails/change-password"
AUTH_CHANGE = "/api/auth/password/change/"

CODE_LIMIT = utils.TOTP_ATTEMPT_LIMIT
PASSWORD_LIMIT = password_admission.CURRENT_PASSWORD_FAILURE_LIMIT

_addresses = (f"198.51.100.{i % 250 + 1}" for i in itertools.count())


@pytest.fixture(autouse=True)
def frozen_now(mocker):
    cache.clear()
    now = timezone.now().replace(microsecond=0)
    mocker.patch("dj.apps.otp.utils.timezone", SimpleNamespace(now=lambda: now))
    yield now
    cache.clear()


@pytest.fixture(autouse=True)
def pacers(mocker):
    """The per-second and per-minute pacers, off unless a test stops them."""
    patches = [
        mocker.patch.object(cls, "allow_request", return_value=True)
        for cls in (views.BruteRateThrottle, throttling.PasswordChangeRateThrottle)
    ]
    return SimpleNamespace(restore=lambda: [mocker.stop(p) for p in patches])


def client_for(user):
    client = APIClient(REMOTE_ADDR=next(_addresses))
    client.force_authenticate(user=Creator.objects.get(pk=user.pk))
    return client


def disable(user, **proof):
    return client_for(user).delete(DISABLE, proof, format="json")


def enable(user, code):
    return client_for(user).post(ENABLE, {"token": code}, format="json")


def change(user, route, old=PASSWORD, new=NEW_PASSWORD):
    body = {"old_password": old}
    if route == EMAILS_CHANGE:
        body["new_password"] = new
    else:
        body.update(new_password1=new, new_password2=new)
    return client_for(user).post(route, body, format="json")


def enrolled(creator_factory, is_active=True, **kwargs):
    user = creator_factory(password=PASSWORD, **kwargs)
    OTPSecret.objects.create(user=user, secret=SECRET, is_active=is_active)
    return user


def right_code(now):
    return pyotp.TOTP(SECRET).at(now)


def wrong_code(now):
    return str((int(right_code(now)) + 1) % 1_000_000).zfill(6)


def is_enrolled(user):
    return OTPSecret.objects.filter(user=user, is_active=True).exists()


# --------------------------------------------------------------------------- #
# Codes: turning two-factor off and on
# --------------------------------------------------------------------------- #
def test_disable_refuses_every_code_once_the_budget_is_spent(
    creator_factory, frozen_now, mocker,
):
    user = enrolled(creator_factory)
    statuses = [
        disable(user, token=wrong_code(frozen_now)).status_code
        for _ in range(CODE_LIMIT)
    ]
    assert statuses == [403] * CODE_LIMIT

    compare = mocker.spy(utils, "consume_token")
    refused = disable(user, token=right_code(frozen_now))

    assert refused.status_code == 429, refused.content
    assert refused["Retry-After"] == str(utils.TOTP_ATTEMPT_TTL_SECONDS)
    assert refused.json()["message"] == views.CODE_ATTEMPTS_EXHAUSTED_MESSAGE
    compare.assert_not_called()
    assert is_enrolled(user)


def test_enable_refuses_every_code_once_the_budget_is_spent(
    creator_factory, frozen_now, mocker,
):
    user = enrolled(creator_factory, is_active=False)
    statuses = [
        enable(user, wrong_code(frozen_now)).status_code
        for _ in range(CODE_LIMIT)
    ]
    assert statuses == [400] * CODE_LIMIT

    compare = mocker.spy(utils, "consume_token")
    refused = enable(user, right_code(frozen_now))

    assert refused.status_code == 429, refused.content
    assert refused["Retry-After"] == str(utils.TOTP_ATTEMPT_TTL_SECONDS)
    compare.assert_not_called()
    assert not is_enrolled(user)


def test_the_right_code_works_on_the_last_attempt(creator_factory, frozen_now):
    leaving = enrolled(creator_factory)
    joining = enrolled(creator_factory, is_active=False)
    for _ in range(CODE_LIMIT - 1):
        disable(leaving, token=wrong_code(frozen_now))
        enable(joining, wrong_code(frozen_now))

    assert disable(leaving, token=right_code(frozen_now)).status_code == 200
    assert enable(joining, right_code(frozen_now)).status_code == 200
    assert not is_enrolled(leaving)
    assert is_enrolled(joining)


def test_enable_and_disable_spend_one_code_budget(creator_factory, frozen_now):
    user = enrolled(creator_factory)
    for route in itertools.islice(itertools.cycle([disable, enable]), CODE_LIMIT):
        if route is disable:
            disable(user, token=wrong_code(frozen_now))
        else:
            enable(user, wrong_code(frozen_now))
    assert enable(user, right_code(frozen_now)).status_code == 429
    assert disable(user, token=right_code(frozen_now)).status_code == 429


def test_a_spent_settings_budget_leaves_sign_in_alone(creator_factory, frozen_now):
    user = enrolled(creator_factory)
    for _ in range(CODE_LIMIT + 1):
        disable(user, token=wrong_code(frozen_now))
    signed_in = APIClient(REMOTE_ADDR=next(_addresses)).post(
        "/api/token/password/",
        {"username": user.username, "password": PASSWORD,
         "otp_token": right_code(frozen_now)}, format="json",
    )
    assert signed_in.status_code == 200, signed_in.content


def test_an_uncountable_code_is_refused(creator_factory, frozen_now, mocker):
    leaving = enrolled(creator_factory)
    joining = enrolled(creator_factory, is_active=False)
    mocker.patch.object(utils, "claim_totp_attempt", return_value=None)
    compare = mocker.spy(utils, "consume_token")
    assert disable(leaving, token=right_code(frozen_now)).status_code == 403
    assert enable(joining, right_code(frozen_now)).status_code == 400
    compare.assert_not_called()
    assert is_enrolled(leaving)
    assert not is_enrolled(joining)


def test_a_spent_code_budget_belongs_to_one_account(creator_factory, frozen_now):
    spent, other = enrolled(creator_factory), enrolled(creator_factory)
    for _ in range(CODE_LIMIT + 1):
        disable(spent, token=wrong_code(frozen_now))
    assert disable(other, token=right_code(frozen_now)).status_code == 200


def test_no_view_compares_a_code_outside_the_budget():
    """``consume_token`` is uncounted, so only ``otp.utils`` may call it."""
    from pathlib import Path

    root = Path(utils.__file__).resolve().parents[2]
    callers = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if not path.name.startswith("test_") and "tests" not in path.parts
        and "consume_token(" in path.read_text()
    }
    assert callers == {"apps/otp/utils.py"}


# --------------------------------------------------------------------------- #
# The current password: turning two-factor off, and both change routes
# --------------------------------------------------------------------------- #
def ask(user, route, password):
    if route == DISABLE:
        return disable(user, password=password)
    return change(user, route, old=password)


PASSWORD_ROUTES = [(DISABLE, 403), (EMAILS_CHANGE, 400), (AUTH_CHANGE, 400)]


@pytest.mark.parametrize("route, refused_status", PASSWORD_ROUTES)
def test_no_password_is_checked_once_the_budget_is_spent(
    creator_factory, mocker, route, refused_status,
):
    user = creator_factory(password=PASSWORD)
    if route == DISABLE:
        OTPSecret.objects.create(user=user, secret=SECRET, is_active=True)
    statuses = [
        ask(user, route, "not-it").status_code for _ in range(PASSWORD_LIMIT)
    ]
    assert statuses == [refused_status] * PASSWORD_LIMIT

    compare = mocker.spy(password_admission, "check_password")
    refused = ask(user, route, PASSWORD)

    assert refused.status_code == 429, refused.content
    assert refused["Retry-After"] == str(
        password_admission.CURRENT_PASSWORD_WINDOW_SECONDS)
    assert password_admission.CURRENT_PASSWORD_EXHAUSTED_MESSAGE in (
        refused.content.decode())
    compare.assert_not_called()
    user.refresh_from_db()
    assert user.check_password(PASSWORD)
    assert is_enrolled(user) is (route == DISABLE)


@pytest.mark.parametrize("route, refused_status", PASSWORD_ROUTES)
def test_the_right_password_works_on_the_last_attempt_and_releases_the_count(
    creator_factory, route, refused_status,
):
    user = creator_factory(password=PASSWORD)
    OTPSecret.objects.create(user=user, secret=SECRET, is_active=route == DISABLE)
    for _ in range(PASSWORD_LIMIT - 1):
        assert ask(user, route, "not-it").status_code == refused_status

    accepted = ask(user, route, PASSWORD)

    assert accepted.status_code == 200, accepted.content
    user.refresh_from_db()
    assert user.check_password(PASSWORD if route == DISABLE else NEW_PASSWORD)
    # The count is back to zero, so one more slip is just a slip.
    checked = password_admission.check_current_password(user, "not-it")
    assert checked is password_admission.CurrentPassword.INCORRECT


@pytest.mark.parametrize("route, _refused", PASSWORD_ROUTES)
def test_the_three_routes_share_one_password_budget(creator_factory, route, _refused):
    user = enrolled(creator_factory)
    others = itertools.cycle([r for r, _ in PASSWORD_ROUTES if r != route])
    for _ in range(PASSWORD_LIMIT):
        ask(user, next(others), "not-it")
    assert ask(user, route, PASSWORD).status_code == 429


@pytest.mark.parametrize("route", [EMAILS_CHANGE, AUTH_CHANGE])
def test_a_spent_password_budget_belongs_to_one_account(creator_factory, route):
    spent = creator_factory(password=PASSWORD)
    other = creator_factory(password=PASSWORD)
    for _ in range(PASSWORD_LIMIT + 1):
        change(spent, route, old="not-it")
    assert change(other, route).status_code == 200


def test_the_password_budget_leaves_sign_in_alone(creator_factory, settings):
    """Neither the per-username nor the global sign-in counter moves."""
    settings.PASSWORD_TOKEN_GLOBAL_FAILURE_LIMIT = 1
    user = creator_factory(password=PASSWORD)
    for _ in range(PASSWORD_LIMIT + 1):
        change(user, EMAILS_CHANGE, old="not-it")
    signed_in = APIClient(REMOTE_ADDR=next(_addresses)).post(
        "/api/token/password/",
        {"username": user.username, "password": PASSWORD}, format="json",
    )
    assert signed_in.status_code == 200, signed_in.content


def test_disable_checks_the_password_the_account_has_now(creator_factory):
    """Not the one it had when authentication loaded the caller."""
    user = enrolled(creator_factory)
    client = client_for(user)
    changed = Creator.objects.get(pk=user.pk)
    changed.set_password(NEW_PASSWORD)
    changed.save(update_fields=["password"])
    refused = client.delete(DISABLE, {"password": PASSWORD}, format="json")
    assert refused.status_code == 403, refused.content
    accepted = client.delete(DISABLE, {"password": NEW_PASSWORD}, format="json")
    assert accepted.status_code == 200, accepted.content


def test_an_attempt_is_counted_before_the_password_is_hashed(
    creator_factory, mocker,
):
    user = creator_factory(password=PASSWORD)
    order = mocker.Mock()
    order.attach_mock(mocker.spy(password_admission, "_claim"), "claim")
    order.attach_mock(mocker.spy(password_admission, "check_password"), "check")
    password_admission.check_current_password(user, "not-it")
    assert [call[0] for call in order.mock_calls] == ["claim", "check"]


@pytest.mark.parametrize("route, _refused", PASSWORD_ROUTES)
def test_an_uncountable_attempt_is_refused(creator_factory, mocker, route, _refused):
    user = creator_factory(password=PASSWORD)
    if route == DISABLE:
        OTPSecret.objects.create(user=user, secret=SECRET, is_active=True)
    mocker.patch.object(
        password_admission._cache, "add", side_effect=RuntimeError("down"))
    response = ask(user, route, PASSWORD)
    assert response.status_code == 503, response.content
    user.refresh_from_db()
    assert user.check_password(PASSWORD)
    assert is_enrolled(user) is (route == DISABLE)


def test_emails_route_does_not_rehash_a_password_it_goes_on_to_refuse(
    creator_factory, settings,
):
    """A mistyped code must not rewrite the hash and end other sessions."""
    from django.contrib.auth.hashers import make_password

    user = enrolled(creator_factory)
    settings.PASSWORD_HASHERS = [
        "django.contrib.auth.hashers.PBKDF2PasswordHasher",
        "django.contrib.auth.hashers.MD5PasswordHasher",
    ]
    outdated = make_password(PASSWORD, hasher="md5")
    Creator.objects.filter(pk=user.pk).update(password=outdated)

    response = change(user, EMAILS_CHANGE)

    assert response.status_code == 400, response.content
    assert "otp_token" in response.json()
    assert Creator.objects.get(pk=user.pk).password == outdated


def test_both_change_routes_draw_on_one_pacer(creator_factory, pacers):
    pacers.restore()
    limit = int(
        throttling.PasswordChangeRateThrottle().rate.split("/")[0])
    user = creator_factory(password=PASSWORD)
    routes = itertools.cycle([EMAILS_CHANGE, AUTH_CHANGE])
    # Refused for the new password, so no password failure is involved.
    statuses = [
        change(user, next(routes), new="123").status_code for _ in range(limit)
    ]
    assert statuses == [400] * limit
    for route in (EMAILS_CHANGE, AUTH_CHANGE):
        assert change(user, route).status_code == 429
    assert change(creator_factory(password=PASSWORD), EMAILS_CHANGE).status_code == 200


# --------------------------------------------------------------------------- #
# The retired sign-in route
# --------------------------------------------------------------------------- #
def test_the_otp_login_route_is_gone(creator_factory, frozen_now):
    user = enrolled(creator_factory)
    client = APIClient()
    response = client.post("/api/otp/login/", {
        "username": user.username, "password": PASSWORD,
        "token": right_code(frozen_now),
    }, format="json")
    assert response.status_code == 404
    assert "_auth_user_id" not in client.session
