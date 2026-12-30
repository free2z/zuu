"""The shared caches' stored format and their connection settings.

The Redis tests run against ``REDIS_HOST`` (CI and any local Redis), through the
same client, serializer and version that ``prod_settings.CACHES`` names.
"""

import importlib
import json
import logging
import os
import pickle
import secrets
import ssl
import sys
from unittest import mock

import pytest
from django.core.cache import caches
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from dj.free2z import cache_values
from dj.free2z.cache_values import (
    CACHE_FORMAT_VERSION,
    CACHE_VALUE_REJECTED_EVENT,
    CacheValueRejected,
    JSONValueSerializer,
)

REDIS_HOST = os.environ.get("REDIS_HOST")
REDIS_PORT = os.environ.get("REDIS_PORT", "6379")
needs_redis = pytest.mark.skipif(not REDIS_HOST, reason="REDIS_HOST not set")

CA_PEM = """-----BEGIN CERTIFICATE-----
MIIBiTCCAS+gAwIBAgIUQ0FfUExBQ0VIT0xERVI=
-----END CERTIFICATE-----
"""

# One value of each shape the application caches, named for its writer.
CACHED_VALUES = {
    "throttle history": [1786898399.25, 1786898398.0],
    "attempt counter": 7,
    "health marker": True,
    "recording flag": False,
    "sweep cursor": 90210,
    "oauth state": json.dumps({"provider": "x", "verifier": "a" * 43}),
    "payment reference": "pi_3QwErTyUiOpAsDfGhJkLzXcV",
    "digits that are text": "0012",
    "query embedding": "AACAPwAAAEA=",
    "language detection": ["zh-Hant", "high"],
    "recording status": {"recording": {"id": "r1", "status": "RECORDING"}},
    "idle recording status": {"recording": None},
    "participant snapshot": {
        "version": 1, "count": 3, "observed_at": "2026-12-29T00:00:00+00:00",
        "room_id": "room", "provider_session_id": None,
    },
    "smoke result": {
        "commit": "0" * 40, "queues": ["billing", "default"], "attempt_id": 12,
        "status": "passed", "ok": True, "missing": [],
    },
    "text outside ASCII": "\u00e9\u4e2d\U0001f600",
}


def _production_settings(**environment):
    """Import the real ``prod_settings`` under ``environment``, then drop it."""
    names = ("dj.free2z.prod_settings", "dj.free2z.channel_layer_config")
    with mock.patch.dict(
        os.environ, {"DBPASS": os.environ.get("DBPASS", "test"), **environment},
    ):
        os.environ.pop("LOCALDEV", None)
        saved = {name: sys.modules.pop(name, None) for name in names}
        try:
            return importlib.import_module("dj.free2z.prod_settings")
        finally:
            for name, module in saved.items():
                sys.modules.pop(name, None)
                if module is not None:
                    sys.modules[name] = module
                    parent, _, child = name.rpartition(".")
                    setattr(sys.modules[parent], child, module)


@pytest.fixture
def shared():
    """The deployed ``default`` alias, on a private key prefix of a real Redis."""
    production = _production_settings(
        CHANNEL_REDIS_HOST=REDIS_HOST, CHANNEL_REDIS_PORT=REDIS_PORT,
    )
    prefix = f"cache-values-{os.getpid()}-{secrets.token_hex(4)}"
    alias = {**production.CACHES["default"], "KEY_PREFIX": prefix}
    with override_settings(CACHES={"default": alias}):
        cache = caches["default"]
        yield cache
        raw = cache.client.get_client(write=True)
        keys = list(raw.scan_iter(match=f"{prefix}:*"))
        if keys:
            raw.delete(*keys)


# ------------------------------------------------------------------- format


@pytest.mark.parametrize("value", CACHED_VALUES.values(), ids=CACHED_VALUES)
def test_serializer_round_trips_each_cached_shape(value):
    codec = JSONValueSerializer(options={})
    restored = codec.loads(codec.dumps(value))
    assert restored == value and type(restored) is type(value)


@pytest.mark.parametrize("value", [b"bytes", {1, 2}, object(), 1j])
def test_serializer_refuses_other_types_when_writing(value):
    with pytest.raises(TypeError):
        JSONValueSerializer(options={}).dumps(value)


