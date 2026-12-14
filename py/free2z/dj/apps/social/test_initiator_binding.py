"""#380: a social OAuth transaction completes only under its initiator.

``GET /api/auth/social/{provider}/start`` records who started the
transaction -- the account (or anonymous), its ownership epoch, and a digest
of the exact Knox token or Django session -- and the completion
``POST /api/auth/social/{provider}/`` refuses, before the provider code
exchange and before any identity/session/token write, unless the completing
request is that same principal. Apple had this check alone; these tests pin
it for every provider and for both the direct (web/desktop) and the ZUULI
mobile relay flows.

Only the provider code exchange (the network boundary) is mocked.
"""
from types import SimpleNamespace

import pytest
from django.db.models import F
from knox.models import AuthToken
from rest_framework.test import APIClient

from dj.apps.g12f.models import Creator
from dj.apps.identity.auth_context import AMR_PASSWORD, record_login
from dj.apps.ktauth.credentials import issue_bearer_token
from dj.apps.social import state as state_store
from dj.apps.social.clients import pkce_challenge
from dj.apps.social.models import SocialIdentity

REDIRECT_URI = "http://localhost:3000/auth/callback"
MOBILE_REDIRECT_URI = "cash.free2z.zuuli://oauth/callback"
MOBILE_PROVIDER_REDIRECT_URI = "https://free2z.cash/api/auth/social/mobile/callback"
MOBILE_VERIFIER = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG"
MOBILE_CHALLENGE = pkce_challenge(MOBILE_VERIFIER)
UID = "provider-uid-380"
CHANGED = {"detail": "The sign-in session changed. Start again."}

# Apple shares the same check; its browser-cookie/CSRF flow is exercised in
# test_apple.py (``test_browser_state_and_actor_binding_before_exchange``).
PROVIDERS = ("google", "x", "github")
MOBILE_PROVIDERS = ("google", "x")


@pytest.fixture
def providers(settings):
    for prefix in ("GOOGLE", "TWITTER", "GITHUB"):
        setattr(settings, f"{prefix}_CLIENT_ID", f"test-{prefix.lower()}-id")
        setattr(settings, f"{prefix}_CLIENT_SECRET", f"test-{prefix.lower()}-secret")
    settings.ZUULI_MOBILE_OAUTH_PROVIDER_REDIRECT_URI = MOBILE_PROVIDER_REDIRECT_URI
    settings.ZUULI_SOCIAL_AUTH_ENABLED = True
    return settings


@pytest.fixture
def exchange(mocker):
    return mocker.patch(
        "dj.apps.social.views.exchange_identity",
        return_value={"uid": UID, "handle": "someone@example.com", "avatar_url": ""},
    )


def _start(client, provider, redirect_uri=REDIRECT_URI, challenge=None):
    params = {"redirect_uri": redirect_uri}
    if challenge is not None:
        params["code_challenge"] = challenge
    response = client.get(f"/api/auth/social/{provider}/start", params)
    assert response.status_code == 200, response.content
    return response.data


def _complete(client, provider, state, redirect_uri=REDIRECT_URI, verifier=None):
    body = {"code": "auth-code", "state": state, "redirect_uri": redirect_uri}
    if verifier is not None:
        body["code_verifier"] = verifier
    return client.post(f"/api/auth/social/{provider}/", body, format="json")


def _session_client(user, recent_login):
    """A browser signed in as ``user`` with a recent session AuthContext."""
    client = APIClient()
    recent_login(client, user)
    return client


def _token_client(user):
    """A Knox bearer client for ``user`` with a recent token AuthContext."""
    instance, raw = issue_bearer_token(user, user.kt_account_epoch)
    record_login(
        SimpleNamespace(session=None), user, methods=[AMR_PASSWORD], token=instance,
    )
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {raw}")
    return client


def _assert_refused_without_side_effects(response, exchange, tokens_before):
    assert response.status_code == 400, response.content
    assert response.json() == CHANGED
    exchange.assert_not_called()
    assert not SocialIdentity.objects.filter(provider_uid=UID).exists()
    assert AuthToken.objects.count() == tokens_before


# --------------------------------------------------------------------------- #
# Happy paths: same principal at both ends, every provider
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
@pytest.mark.parametrize("provider", PROVIDERS)
def test_session_association_completes_for_its_initiator(
    provider, providers, exchange, creator_factory, recent_login,
):
    user = creator_factory()
    client = _session_client(user, recent_login)
    attempt = _start(client, provider)
    response = _complete(client, provider, attempt["state"])
    assert response.status_code == 200, response.content
    assert response.data["linked"] is True
    assert SocialIdentity.objects.get(provider_uid=UID).creator_id == user.pk


