"""Functional verification tests with an isolated cache and synthetic data."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from django.core.cache.backends.locmem import LocMemCache
from django.test import override_settings

from dj.apps.g12f import captcha

SUCCESS = {"success": True}
DUPLICATE = {"success": False, "error-codes": ["timeout-or-duplicate"]}
TOKEN = "challenge-fixture"
NAME = "member-fixture"
PASSWORD = "primary-fixture"


def verify(payload, *, token=TOKEN, username=NAME, password=PASSWORD, login=True):
    return captcha.verify_captcha_response(
        payload, token, username=username, password=password, allow_replay=login,
    )


@pytest.fixture
def store(monkeypatch):
    local = LocMemCache("captcha-grant-fixture", {})
    local.clear()
    monkeypatch.setattr(captcha, "cache", local)
    yield local
    local.clear()


@pytest.fixture
def client(monkeypatch):
    # django-redis exposes the strict client behind its cache wrapper.
    backend = Mock(spec=["add", "get", "pttl", "incr"])
    backend.get.return_value = 1
    backend.pttl.return_value = 500
    backend.incr.return_value = 2
    monkeypatch.setattr(captcha, "cache", SimpleNamespace(client=backend))
    return backend


def test_registration_login_and_retries_share_one_budget(store, monkeypatch):
    assert not verify(DUPLICATE)
    assert verify(SUCCESS, username=f" {NAME}", password=f"{PASSWORD} ", login=False)
    assert not verify(DUPLICATE, login=False)

    # A separate worker reads the same grant after registration.
    reader = LocMemCache("captcha-grant-fixture", {})
    monkeypatch.setattr(captcha, "cache", reader)
    for _ in range(captcha.CAPTCHA_GRANT_MAX_USES - 1):
        assert verify(DUPLICATE)
    assert not verify(DUPLICATE)
    assert not verify(SUCCESS)


def test_sign_in_requires_the_same_primary_details_and_environment(store):
    assert verify(SUCCESS)
    assert not verify(DUPLICATE, token="different")
    assert not verify(DUPLICATE, username="different")
    assert not verify(DUPLICATE, password="different")
    with override_settings(CAPTCHA_GRANT_NAMESPACE="other"):
        assert not verify(DUPLICATE)
    with override_settings(SECRET_KEY="another-synthetic-key"):
        assert not verify(DUPLICATE)
    assert verify(DUPLICATE)
    key = captcha._grant_key(TOKEN, NAME, PASSWORD)
    assert all(value not in key for value in (TOKEN, NAME, PASSWORD))
    assert store.get(key) == 2
    store.delete(key)
    assert not verify(DUPLICATE)


@pytest.mark.parametrize("payload", [
    None, [], {}, {"success": False}, {"success": "true"}, {"success": 1},
    {"success": True, "error-codes": None},
    {"success": True, "error-codes": ["timeout-or-duplicate"]},
    {"success": True, "error-codes": ["invalid-input-response"]},
    {"success": True, "challenge_ts": "invalid"},
    {"success": False, "error-codes": "timeout-or-duplicate"},
    {"success": False, "error-codes": ["invalid-input-secret"]},
    {"success": False, "error-codes": ["timeout-or-duplicate", "other"]},
    {"error-codes": ["timeout-or-duplicate"]},
    {**DUPLICATE, "success": 0},
])
def test_invalid_or_conflicting_payload_never_accesses_the_store(client, payload):
    assert not verify(payload)
    assert client.mock_calls == []


def test_challenge_lifetime():
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)

    def ttl(age):
        ts = (now - timedelta(seconds=age)).isoformat().replace("+00:00", "Z")
        return captcha._grant_ttl({"challenge_ts": ts}, now=now)

    assert captcha._grant_ttl({}, now=now) == 120
    assert ttl(-1) == 120
    assert ttl(90) == 30
    assert ttl(119.5) == 1
    assert ttl(120) == 0
    assert ttl(121) == 0


def test_repeated_confirmation_preserves_lifetime_and_budget(client):
    client.add.return_value = False
    assert verify({"success": True, "error-codes": []})
    key = captcha._grant_key(TOKEN, NAME, PASSWORD)
    client.add.assert_called_once_with(key, 1, timeout=120)
    client.incr.assert_called_once_with(key)


def test_increment_decides_concurrent_limit_and_expiry(client):
    client.incr.return_value = captcha.CAPTCHA_GRANT_MAX_USES + 1
    assert not verify(DUPLICATE)
    client.incr.side_effect = ValueError
    assert not verify(DUPLICATE)
    client.incr.reset_mock()
    client.pttl.return_value = 0
    assert not verify(DUPLICATE)
    client.incr.assert_not_called()
    client.add.assert_not_called()


@pytest.mark.parametrize("method,result", [
    ("add", None), ("add", 1),
    ("get", None), ("get", 0), ("get", -1), ("get", True), ("get", "1"),
    ("pttl", None), ("pttl", -1), ("pttl", 120001), ("pttl", True),
    ("incr", None), ("incr", 1), ("incr", True), ("incr", "2"), ("incr", 2.0),
])
def test_invalid_store_state_is_retryable(client, method, result):
    getattr(client, method).return_value = result
    with pytest.raises(captcha.CaptchaUnavailable):
        verify(SUCCESS if method == "add" else DUPLICATE)
    if method != "incr":
        client.incr.assert_not_called()


@pytest.mark.parametrize("operation", ["add", "get", "pttl", "incr"])
def test_store_error_is_sanitized_and_a_new_verification_can_retry(
    client, operation, monkeypatch,
):
    warning = Mock()
    monkeypatch.setattr(captcha.logger, "warning", warning)
    getattr(client, operation).side_effect = RuntimeError(f"{TOKEN} {NAME} {PASSWORD}")
    with pytest.raises(captcha.CaptchaUnavailable) as exc:
        verify(SUCCESS if operation == "add" else DUPLICATE)
    assert str(exc.value) == captcha.CAPTCHA_UNAVAILABLE_MESSAGE
    message, = warning.call_args.args
    assert json.loads(message)["event"] == "captcha_grant_unavailable"
    assert not warning.call_args.kwargs
    assert all(value not in message for value in (TOKEN, NAME, PASSWORD))
    client.add.side_effect = None
    client.add.return_value = True
    assert verify(SUCCESS, token="next-fixture")


@pytest.mark.parametrize("response", [
    SimpleNamespace(json=lambda: SUCCESS),
    SimpleNamespace(status_code=503, json=lambda: SUCCESS),
    SimpleNamespace(status_code=200, json=Mock(side_effect=ValueError(TOKEN))),
    requests.Timeout(TOKEN),
])
def test_provider_interruption_is_sanitized(monkeypatch, response):
    warning = Mock()
    monkeypatch.setattr(captcha.logger, "warning", warning)
    post = Mock(side_effect=[response])
    monkeypatch.setattr(captcha.requests, "post", post)
    with pytest.raises(captcha.CaptchaUnavailable) as exc:
        captcha.siteverify(TOKEN)
    assert str(exc.value) == captcha.CAPTCHA_UNAVAILABLE_MESSAGE
    message, = warning.call_args.args
    assert json.loads(message)["event"] == "captcha_siteverify_unavailable"
    assert TOKEN not in message


def test_both_callers_return_retryable_errors_before_account_processing(
    client, monkeypatch,
):
    from dj.apps.g12f.serializers.creator import (
        CaptchaServiceUnavailable, CreatorLoginSerializer,
    )
    from dj.apps.g12f.views.creator import SignUpView

    post = Mock(side_effect=[
        SimpleNamespace(status_code=200, json=lambda: SUCCESS),
        SimpleNamespace(status_code=200, json=lambda: DUPLICATE),
    ])
    monkeypatch.setattr(captcha.requests, "post", post)
    client.add.side_effect = client.incr.side_effect = OSError
    fields = dict(username=NAME, password=PASSWORD, captcha_result=TOKEN)
    response = SignUpView().create(SimpleNamespace(data=fields.copy()))
    assert response.status_code == 503
    assert response.data == {"error": captcha.CAPTCHA_UNAVAILABLE_MESSAGE}
    with pytest.raises(CaptchaServiceUnavailable) as exc:
        CreatorLoginSerializer().validate({**fields, "otp_token": "fixture"})
    assert exc.value.status_code == 503
    assert str(exc.value.detail) == captcha.CAPTCHA_UNAVAILABLE_MESSAGE
    key = client.add.call_args.args[0]
    client.incr.assert_called_once_with(key)


@pytest.mark.parametrize("changed", [{"username": "other"}, {"password": "other"}])
def test_signup_and_login_share_only_the_same_sign_in(store, monkeypatch, changed):
    from django.core.exceptions import ValidationError
    from rest_framework import serializers

    from dj.apps.g12f.serializers.creator import CreatorLoginSerializer
    from dj.apps.g12f.views.creator import SignUpView

    post = Mock(side_effect=[
        SimpleNamespace(status_code=200, json=lambda: SUCCESS),
        SimpleNamespace(status_code=200, json=lambda: DUPLICATE),
    ])
    monkeypatch.setattr(captcha.requests, "post", post)
    fields = {
        "username": f" {NAME} ", "password": f" {PASSWORD} ",
        "captcha_result": f" {TOKEN} ",
    }
    signup = SignUpView()
    registration = Mock()
    registration.is_valid.side_effect = serializers.ValidationError(
        {"username": ["Already registered."]}
    )
    monkeypatch.setattr(signup, "get_serializer", Mock(return_value=registration))
    with pytest.raises(serializers.ValidationError, match="Already registered"):
        signup.create(SimpleNamespace(data=fields.copy()))

    login = CreatorLoginSerializer()
    normalized = login.to_internal_value(fields)
    assert normalized == dict(username=NAME, password=PASSWORD, captcha_result=TOKEN)
    with pytest.raises(ValidationError, match="Invalid captcha"):
        login.validate({**normalized, **changed})
    assert all(call.kwargs["data"]["response"] == TOKEN for call in post.call_args_list)
    assert verify(DUPLICATE)
