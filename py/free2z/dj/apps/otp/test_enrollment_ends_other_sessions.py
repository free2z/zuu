"""Turning two-factor on or off signs the account out everywhere else.

What the person sees: this browser (or this token) keeps working, and every
other session, token and connected app has to sign in or ask again.
"""
from __future__ import annotations

from datetime import timedelta

import pyotp
import pytest
from django.contrib.sessions.models import Session
from django.urls import reverse
from django.utils import timezone
from knox.models import AuthToken
from rest_framework.test import APIClient

from dj.apps.emails.models import Email, PasswordResetToken
from dj.apps.g12f.models import Creator
from dj.apps.identity.models import AuthContext
from dj.apps.ktauth.credentials import identity_can_authenticate, issue_bearer_token
from dj.apps.ktauth.tests.test_ownership_event_revokes_sessions import run_session_sweep
from dj.apps.oidc.models import AccessToken, AppAuthorization, MCPAccountGrant, RefreshToken
from dj.apps.oidc.tests.conftest import (  # noqa: F401 -- fixtures
    Flow, WEB_REDIRECT, _fresh_caches, developer, keyring, web_app,
)
from dj.apps.oidc.tests.test_login_freshness import (  # noqa: F401 -- fixtures
    PASSWORD, _captcha_passes, age_session, reauthenticate, sign_in,
)
from dj.apps.oidc.tests.test_mcp_connections import issue, link
from dj.apps.otp.models import OTPSecret
from dj.apps.social.models import SocialIdentity

pytestmark = pytest.mark.django_db
STEP_UP = "insufficient_user_authentication"
ME = "/api/auth/user/"


@pytest.fixture
def member(creator_factory):
    return creator_factory(username="alice", password=PASSWORD)


@pytest.fixture
def browser(member):
    client = APIClient()
    sign_in(client, member)
    return client


def signed_in(client):
    status = client.get(ME).status_code
    assert status in (200, 403)
    return status == 200


def bearer(token):
    return APIClient(HTTP_AUTHORIZATION=f"Token {token}")


def code_for(user):
    factor = OTPSecret.objects.get(user=user)
    # A code is good once per step; these tests use several in a row.
    OTPSecret.objects.filter(pk=factor.pk).update(last_used_at=None)
    return pyotp.TOTP(factor.secret).now()


def turn_on(client, user):
    started = client.post("/api/otp/setup/")
    assert started.status_code == 201, started.content
    return client.post("/api/otp/enable/", {"token": code_for(user)}, format="json")


def turn_off(client, **proof):
    return client.delete("/api/otp/disable/", proof, format="json")


def add_factor(user):
    """An active factor from before, without going through the routes."""
    return OTPSecret.objects.create(
        user=user, secret=pyotp.random_base32(), is_active=True)


def everything_else(user, web_app):  # noqa: F811
    """Another browser, a Knox token, an app and an assistant connection."""
    other = APIClient()
    sign_in(other, user, **(
        {"otp_token": code_for(user)}
        if OTPSecret.objects.filter(user=user, is_active=True).exists() else {}
    ))
    _, raw = issue_bearer_token(user, Creator.objects.get(pk=user.pk).kt_account_epoch)
    app = Flow(other, user, web_app, redirect_uri=WEB_REDIRECT,
               scope="openid profile offline_access")
    app_tokens = app.run()
    assert signed_in(other) and signed_in(bearer(raw))
    return other, raw, app, app_tokens


def assert_only_this_one_is_left(client, user, others):
    other, raw, app, app_tokens = others
    assert signed_in(client)
    assert not signed_in(other)
    assert bearer(raw).get(ME).status_code == 403
    assert not AuthToken.objects.filter(user=user).exists()
    assert app.refresh(app_tokens["refresh_token"]).status_code == 400
    assert not AccessToken.objects.filter(user=user).exists()
    assert not RefreshToken.objects.filter(user=user, revoked__isnull=True).exists()
    assert not AppAuthorization.objects.live().filter(user=user).exists()


def test_turning_it_on_leaves_only_this_session(browser, member, web_app):  # noqa: F811
    others = everything_else(member, web_app)
    answer = turn_on(browser, member)
    assert answer.status_code == 200, answer.content
    assert answer.json() == {
        "message": "Verification successful.", "other_sessions_ended": True,
        "email_confirmation_ended": False}
    assert_only_this_one_is_left(browser, member, others)


@pytest.mark.parametrize("proof", ["code", "password"])
def test_turning_it_off_leaves_only_this_session(member, web_app, proof):  # noqa: F811
    add_factor(member)
    browser = APIClient()
    sign_in(browser, member, otp_token=code_for(member))
    others = everything_else(member, web_app)
    answer = turn_off(browser, **(
        {"token": code_for(member)} if proof == "code" else {"password": PASSWORD}))
    assert answer.status_code == 200, answer.content
    assert answer.json() == {
        "message": "OTP deleted successfully.", "other_sessions_ended": True,
        "email_confirmation_ended": False}
    assert_only_this_one_is_left(browser, member, others)


