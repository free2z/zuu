"""Local configuration and response fixtures for the browser callback contract."""
import runpy

import pytest
from django.http import HttpResponse

from dj.apps.social.state import STATE_TTL_SECONDS
from dj.apps.social.views import (
    ZUULI_MOBILE_PKCE_PROVIDERS,
    ZUULI_MOBILE_REDIRECT_URI,
    _code_digest,
    _matches_browser,
    _set_browser_cookie,
    is_allowed_redirect_uri,
)
from dj.apps.twitter.views import twitter_oauth1_callback_url
from dj.free2z.browser_origins import deployed_callbacks, development_callbacks, public_origins


@pytest.mark.parametrize("prefix", ["", "stage.", "test."])
def test_deployment_uses_only_the_selected_public_site(monkeypatch, prefix):
    aliases = [
        f"https://{prefix}{domain}"
        for domain in ("free2z.cash", "free2z.com", "free2give.xyz")
    ]
    monkeypatch.setenv("CANONICAL_ORIGIN", aliases[0])
    monkeypatch.setenv("DBPASS", "fixture-only")
    monkeypatch.delenv("LOCALDEV", raising=False)
    config = runpy.run_module("dj.free2z.prod_settings")
    assert config["CORS_ORIGIN_WHITELIST"] == aliases
    assert config["CSRF_TRUSTED_ORIGINS"] == aliases
    assert config["CSRF_COOKIE_NAME"] == "__Host-csrftoken"
    assert config["CSRF_COOKIE_DOMAIN"] is None
    assert config["CSRF_COOKIE_PATH"] == "/"
    assert config["CSRF_COOKIE_SECURE"] is True
    assert config["SOCIAL_REDIRECT_URI_ALLOWLIST"] == [aliases[0] + "/oauth/reauth-callback"]


@pytest.mark.parametrize("domain", ["free2z.cash", "free2z.com", "free2give.xyz"])
def test_names_outside_the_served_sites_have_no_public_origins(domain):
    origin = f"https://new.{domain}"
    assert public_origins(origin) == []
    for prefix in ("", "stage.", "test."):
        assert origin not in public_origins(f"https://{prefix}{domain}")


def test_optional_callback_aliases_require_complete_urls_for_the_same_site():
    canonical = "https://free2z.cash"
    alias = "https://free2z.com/oauth/reauth-callback"
    configured = development_callbacks() + [
        alias, "https://free2give.xyz", "https://stage.free2z.cash/oauth/reauth-callback",
    ]
    assert deployed_callbacks(canonical, configured) == [
        canonical + "/oauth/reauth-callback", alias,
    ]
    assert deployed_callbacks("https://other.example", configured) == []


@pytest.mark.parametrize("provider", ["google", "github", "x"])
def test_exact_web_callback_is_independent_of_cors(settings, provider):
    callback = "https://site.example/oauth/reauth-callback"
    settings.SOCIAL_REDIRECT_URI_ALLOWLIST = [callback]
    settings.CORS_ORIGIN_WHITELIST = ["https://alternate.example"]
    assert is_allowed_redirect_uri(callback, provider)
    for other in (
        callback + "/", callback + "?preview=true", callback + " ",
        "https://alternate.example/oauth/reauth-callback",
    ):
        assert not is_allowed_redirect_uri(other, provider)


def test_native_destinations_do_not_depend_on_web_configuration(settings):
    settings.SOCIAL_REDIRECT_URI_ALLOWLIST = []
    desktop = "http://127.0.0.1:52500/" + "a" * 32
    assert is_allowed_redirect_uri(desktop, "google")
    for provider in ZUULI_MOBILE_PKCE_PROVIDERS:
        assert is_allowed_redirect_uri(ZUULI_MOBILE_REDIRECT_URI, provider)
    assert not is_allowed_redirect_uri(ZUULI_MOBILE_REDIRECT_URI, "apple")


@pytest.mark.parametrize("provider", ["google", "github", "x", "apple"])
def test_browser_cookie_is_short_lived_and_host_only(provider):
    response = HttpResponse()
    _set_browser_cookie(response, provider, "fixture-value")
    name = "__Host-apple-oauth" if provider == "apple" else "__Host-social-oauth"
    cookie = response.cookies[name]
    assert cookie["secure"] and cookie["httponly"]
    assert cookie["samesite"] == "Lax"
    assert cookie["domain"] == "" and cookie["path"] == "/"
    assert cookie["max-age"] == STATE_TTL_SECONDS
    stored = {"browser_binding": _code_digest("fixture-value")}
    assert _matches_browser(stored, cookie.value)
    assert not _matches_browser(stored, "")
    assert not _matches_browser(stored, "other-fixture")
    assert not _matches_browser({}, cookie.value)


def test_twitter_v1_callback_uses_the_canonical_site(settings):
    settings.CANONICAL_ORIGIN = "https://site.example/"
    assert twitter_oauth1_callback_url() == "https://site.example/api/twitter/v1/access-token"
