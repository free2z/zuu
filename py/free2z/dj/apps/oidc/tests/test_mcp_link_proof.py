"""Approving an account link proves what every credential exchange proves.

The approving session must have verified the account's CURRENT second factor
when it has one, and permissions that move 2Z or delete content need a recent
sign-in. Sign-ins go through ``/api/auth/login/`` (never ``force_login``,
which records nothing), except where a session without a record is the point.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
import time
from urllib.parse import parse_qs, urlsplit

import pyotp
import pytest
from django.db import connection, connections, transaction
from rest_framework.test import APIClient

from dj.apps.oidc.mcp import authorized_actor, create_link_intent
from dj.apps.oidc.models import MCPAccountGrant
from dj.apps.oidc.scopes import MCP_RECENT_SIGN_IN_SCOPES, MCP_SCOPES
from dj.apps.otp.models import OTPSecret

from .test_login_freshness import (  # noqa: F401 -- fixtures
    PASSWORD, TOTP_SECRET, _captcha_passes, age_session, frozen_totp,
    reauthenticate, sign_in,
)
from .test_mcp_connections import issue

pytestmark = pytest.mark.django_db
URL = "/api/oauth/mcp/link/"
STEP_UP = "insufficient_user_authentication"


@pytest.fixture
def token(signed_in, user):
    return issue(signed_in, user)[2]["access_token"]


@pytest.fixture
def target(creator_factory):
    return creator_factory(username="linked", password=PASSWORD)


@pytest.fixture
def browser():
    return APIClient()


def intent_for(token, target, scopes=("mcp:read",)):
    pending = create_link_intent(token, target.username, list(scopes))
    return parse_qs(urlsplit(pending["url"]).fragment)["intent"][0]


def decide(client, opaque, *, allow=True, **extra):
    return client.post(URL, {"intent": opaque, "allow": allow, **extra}, format="json")


def assert_step_up(response, target):
    assert response.status_code == 401, response.content
    assert response.json()["code"] == STEP_UP
    assert STEP_UP in response["WWW-Authenticate"]
    assert not MCPAccountGrant.objects.filter(user=target).exists()


def enrol(user, **extra):
    return OTPSecret.objects.create(user=user, secret=TOTP_SECRET, is_active=True, **extra)


def test_a_two_factor_account_approves_only_with_its_factor(
    browser, target, token, frozen_totp,  # noqa: F811
):
    sign_in(browser, target)
    enrol(target)
    opaque = intent_for(token, target)
    assert_step_up(decide(browser, opaque), target)

    # The refused request is still open: signing in with the code completes it.
    reauthenticate(browser, target, otp_token=frozen_totp())
    approved = decide(browser, opaque)
    assert approved.status_code == 200, approved.content
    with authorized_actor(token, target.username, ["mcp:read"]) as actor:
        assert actor.user.pk == target.pk


def test_a_session_without_a_recorded_sign_in_does_not_prove_the_factor(browser, target, token):
    browser.force_login(target)
    enrol(target)
    assert_step_up(decide(browser, intent_for(token, target)), target)


def test_a_retired_seed_does_not_prove_the_current_factor(
    browser, target, token, frozen_totp,  # noqa: F811
):
    factor = enrol(target)
    sign_in(browser, target, otp_token=frozen_totp())
    factor.secret = pyotp.random_base32()
    factor.save(update_fields=["secret"])
    assert_step_up(decide(browser, intent_for(token, target)), target)


def test_declining_needs_no_proof(browser, target, token):
    browser.force_login(target)
    enrol(target)
    declined = decide(browser, intent_for(token, target, MCP_SCOPES), allow=False)
    assert declined.status_code == 200, declined.content
    assert declined.json() == {"linked": False}


@pytest.mark.parametrize("pending", [False, True])
def test_an_account_without_an_active_factor_links_as_before(browser, target, token, pending):
    if pending:
        OTPSecret.objects.create(user=target, secret=TOTP_SECRET, is_active=False)
    browser.force_login(target)
    approved = decide(browser, intent_for(token, target, ["mcp:read", "mcp:write"]))
    assert approved.status_code == 200, approved.content


@pytest.mark.parametrize("scope", sorted(MCP_RECENT_SIGN_IN_SCOPES))
def test_money_and_deletion_need_a_recent_sign_in(browser, target, token, scope):
    assert {"mcp:transfer", "mcp:spend", "mcp:renew", "mcp:delete"} == MCP_RECENT_SIGN_IN_SCOPES
    sign_in(browser, target)
    age_session(target, timedelta(minutes=6))
    opaque = intent_for(token, target, ["mcp:read", scope])
    assert_step_up(decide(browser, opaque), target)

    reauthenticate(browser, target)
    approved = decide(browser, opaque)
    assert approved.status_code == 200, approved.content
    assert approved.json()["account"]["scopes"] == ["mcp:read", scope]


def test_leaving_those_permissions_out_needs_no_recent_sign_in(browser, target, token):
    sign_in(browser, target)
    age_session(target)
    approved = decide(browser, intent_for(token, target, MCP_SCOPES), scopes=["mcp:read"])
    assert approved.status_code == 200, approved.content
    assert approved.json()["account"]["scopes"] == ["mcp:read"]


@pytest.mark.django_db(transaction=True)
def test_approval_waits_for_an_enrolment_then_requires_the_factor(browser, target, token):
    """The factor is read under the account's lock, so none can land unseen."""
    sign_in(browser, target)
    opaque = intent_for(token, target)
    entered, release, started = Event(), Event(), Event()
    pid = []

    def enrolling():
        from dj.apps.otp.utils import lock_factor
        try:
            with transaction.atomic():
                lock_factor(target)
                enrol(target)
                entered.set()
                assert release.wait(10)
        finally:
            connections.close_all()

    def approving():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid.append(cursor.fetchone()[0])
            started.set()
            return decide(browser, opaque)
        finally:
            connections.close_all()

    def wait_for_block():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute("SELECT cardinality(pg_blocking_pids(%s))", [pid[0]])
                if cursor.fetchone()[0]:
                    return
            time.sleep(0.01)
        pytest.fail("the approval never waited for the enrolment")

    with ThreadPoolExecutor(max_workers=2) as pool:
        enrolment = pool.submit(enrolling)
        assert entered.wait(10)
        approval = pool.submit(approving)
        try:
            assert started.wait(10)
            wait_for_block()
        finally:
            release.set()
        enrolment.result(timeout=10)
        response = approval.result(timeout=10)

    assert_step_up(response, target)