def test_the_kept_session_has_a_new_key_and_survives_the_cleanup(browser, member):
    copied = APIClient()
    copied.cookies["sessionid"] = browser.cookies["sessionid"].value
    assert signed_in(copied)
    assert turn_on(browser, member).status_code == 200
    assert browser.cookies["sessionid"].value != copied.cookies["sessionid"].value
    assert not signed_in(copied)

    run_session_sweep(member)
    assert signed_in(browser)
    live = [s for s in Session.objects.filter(expire_date__gt=timezone.now())
            if s.get_decoded().get("_auth_user_id") == str(member.pk)]
    assert [s.session_key for s in live] == [browser.cookies["sessionid"].value]


def test_the_kept_session_is_the_same_sign_in_as_before(
    browser, member, web_app,  # noqa: F811
):
    before = AuthContext.objects.get(creator=member)
    assert turn_on(browser, member).status_code == 200
    context = AuthContext.objects.get(
        creator=member, account_epoch=Creator.objects.get(pk=member.pk).kt_account_epoch)
    assert (context.auth_time, context.amr) == (before.auth_time, ["pwd"])

    # Connecting an app asks for a sign-in with the new factor, then goes on.
    flow = Flow(browser, member, web_app, redirect_uri=WEB_REDIRECT, scope="openid")
    asked = flow.evaluate().json()
    assert (asked["action"], asked["reason"]) == ("login", "mfa_required")
    reauthenticate(browser, member, otp_token=code_for(member))
    assert flow.evaluate().json()["action"] == "consent"


def test_a_token_that_turns_it_on_keeps_working(member):
    client = APIClient()
    sign_in(client, member)
    minted = client.post("/api/token/login/")
    raw = minted.json()["token"]
    caller = bearer(raw)
    assert turn_on(caller, member).status_code == 200
    assert signed_in(caller)
    assert not signed_in(client)
    assert AuthToken.objects.filter(user=member).count() == 1


def test_assistant_connections_and_account_links_end(browser, member, creator_factory):
    owner = creator_factory(username="owner", password=PASSWORD)
    owners_browser = APIClient()
    sign_in(owners_browser, owner)
    connection = issue(owners_browser, owner)[2]["access_token"]
    link(connection, member)
    issue(browser, member)

    assert turn_on(browser, member).status_code == 200

    listed = browser.get("/api/oauth/mcp/connections/").json()
    assert listed["connections"] and listed["account_grants"]
    assert not any(c["available"] for c in listed["connections"])
    assert not any(g["available"] for g in listed["account_grants"])
    # The other person's own connection is untouched.
    theirs = MCPAccountGrant.objects.get(user=owner)
    assert theirs.account_epoch == Creator.objects.get(pk=owner.pk).kt_account_epoch


def test_an_unspent_reset_link_ends(browser, member):
    email = Email.objects.create(
        user=member, email="alice@example.test", token="t", confirmed_at=timezone.now(),
        expires_at=timezone.now() + timedelta(days=1))
    reset = PasswordResetToken.objects.create(email=email)
    assert turn_on(browser, member).status_code == 200
    reset.refresh_from_db()
    assert reset.used


@pytest.mark.parametrize("change", ["on", "off"])
def test_a_pending_email_confirmation_is_reported_and_can_be_sent_again(
    member, change, mocker,
):
    if change == "off":
        add_factor(member)
    browser = APIClient()
    sign_in(browser, member, **(
        {"otp_token": code_for(member)} if change == "off" else {}))
    email = Email.objects.create(
        user=member, email="alice@example.test", token="first-link",
        expires_at=timezone.now() + timedelta(days=1))

    def landing():
        email.refresh_from_db()
        return APIClient().get("/api/emails/confirm", {"token": email.token}).status_code

    assert landing() == 200
    answer = turn_on(browser, member) if change == "on" else turn_off(
        browser, password=PASSWORD)
    assert answer.json()["email_confirmation_ended"] is True
    assert landing() == 404

    # The usual pause between two mails applies to this one too.
    Email.objects.filter(pk=email.pk).update(
        updated_at=timezone.now() - timedelta(minutes=6))
    mocker.patch("dj.apps.emails.views._bounded_recovery_send", return_value=1)
    sent = browser.post("/api/emails/resend")
    assert sent.status_code == 204, sent.content
    assert landing() == 200


@pytest.mark.parametrize("state", ["confirmed", "expired"])
def test_only_a_link_that_still_worked_is_reported(browser, member, state):
    past, ahead = timezone.now() - timedelta(days=1), timezone.now() + timedelta(days=1)
    email = Email.objects.create(
        user=member, email="alice@example.test", token="a-link",
        confirmed_at=past if state == "confirmed" else None,
        expires_at=past if state == "expired" else ahead)
    assert turn_on(browser, member).json()["email_confirmation_ended"] is False
    email.refresh_from_db()
    assert (email.confirmed_at is not None) is (state == "confirmed")


