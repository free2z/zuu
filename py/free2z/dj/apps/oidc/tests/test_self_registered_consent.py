"""What the consent step says about an app that registered itself.

``/api/oauth/register`` is open, so the consent data marks its clients and
carries the host the authorization code will go to.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
from rest_framework.test import APIClient

from dj.apps.oidc import redirects
from dj.apps.oidc.mcp import create_link_intent
from dj.apps.oidc.models import F2ZApplication
from dj.apps.oidc.scopes import mcp_resource

from .conftest import (
    LOOPBACK_REQUESTED, PRIVATE_SCHEME_REDIRECT, WEB_REDIRECT, Flow, record_sign_in,
)
from .test_mcp_connections import SCOPES, issue

pytestmark = pytest.mark.django_db


def register(redirect, **extra):
    return APIClient().post("/api/oauth/register", {
        "client_name": "Desktop Agent", "redirect_uris": [redirect],
        "token_endpoint_auth_method": "none", **extra,
    }, format="json")


def consent_for(client, user, app, redirect, scope=SCOPES, **params):
    if "mcp:" in scope:
        params["resource"] = mcp_resource()
        record_sign_in(client, user)
    answer = Flow(client, user, app, redirect_uri=redirect, scope=scope).evaluate(**params)
    assert answer.status_code == 200, answer.content
    assert answer.json()["action"] == "consent", answer.json()
    return answer.json()["consent"]


@pytest.mark.parametrize("redirect, requested, kind, host", [
    (WEB_REDIRECT, WEB_REDIRECT, "https", "app.example.com"),
    ("https://app.example.com:8443/cb", "https://app.example.com:8443/cb", "https", "app.example.com:8443"),
    ("http://localhost:62876/callback", "http://localhost:62876/callback", "loopback", "localhost:62876"),
    ("http://127.0.0.1:0/callback", LOOPBACK_REQUESTED, "loopback", "127.0.0.1:49152"),
    (PRIVATE_SCHEME_REDIRECT, PRIVATE_SCHEME_REDIRECT, "private_scheme", "com.example.tutor"),
])
def test_a_self_registered_app_is_marked_with_its_destination(
    signed_in, user, redirect, requested, kind, host,
):
    registered = register(redirect)
    assert registered.status_code == 201, registered.content
    app = F2ZApplication.objects.get(client_id=registered.json()["client_id"])
    consent = consent_for(signed_in, user, app, requested)
    assert consent["application"]["self_registered"] is True
    assert consent["application"]["first_party"] is False
    assert consent["application"]["developer"] is None
    assert (consent["redirect_kind"], consent["redirect_host"]) == (kind, host)


def test_owned_and_first_party_apps_are_not_marked(signed_in, user, web_app):
    owned = consent_for(signed_in, user, web_app, WEB_REDIRECT, scope="openid")
    assert owned["application"]["self_registered"] is False
    assert owned["redirect_host"] == "app.example.com"

    first_party = F2ZApplication.objects.create(
        name="Free2Z", first_party=True, client_type=F2ZApplication.CLIENT_PUBLIC,
        redirect_uris=WEB_REDIRECT, allowed_scopes="openid",
    )
    ours = consent_for(signed_in, user, first_party, WEB_REDIRECT, scope="openid")
    assert ours["application"]["self_registered"] is False


def test_an_app_an_account_has_claimed_is_not_marked(signed_in, user, developer):
    app = F2ZApplication.objects.get(client_id=register(WEB_REDIRECT).json()["client_id"])
    app.user = developer
    app.save()
    consent = consent_for(signed_in, user, app, WEB_REDIRECT)
    assert consent["application"]["self_registered"] is False
    assert consent["application"]["developer"] == developer.username


def test_the_account_link_review_marks_a_self_registered_app(signed_in, user, creator_factory):
    app, _, tokens = issue(signed_in, user)
    target = creator_factory(username="target")
    browser = APIClient()
    browser.force_login(target)

    def review():
        pending = create_link_intent(tokens["access_token"], target.username, ["mcp:read"])
        opaque = parse_qs(urlsplit(pending["url"]).fragment)["intent"][0]
        answer = browser.post("/api/oauth/mcp/link/evaluate/", {"intent": opaque}, format="json")
        assert answer.status_code == 200, answer.content
        return answer.json()["application"]

    assert review()["self_registered"] is True
    app.refresh_from_db()
    app.user = user
    app.save()
    assert review()["self_registered"] is False


UNSHOWABLE = [
    "https://b\u00fccher.example/cb",
    "https://app.example\\.example.com/cb",
    "https://127.1/cb",
    "https://app..example/cb",
]


@pytest.mark.parametrize("redirect", UNSHOWABLE)
def test_a_host_that_cannot_be_shown_exactly_is_not_registered(redirect):
    refused = register(redirect, token_endpoint_auth_method="client_secret_basic")
    assert refused.status_code == 400, refused.content
    assert refused.json()["error"] == "invalid_redirect_uri"


@pytest.mark.parametrize("redirect", ["https://127.1/cb", "https://app..example/cb"])
def test_an_older_registration_with_such_a_host_gets_no_consent(signed_in, user, redirect):
    app = F2ZApplication.objects.get(client_id=register(WEB_REDIRECT).json()["client_id"])
    F2ZApplication.objects.filter(pk=app.pk).update(redirect_uris=redirect)
    flow = Flow(signed_in, user, app, redirect_uri=redirect, scope=SCOPES)
    answer = flow.evaluate(resource=mcp_resource())
    assert answer.status_code == 400, answer.content
    assert "plain ASCII" in answer.json()["error_description"]
    # An operator can still act on the row.
    app.refresh_from_db()
    app.frozen = True
    app.save()


@pytest.mark.parametrize("uri, kind, shown", [
    ("https://APP.example.com/cb", redirects.KIND_HTTPS, "app.example.com"),
    ("https://app.example.com:443/cb", redirects.KIND_HTTPS, "app.example.com"),
    ("https://app.example.com:99999/cb", redirects.KIND_HTTPS, None),
    ("http://[::1]:5000/cb", redirects.KIND_LOOPBACK, "[::1]:5000"),
    ("https://[2001:DB8::1]/cb", redirects.KIND_HTTPS, "[2001:db8::1]"),
    ("https://[::ffff:192.0.2.1]/cb", redirects.KIND_HTTPS, None),
    ("https://[fe80::1%25eth0]/cb", redirects.KIND_HTTPS, None),
    ("https://[broken/cb", redirects.KIND_HTTPS, None),
])
def test_destination_is_written_as_a_browser_writes_it(uri, kind, shown):
    assert redirects.destination(uri, kind) == shown
