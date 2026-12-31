"""Which WebSocket handshakes the ASGI application passes to a consumer.

These drive ``dj.free2z.asgi.application`` itself, with a real session cookie,
because the rule lives in how that module wires the router and not in either
consumer. The other WebSocket tests call the consumers directly.
"""

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.conf import settings as django_settings
from django.test import Client

from dj.free2z import asgi, dev_settings

SITE = "https://free2z.cash"
BACKEND_ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture(autouse=True)
def in_memory_channel_layer(settings):
    settings.CHANNEL_LAYERS = {
        "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"},
    }


def _router():
    return asgi.application.application_mapping["websocket"]


@pytest.fixture
def deployed_at(monkeypatch):
    """Give the router the origins a deployment with this public URL loads."""

    def use(canonical_origin):
        monkeypatch.setenv("CANONICAL_ORIGIN", canonical_origin)
        monkeypatch.setenv("DBPASS", "fixture-only")
        monkeypatch.delenv("LOCALDEV", raising=False)
        config = runpy.run_module("dj.free2z.prod_settings")
        monkeypatch.setattr(
            _router(), "allowed_origins", config["CSRF_TRUSTED_ORIGINS"],
        )

    return use


def _signed_in_paths_and_cookie(user):
    """Both socket URLs this person may open, and their session cookie."""
    from dj.apps.openai.models import AIModel, Conversation

    conversation = Conversation.objects.create(
        ai_model=AIModel.objects.create(
            model="gpt-test",
            display_name="Test Model",
            system_message="be helpful",
            max_tokens=4096,
            is_ga=True,
        ),
        user=user,
        display_name="chat",
    )
    client = Client()
    client.force_login(user)
    name = django_settings.SESSION_COOKIE_NAME
    cookie = f"{name}={client.cookies[name].value}".encode()
    return ["/ws/profile", f"/ws/conversations/{conversation.id}/"], cookie


async def _connects(path, cookie, origin):
    headers = [(b"cookie", cookie)]
    if origin is not None:
        headers.append((b"origin", origin.encode()))
    communicator = WebsocketCommunicator(asgi.application, path, headers=headers)
    connected, _ = await communicator.connect()
    await communicator.disconnect()
    return connected


def test_the_router_reads_the_sites_trusted_origins():
    assert _router().allowed_origins == django_settings.CSRF_TRUSTED_ORIGINS


def test_a_deployed_process_builds_the_router_with_exactly_its_site():
    """The other tests supply the list; this one loads the module as daphne does."""
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "dj.free2z.prod_settings",
        "CANONICAL_ORIGIN": SITE,
        "DBPASS": "fixture-only",
    }
    env.pop("LOCALDEV", None)
    script = (
        "import json; from dj.free2z import asgi; "
        "router = asgi.application.application_mapping['websocket']; "
        "print(json.dumps(router.allowed_origins))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=BACKEND_ROOT, env=env, capture_output=True, text=True, timeout=300, check=True,
    )
    assert json.loads(result.stdout.splitlines()[-1]) == [
        "https://free2z.cash", "https://free2z.com", "https://free2give.xyz",
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("prefix", ["", "stage.", "test.", "new."])
async def test_a_page_on_the_site_opens_both_sockets(
    creator_factory, deployed_at, prefix,
):
    deployed_at(f"https://{prefix}free2z.cash")
    user = await database_sync_to_async(creator_factory)()
    paths, cookie = await database_sync_to_async(_signed_in_paths_and_cookie)(user)

    for path in paths:
        for domain in ("free2z.cash", "free2z.com", "free2give.xyz"):
            assert await _connects(path, cookie, f"https://{prefix}{domain}")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("origin", [
    pytest.param("https://stage.free2z.cash", id="stage"),
    pytest.param("https://test.free2z.cash", id="test"),
    pytest.param("https://checkout-return.free2z.cash", id="other-subdomain"),
    pytest.param("http://free2z.cash", id="other-scheme"),
    pytest.param("https://free2z.cash:8443", id="other-port"),
    pytest.param("https://free2z.cash.example", id="longer-host"),
    pytest.param("https://example.org", id="another-site"),
    pytest.param("http://localhost:3000", id="local-development"),
    # The native apps never open these sockets; see dj/free2z/asgi.py.
    pytest.param("tauri://localhost", id="native-webview"),
    pytest.param("http://tauri.localhost", id="native-webview-http"),
    pytest.param("null", id="null"),
    pytest.param("", id="empty"),
    pytest.param(None, id="no-header"),
])
async def test_other_origins_are_refused(
    creator_factory, deployed_at, origin,
):
    deployed_at(SITE)
    user = await database_sync_to_async(creator_factory)()
    paths, cookie = await database_sync_to_async(_signed_in_paths_and_cookie)(user)

    for path in paths:
        assert not await _connects(path, cookie, origin)
        # Control: the site's own origin connects.
        assert await _connects(path, cookie, SITE)


@pytest.mark.django_db(transaction=True)
async def test_stage_refuses_a_production_page(creator_factory, deployed_at):
    deployed_at("https://stage.free2z.cash")
    user = await database_sync_to_async(creator_factory)()
    paths, cookie = await database_sync_to_async(_signed_in_paths_and_cookie)(user)

    for path in paths:
        assert not await _connects(path, cookie, SITE)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("trusted, origin", [
    # Django's own port, the documented UI port, and Vite's default port.
    (django_settings.CSRF_TRUSTED_ORIGINS, "http://localhost:8000"),
    (django_settings.CSRF_TRUSTED_ORIGINS, "http://localhost:3000"),
    (django_settings.CSRF_TRUSTED_ORIGINS, "http://localhost:5173"),
    (django_settings.CSRF_TRUSTED_ORIGINS, "http://127.0.0.1:5173"),
    # The local setup in py/free2z/README.md, then build/free2z/compose.yml.
    (dev_settings.CSRF_TRUSTED_ORIGINS, "http://127.0.0.1:8000"),
    (dev_settings.CSRF_TRUSTED_ORIGINS, "http://localhost:3000"),
    (dev_settings.CSRF_TRUSTED_ORIGINS, "http://localhost:5173"),
    (dev_settings.CSRF_TRUSTED_ORIGINS, "http://localhost:8080"),
])
async def test_local_development_pages_open_both_sockets(
    creator_factory, monkeypatch, trusted, origin,
):
    monkeypatch.setattr(_router(), "allowed_origins", trusted)
    user = await database_sync_to_async(creator_factory)()
    paths, cookie = await database_sync_to_async(_signed_in_paths_and_cookie)(user)

    for path in paths:
        assert await _connects(path, cookie, origin)