@pytest.mark.django_db
@pytest.mark.parametrize("provider", PROVIDERS)
def test_token_association_completes_for_the_same_token(
    provider, providers, exchange, creator_factory,
):
    user = creator_factory()
    client = _token_client(user)
    attempt = _start(client, provider)
    response = _complete(client, provider, attempt["state"])
    assert response.status_code == 200, response.content
    assert response.data["linked"] is True
    assert SocialIdentity.objects.get(provider_uid=UID).creator_id == user.pk


@pytest.mark.django_db
@pytest.mark.parametrize("provider", PROVIDERS)
def test_anonymous_login_completes_anonymously(provider, providers, exchange):
    client = APIClient()
    attempt = _start(client, provider)
    response = _complete(client, provider, attempt["state"])
    assert response.status_code == 200, response.content
    assert response.data["created"] is True


# --------------------------------------------------------------------------- #
# Fail closed: a different principal at completion
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
@pytest.mark.parametrize("provider", PROVIDERS)
def test_started_as_a_cannot_finish_as_b(
    provider, providers, exchange, creator_factory, recent_login,
):
    a, b = creator_factory(), creator_factory()
    client_a = _session_client(a, recent_login)
    client_b = _session_client(b, recent_login)
    attempt = _start(client_a, provider)
    tokens = AuthToken.objects.count()

    response = _complete(client_b, provider, attempt["state"])
    _assert_refused_without_side_effects(response, exchange, tokens)

    # The refused completion consumed the direct state: A cannot reuse it
    # either, so a transaction is never left half-bound.
    again = _complete(client_a, provider, attempt["state"])
    assert again.status_code == 400, again.content
    exchange.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("provider", PROVIDERS)
def test_started_as_a_cannot_finish_as_b_with_tokens(
    provider, providers, exchange, creator_factory,
):
    a, b = creator_factory(), creator_factory()
    attempt = _start(_token_client(a), provider)
    client_b = _token_client(b)
    tokens = AuthToken.objects.count()
    response = _complete(client_b, provider, attempt["state"])
    _assert_refused_without_side_effects(response, exchange, tokens)


@pytest.mark.django_db
@pytest.mark.parametrize("provider", PROVIDERS)
def test_anonymous_start_cannot_be_completed_into_an_account(
    provider, providers, exchange, creator_factory, recent_login,
):
    victim = creator_factory()
    attempt = _start(APIClient(), provider)
    client = _session_client(victim, recent_login)
    tokens = AuthToken.objects.count()
    response = _complete(client, provider, attempt["state"])
    _assert_refused_without_side_effects(response, exchange, tokens)


@pytest.mark.django_db
@pytest.mark.parametrize("provider", PROVIDERS)
def test_authenticated_start_cannot_finish_anonymously(
    provider, providers, exchange, creator_factory, recent_login,
):
    user = creator_factory()
    attempt = _start(_session_client(user, recent_login), provider)
    creators = Creator.objects.count()
    tokens = AuthToken.objects.count()
    response = _complete(APIClient(), provider, attempt["state"])
    _assert_refused_without_side_effects(response, exchange, tokens)
    assert Creator.objects.count() == creators


@pytest.mark.django_db
@pytest.mark.parametrize("provider", PROVIDERS)
def test_same_account_on_a_new_token_is_refused(
    provider, providers, exchange, creator_factory,
):
    """Logout/re-login (or any token swap) between start and callback."""
    user = creator_factory()
    attempt = _start(_token_client(user), provider)
    relogged = _token_client(user)
    tokens = AuthToken.objects.count()
    response = _complete(relogged, provider, attempt["state"])
    _assert_refused_without_side_effects(response, exchange, tokens)


@pytest.mark.django_db
@pytest.mark.parametrize("provider", PROVIDERS)
def test_same_account_on_a_new_session_is_refused(
    provider, providers, exchange, creator_factory, recent_login,
):
    user = creator_factory()
    client = _session_client(user, recent_login)
    attempt = _start(client, provider)
    recent_login(client, user)  # a fresh login cycles the session key
    tokens = AuthToken.objects.count()
    response = _complete(client, provider, attempt["state"])
    _assert_refused_without_side_effects(response, exchange, tokens)


