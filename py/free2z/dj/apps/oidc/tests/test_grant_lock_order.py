"""Everything that writes a grant locks the account first, then the grant.

One request is stopped where it holds its grant and is about to project it to
the ledger, which needs the account. A second request for the same account runs
into it there. Both must finish.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pyotp
import pytest
from django.db import connection, connections
from rest_framework.test import APIClient

from dj.apps.oidc import consent, ledger_projection
from dj.apps.otp.models import OTPSecret

from .conftest import WEB_REDIRECT, Flow, form_post
from .test_consent_factor_race import _wait_for_block
from .test_flow_security import _age_revocation

pytestmark = pytest.mark.django_db(transaction=True)
PASSWORD = "a-long-fixture-password"


def disconnect(client, app, _refresh):
    return client.delete(f"/api/oauth/grants/{app.pk}/").status_code


def update_cap(client, app, _refresh):
    return client.put(
        f"/api/oauth/grants/{app.pk}/cap/",
        {"spend_cap_2z": 50, "cap_period": "month"}, format="json").status_code


def reuse_refresh_token(_client, app, refresh):
    return form_post(APIClient(), "/api/oauth/token", {
        "grant_type": "refresh_token", "refresh_token": refresh,
        "client_id": app.client_id}).status_code


def change_password(client, _app, _refresh):
    return client.post("/api/emails/change-password", {
        "old_password": PASSWORD, "new_password": f"{PASSWORD}-2"}, format="json").status_code


def turn_two_factor_off(client, _app, _refresh):
    return client.delete(
        "/api/otp/disable/", {"password": PASSWORD}, format="json").status_code


@pytest.mark.parametrize("second, second_answer", [
    (change_password, 200), (turn_two_factor_off, 200), (disconnect, 204),
], ids=["password", "two-factor", "disconnect"])
@pytest.mark.parametrize("first, first_answer", [
    (disconnect, 204), (update_cap, 200), (reuse_refresh_token, 400),
], ids=["disconnect", "cap", "reused-token"])
def test_two_grant_writers_never_wait_for_each_other(
    creator_factory, web_app, monkeypatch, first, first_answer, second, second_answer,
):
    member = creator_factory(username="member", password=PASSWORD)
    browser, other_browser = APIClient(), APIClient()
    for client in (browser, other_browser):
        client.raise_request_exception = False
        client.force_login(member)
    flow = Flow(browser, member, web_app, redirect_uri=WEB_REDIRECT,
                scope="openid ai:invoke offline_access")
    used = flow.run(spend_cap_2z=100)["refresh_token"]
    assert flow.refresh(used).status_code == 200
    _age_revocation(used, 61)  # presented again, it now counts as reused
    if second is turn_two_factor_off:
        OTPSecret.objects.create(
            user=member, secret=pyotp.random_base32(), is_active=True)

    holding, release, started = Event(), Event(), Event()
    pid = []
    project = ledger_projection.sync_grant

    def stop_the_first(authorization):
        if not holding.is_set():
            holding.set()
            assert release.wait(15)
        return project(authorization)

    monkeypatch.setattr(ledger_projection, "sync_grant", stop_the_first)

    def run(request, client):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                if client is other_browser:
                    pid.append(cursor.fetchone()[0])
                    started.set()
            return request(client, web_app, used)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(run, first, browser)
        assert holding.wait(15)
        waiting = pool.submit(run, second, other_browser)
        try:
            assert started.wait(15)
            _wait_for_block(pid[0])
        finally:
            release.set()
        assert running.result(timeout=20) == first_answer
        assert waiting.result(timeout=20) == second_answer
    # Every second request revokes the grant, whatever the first one wrote.
    assert consent.live_authorization(member, web_app) is None