UNREADABLE = {
    "earlier format": pickle.dumps({"a": [1.5]}),
    "earlier format, text protocol": pickle.dumps("text", protocol=0),
    "truncated": b'{"recording": {"id": "r1"',
    "altered": b'{"recording"; null}',
    "not text": b"\xff\xfe\x00",
    "empty": b"",
    "nested past the parser limit": b"[" * 200_000,
}


@pytest.mark.parametrize("stored", UNREADABLE.values(), ids=UNREADABLE)
def test_serializer_rejects_anything_else_without_quoting_it(stored):
    with pytest.raises(CacheValueRejected) as caught:
        JSONValueSerializer(options={}).loads(stored)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    assert str(caught.value) == "a cached value is not in the expected format"


# --------------------------------------------------------------- real client


@needs_redis
@pytest.mark.parametrize("value", CACHED_VALUES.values(), ids=CACHED_VALUES)
def test_shared_cache_round_trips_each_cached_shape(shared, value):
    shared.set("key", value, 60)
    restored = shared.get("key")
    assert restored == value and type(restored) is type(value)


@needs_redis
@pytest.mark.parametrize("stored", UNREADABLE.values(), ids=UNREADABLE)
def test_unreadable_stored_value_is_a_miss(shared, stored, caplog):
    raw = shared.client.get_client(write=True)
    raw.set(shared.make_key("bad"), stored)
    shared.set("good", ["kept"], 60)

    with caplog.at_level(logging.WARNING, logger=cache_values.__name__):
        assert shared.get("bad") is None
        assert shared.get("bad", "fallback") == "fallback"
        assert shared.get_many(["bad", "good"]) == {"good": ["kept"]}
        with pytest.raises(ValueError):
            shared.incr("bad")

    records = [r for r in caplog.records if r.name == cache_values.__name__]
    assert records
    for record in records:
        line = json.loads(record.getMessage())
        assert set(line) == {"severity", "message", "event"}
        assert line["event"] == CACHE_VALUE_REJECTED_EVENT
        assert record.exc_info is None

    # A miss can be replaced like any other.
    shared.set("bad", {"now": "readable"}, 60)
    assert shared.get("bad") == {"now": "readable"}


@needs_redis
def test_reading_never_runs_the_earlier_decoder(shared, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("a stored value reached pickle")

    raw = shared.client.get_client(write=True)
    raw.set(shared.make_key("old"), UNREADABLE["earlier format"])
    monkeypatch.setattr(pickle, "loads", refuse)
    monkeypatch.setattr(pickle, "Unpickler", refuse)
    assert shared.get("old") is None


@needs_redis
def test_neither_release_sees_the_other_ones_values(shared):
    """The version in the key is what keeps a rolling deploy apart."""
    earlier = {
        **shared._params,
        "VERSION": 1,
        "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient"},
    }
    before = type(shared)(shared._server, earlier)

    before.set("shared-name", {"from": "earlier"}, 60)
    assert shared.get("shared-name") is None
    shared.set("shared-name", {"from": "current"}, 60)
    assert before.get("shared-name") == {"from": "earlier"}
    assert shared.get("shared-name") == {"from": "current"}


@needs_redis
def test_counters_stay_atomic_redis_integers(shared):
    assert shared.add("count", 1, 60) is True
    assert shared.add("count", 1, 60) is False
    assert shared.incr("count") == 2
    assert shared.decr("count") == 1
    raw = shared.client.get_client(write=True)
    assert raw.get(shared.make_key("count")) == b"1"
    with pytest.raises(ValueError):
        shared.incr("absent")