@pytest.mark.django_db
@pytest.mark.parametrize("provider", PROVIDERS)
def test_epoch_rotation_between_start_and_completion_is_refused(
    provider, providers, exchange, creator_factory,
):
    user = creator_factory()
    client = APIClient()
    client.force_authenticate(user=user)
    attempt = _start(client, provider)

    Creator.objects.filter(pk=user.pk).update(
        kt_account_epoch=F("kt_account_epoch") + 1,
    )
    client.force_authenticate(user=Creator.objects.get(pk=user.pk))
    tokens = AuthToken.objects.count()
    response = _complete(client, provider, attempt["state"])
    _assert_refused_without_side_effects(response, exchange, tokens)


@pytest.mark.django_db
@pytest.mark.parametrize("provider", PROVIDERS)
def test_successful_association_cannot_be_replayed(
    provider, providers, exchange, creator_factory, recent_login,
):
    user = creator_factory()
    client = _session_client(user, recent_login)
    attempt = _start(client, provider)
    assert _complete(client, provider, attempt["state"]).status_code == 200
    replay = _complete(client, provider, attempt["state"])
    assert replay.status_code == 400, replay.content
    assert exchange.call_count == 1


@pytest.mark.django_db
def test_state_without_an_initiator_binding_is_refused(
    providers, exchange, creator_factory, recent_login,
):
    """State written by a pre-#380 pod carries no binding: fail closed."""
    client = _session_client(creator_factory(), recent_login)
    state = "legacy-state-0123456789abcdef"
    state_store.store_state(state, {
        "flow": "direct",
        "browser_binding": "",
        "verifier": "v" * 43,
        "redirect_uri": REDIRECT_URI,
        "provider": "google",
    })
    tokens = AuthToken.objects.count()
    response = _complete(client, "google", state)
    _assert_refused_without_side_effects(response, exchange, tokens)


# --------------------------------------------------------------------------- #
# ZUULI mobile relay: the binding survives the anonymous relay hop
# --------------------------------------------------------------------------- #
def _mobile_round_trip(client, provider):
    attempt = _start(
        client, provider, redirect_uri=MOBILE_REDIRECT_URI, challenge=MOBILE_CHALLENGE,
    )
    relay = APIClient().get(
        "/api/auth/social/mobile/callback",
        {"state": attempt["authorization_state"], "code": "auth-code"},
    )
    assert relay.status_code == 302, relay.content
    return attempt["state"]


@pytest.mark.django_db
@pytest.mark.parametrize("provider", MOBILE_PROVIDERS)
def test_mobile_anonymous_login_still_completes(provider, providers, exchange):
    client = APIClient()
    state = _mobile_round_trip(client, provider)
    response = _complete(
        client, provider, state, redirect_uri=MOBILE_REDIRECT_URI,
        verifier=MOBILE_VERIFIER,
    )
    assert response.status_code == 200, response.content


@pytest.mark.django_db
@pytest.mark.parametrize("provider", MOBILE_PROVIDERS)
def test_mobile_anonymous_start_cannot_be_completed_into_an_account(
    provider, providers, exchange, creator_factory,
):
    state = _mobile_round_trip(APIClient(), provider)
    victim = _token_client(creator_factory())
    tokens = AuthToken.objects.count()
    response = _complete(
        victim, provider, state, redirect_uri=MOBILE_REDIRECT_URI,
        verifier=MOBILE_VERIFIER,
    )
    _assert_refused_without_side_effects(response, exchange, tokens)


@pytest.mark.django_db
@pytest.mark.parametrize("provider", MOBILE_PROVIDERS)
def test_mobile_started_as_a_cannot_finish_as_b_or_anonymously(
    provider, providers, exchange, creator_factory,
):
    a = creator_factory()
    client_a = _token_client(a)
    state = _mobile_round_trip(client_a, provider)
    client_b = _token_client(creator_factory())
    tokens = AuthToken.objects.count()

    for wrong in (client_b, APIClient()):
        response = _complete(
            wrong, provider, state, redirect_uri=MOBILE_REDIRECT_URI,
            verifier=MOBILE_VERIFIER,
        )
        _assert_refused_without_side_effects(response, exchange, tokens)

    # A refused mobile completion does not burn the app's transaction (a
    # competing handler cannot DoS it), and it still completes only for A,
    # exactly once.
    ok = _complete(
        client_a, provider, state, redirect_uri=MOBILE_REDIRECT_URI,
        verifier=MOBILE_VERIFIER,
    )
    assert ok.status_code == 200, ok.content
    assert SocialIdentity.objects.get(provider_uid=UID).creator_id == a.pk
    replay = _complete(
        client_a, provider, state, redirect_uri=MOBILE_REDIRECT_URI,
        verifier=MOBILE_VERIFIER,
    )
    assert replay.status_code == 400, replay.content
    assert exchange.call_count == 1