@pytest.mark.parametrize("change", ["on", "off"])
def test_linked_sign_in_methods_still_work(member, change):
    identity = SocialIdentity.objects.create(
        creator=member, provider="google", provider_uid="fixture",
        linked_at_epoch=member.kt_account_epoch)
    browser = APIClient()
    if change == "off":
        add_factor(member)
        sign_in(browser, member, otp_token=code_for(member))
        assert turn_off(browser, password=PASSWORD).status_code == 200
    else:
        sign_in(browser, member)
        assert turn_on(browser, member).status_code == 200
    identity.refresh_from_db()
    assert identity_can_authenticate(identity, Creator.objects.get(pk=member.pk))


def test_starting_needs_a_recent_sign_in(browser, member):
    age_session(member, timedelta(minutes=6))
    refused = browser.post("/api/otp/setup/")
    assert refused.status_code == 401, refused.content
    assert refused.json()["code"] == STEP_UP
    assert not OTPSecret.objects.filter(user=member).exists()
    # An account that has it on is told so, without another sign-in.
    add_factor(member)
    assert browser.post("/api/otp/setup/").status_code == 409


def test_finishing_may_take_longer_than_the_sign_in_lasts(browser, member):
    assert browser.post("/api/otp/setup/").status_code == 201
    age_session(member, timedelta(minutes=20))
    done = browser.post("/api/otp/enable/", {"token": code_for(member)}, format="json")
    assert done.status_code == 200, done.content


@pytest.mark.parametrize("attempt", ["wrong code", "abandoned setup", "already on"])
def test_nothing_ends_when_nothing_changes(browser, member, attempt):
    other = APIClient()
    sign_in(other, member)
    if attempt == "wrong code":
        browser.post("/api/otp/setup/")
        assert browser.post(
            "/api/otp/enable/", {"token": "000000x"}, format="json").status_code == 400
    elif attempt == "abandoned setup":
        browser.post("/api/otp/setup/")
        answer = turn_off(browser, password=PASSWORD)
        assert answer.json()["other_sessions_ended"] is False
    else:
        add_factor(member)
        answer = browser.post(
            "/api/otp/enable/", {"token": code_for(member)}, format="json")
        assert answer.json()["other_sessions_ended"] is False
    assert signed_in(other) and signed_in(browser)


def test_a_request_the_account_has_moved_past_is_refused(browser, member, monkeypatch):
    """The password was changed after this request authenticated: it must not
    be the credential that is kept."""
    from dj.apps.otp import views

    assert browser.post("/api/otp/setup/").status_code == 201
    code = code_for(member)
    real = views.lock_factor

    def after_a_password_change(user, **kwargs):
        Creator.objects.filter(pk=user.pk).update(
            kt_account_epoch=member.kt_account_epoch + 1)
        return real(user, **kwargs)

    monkeypatch.setattr(views, "lock_factor", after_a_password_change)
    refused = browser.post("/api/otp/enable/", {"token": code}, format="json")
    assert refused.status_code == 401, refused.content
    assert refused.json()["code"] == STEP_UP
    assert not OTPSecret.objects.get(user=member).is_active


@pytest.mark.parametrize("action", ["delete", "bulk delete", "switch off"])
def test_staff_turning_it_off_signs_the_account_out(member, admin_client, action):
    factor = add_factor(member)
    browser = APIClient()
    sign_in(browser, member, otp_token=code_for(member))
    identity = SocialIdentity.objects.create(
        creator=member, provider="google", provider_uid="fixture",
        linked_at_epoch=member.kt_account_epoch)
    if action == "delete":
        done = admin_client.post(
            reverse("admin:otp_otpsecret_delete", args=[factor.pk]), {"post": "yes"})
    elif action == "bulk delete":
        done = admin_client.post(reverse("admin:otp_otpsecret_changelist"), {
            "action": "delete_selected", "_selected_action": [factor.pk], "post": "yes"})
    else:
        done = admin_client.post(
            reverse("admin:otp_otpsecret_change", args=[factor.pk]), {})
    assert done.status_code == 302, done.content
    assert not OTPSecret.objects.filter(user=member, is_active=True).exists()
    assert not signed_in(browser)
    identity.refresh_from_db()
    assert identity_can_authenticate(identity, Creator.objects.get(pk=member.pk))


def test_staff_removing_a_factor_that_was_just_confirmed_signs_the_account_out(
    member, admin_client, monkeypatch,
):
    """The person confirms the setup after staff opened the page."""
    from dj.apps.otp import admin

    factor = OTPSecret.objects.create(
        user=member, secret=pyotp.random_base32(), is_active=False)
    browser = APIClient()
    sign_in(browser, member)
    original = admin._lock_account

    def lock_after_it_is_confirmed(user_id):
        OTPSecret.objects.filter(pk=factor.pk).update(is_active=True)
        return original(user_id)

    monkeypatch.setattr(admin, "_lock_account", lock_after_it_is_confirmed)
    done = admin_client.post(
        reverse("admin:otp_otpsecret_delete", args=[factor.pk]), {"post": "yes"})
    assert done.status_code == 302, done.content
    assert not signed_in(browser)