@needs_redis
def test_callers_that_use_the_raw_client_read_their_own_values(shared):
    """These encode or decode around a script instead of through ``get``."""
    from dj.apps.dyte import client as dyte
    from dj.apps.search.drf_filters import (
        cached_query_embedding,
        store_query_embedding,
    )
    from dj.apps.social.state import pop_state, store_state

    store_query_embedding("privacy", [0.5, -1.25, 3.0])
    assert cached_query_embedding("privacy") == [0.5, -1.25, 3.0]

    store_state("state-1", {"provider": "x", "mobile": False})
    assert pop_state("state-1") == {"provider": "x", "mobile": False}
    assert pop_state("state-1") is None

    shared.client.get_client(write=True).set(
        shared.make_key("socialstate:state-2"), UNREADABLE["earlier format"],
    )
    assert pop_state("state-2") is None

    generation = dyte._count_generation("room")
    dyte._write_count_if_current("room", generation, 3, {"version": 1, "count": 3})
    assert shared.get(dyte._count_snapshot_key("room")) == {"version": 1, "count": 3}
    assert shared.get(dyte._count_cache_keys("room")[0]) == 3


# ----------------------------------------------------------------- settings


def test_every_deployed_alias_uses_the_json_format():
    production = _production_settings()
    assert set(production.CACHES) == {
        "default", "stripe_checkout_admission", "auth_throttle",
    }
    for alias in production.CACHES.values():
        assert alias["VERSION"] == CACHE_FORMAT_VERSION > 1
        assert alias["OPTIONS"]["SERIALIZER"] == (
            "dj.free2z.cache_values.JSONValueSerializer"
        )
        assert alias["OPTIONS"]["CLIENT_CLASS"] == (
            "dj.free2z.cache_values.JSONCacheClient"
        )


def _connections(production):
    """One unopened connection from each alias, and one from the channel layer."""
    from channels_redis.utils import create_pool
    from django_redis.cache import RedisCache
    from django_redis.pool import ConnectionFactory

    with mock.patch.object(ConnectionFactory, "_pools", {}):
        for alias in production.CACHES.values():
            params = {k: v for k, v in alias.items() if k not in ("BACKEND", "LOCATION")}
            client = RedisCache(alias["LOCATION"], params).client.get_client()
            yield client.connection_pool.make_connection()
    (host,) = production.CHANNEL_LAYERS["default"]["CONFIG"]["hosts"]
    yield create_pool(host).make_connection()


@pytest.mark.parametrize("blank", [{}, {
    "CHANNEL_REDIS_PASSWORD": "", "CHANNEL_REDIS_TLS": "", "CHANNEL_REDIS_TLS_CA": "",
}])
def test_password_and_tls_are_off_unless_configured(blank):
    production = _production_settings(CHANNEL_REDIS_HOST="cache.test", **blank)
    connections = list(_connections(production))
    assert len(connections) == 4
    for connection in connections:
        assert connection.host == "cache.test"
        assert connection.password is None
        assert "SSL" not in type(connection).__name__


def test_password_without_tls():
    production = _production_settings(CHANNEL_REDIS_PASSWORD="p@ss:w/rd")
    for connection in _connections(production):
        assert connection.password == "p@ss:w/rd"
        assert "SSL" not in type(connection).__name__


def test_tls_verifies_the_chain_and_the_server_name(monkeypatch):
    monkeypatch.setattr(ssl, "create_default_context", mock.Mock())
    production = _production_settings(
        CHANNEL_REDIS_HOST="10.0.0.9", CHANNEL_REDIS_PORT="6378",
        CHANNEL_REDIS_PASSWORD="pw", CHANNEL_REDIS_TLS="true",
        CHANNEL_REDIS_TLS_CA=CA_PEM,
    )
    connections = list(_connections(production))
    assert len(connections) == 4
    for connection in connections:
        assert type(connection).__name__ == "SSLConnection"
        assert (connection.host, connection.port) == ("10.0.0.9", 6378)
        assert connection.password == "pw"
        assert connection.cert_reqs == ssl.CERT_REQUIRED
        assert connection.check_hostname is True
        assert connection.ca_data == CA_PEM


@pytest.mark.parametrize("environment", [
    {"CHANNEL_REDIS_TLS": "yes"},
    {"CHANNEL_REDIS_TLS": "true", "CHANNEL_REDIS_TLS_CA": "not a certificate"},
    {"CHANNEL_REDIS_TLS": "true", "CHANNEL_REDIS_TLS_CA": CA_PEM},
])
def test_unusable_tls_settings_stop_the_process(environment):
    with pytest.raises(ImproperlyConfigured):
        _production_settings(**environment)
