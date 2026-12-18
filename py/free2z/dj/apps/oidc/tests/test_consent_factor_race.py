"""The consent POST's TOTP check and code issuance serialize with enrolment.

Codex review of #1760: the POST used to read the factor without a lock, so a
password-only session could read "no active factor" while an enrolment was
committing, then wait on ``record_consent``'s account lock and mint a code
once the enrolment had landed. The POST now takes the consenting accounts'
locks first and reads the factor after them, so it waits for the enrolment
and then sees it.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, UTC
from threading import Event
from types import SimpleNamespace
import time

import pyotp
import pytest
from django.core.cache import cache
from django.db import connection, connections, transaction
from rest_framework.test import APIClient

from dj.apps.oidc.models import AuthorizationCode
from dj.apps.otp.models import OTPSecret

from .conftest import WEB_REDIRECT, Flow

pytestmark = pytest.mark.django_db(transaction=True)

SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
VERIFICATION_TIME = datetime(2030, 1, 1, 12, 0, 15, tzinfo=UTC)


@pytest.fixture(autouse=True)
def frozen_otp_clock(mocker):
    mocker.patch(
        "dj.apps.otp.utils.timezone",
        SimpleNamespace(now=lambda: VERIFICATION_TIME),
    )
    cache.clear()
    yield
    cache.clear()


def _client(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def _wait_for_block(pid):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute("SELECT cardinality(pg_blocking_pids(%s))", [pid])
            if cursor.fetchone()[0]:
                return
        time.sleep(0.01)
    pytest.fail("the consent POST never waited for the enrolment's lock")


@pytest.mark.parametrize("initial", ["absent", "pending"])
def test_consent_post_waits_for_enrolment_then_requires_the_factor(
    user, web_app, initial,
):
    if initial == "pending":
        OTPSecret.objects.create(user=user, secret=SECRET)
    flow = Flow(_client(user), user, web_app, redirect_uri=WEB_REDIRECT,
                scope="openid profile")
    evaluated = flow.evaluate().json()
    assert evaluated["action"] == "consent", evaluated

    enroller = APIClient()
    enroller.force_login(user)
    entered, release, started = Event(), Event(), Event()
    pid = []

    def enrol():
        try:
            with transaction.atomic():
                seed = SECRET
                if initial == "absent":
                    setup = enroller.post("/api/otp/setup/")
                    assert setup.status_code == 201, setup.content
                    seed = setup.json()["secret"]
                enabled = enroller.post(
                    "/api/otp/enable/",
                    {"token": pyotp.TOTP(seed).at(VERIFICATION_TIME)},
                    format="json",
                )
                assert enabled.status_code == 200, enabled.content
                entered.set()
                assert release.wait(10)
        finally:
            connections.close_all()

    def decide():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid.append(cursor.fetchone()[0])
            started.set()
            return _client(user).post("/api/oauth/authorize", {
                "request_id": evaluated["request_id"],
                "authorization_request": evaluated["authorization_request"],
                "allow": True,
            }, format="json")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        enrolling = pool.submit(enrol)
        assert entered.wait(10)
        deciding = pool.submit(decide)
        try:
            assert started.wait(10)
            _wait_for_block(pid[0])
        finally:
            release.set()
        enrolling.result(timeout=10)
        response = deciding.result(timeout=10)

    body = response.json()
    assert (body.get("action"), body.get("reason")) == ("login", "mfa_required"), body
    assert not AuthorizationCode.objects.filter(user=user).exists()


def test_consent_post_takes_the_account_locks_before_reading_the_factor(
    user, web_app, monkeypatch,
):
    """Lock ORDER, pinned: accounts (pk order, as record_consent) -> factor."""
    from dj.apps.oidc import consent
    from dj.apps.oidc import views as oidc_views

    flow = Flow(_client(user), user, web_app, redirect_uri=WEB_REDIRECT,
                scope="openid profile")
    evaluated = flow.evaluate().json()
    calls = []
    original_lock = consent.lock_consenting_accounts
    original_factor = oidc_views.AuthorizeView._current_factor

    def lock(*args, **kwargs):
        calls.append(("lock", connection.in_atomic_block))
        return original_lock(*args, **kwargs)

    def factor(u):
        calls.append(("factor", connection.in_atomic_block))
        return original_factor(u)

    monkeypatch.setattr(consent, "lock_consenting_accounts", lock)
    monkeypatch.setattr(oidc_views.AuthorizeView, "_current_factor", staticmethod(factor))

    decided = flow.decide(evaluated).json()

    assert decided["action"] == "redirect", decided
    # First the POST's own lock, then the factor read, then record_consent's
    # (re-entrant) lock -- all inside one transaction.
    assert calls[:2] == [("lock", True), ("factor", True)], calls
    assert all(in_atomic for _, in_atomic in calls), calls
