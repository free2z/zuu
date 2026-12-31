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
    monkeypatch.setattr(captcha, "caches", {"default": local})
    yield local
    local.clear()


@pytest.fixture
def client(monkeypatch):
    # django-redis exposes the strict client behind its cache wrapper.
    backend = Mock(spec=["add", "make_key", "get_client"])
    backend.make_key.side_effect = lambda key: f"fixture:1:{key}"
    backend.get_client.return_value.eval.return_value = 2
    monkeypatch.setattr(captcha, "caches", {"default": SimpleNamespace(client=backend)})
    return backend


def test_registration_login_and_retries_share_one_budget(store, monkeypatch):
    assert not verify(DUPLICATE)
    assert verify(SUCCESS, username=f" {NAME}", password=f"{PASSWORD} ", login=False)
    assert not verify(DUPLICATE, login=False)

    # A separate worker reads the same grant after registration.
    reader = LocMemCache("captcha-grant-fixture", {})
    monkeypatch.setattr(captcha, "caches", {"default": reader})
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
    client.get_client.assert_called_once_with(write=True)
    client.get_client.return_value.eval.assert_called_once_with(
        captcha._CONSUME_GRANT, 1, f"fixture:1:{key}", 120000, 10,
    )


def test_local_increment_decides_concurrent_limit_and_expiry(store, monkeypatch):
    assert verify(SUCCESS)
    increment = Mock(side_effect=[captcha.CAPTCHA_GRANT_MAX_USES + 1, ValueError])
    monkeypatch.setattr(store, "incr", increment)
    assert not verify(DUPLICATE)
    assert not verify(DUPLICATE)
    assert increment.call_count == 2


@pytest.mark.parametrize("value", [None, 0, -1, True, "1"])
def test_invalid_local_state_is_retryable(store, value):
    key = captcha._grant_key(TOKEN, NAME, PASSWORD)
    store.set(key, value, timeout=60)
    with pytest.raises(captcha.CaptchaUnavailable):
        verify(DUPLICATE)
    assert store.get(key) == value


def test_redis_missing_expired_or_exhausted_does_not_create_a_grant(client):
    client.get_client.return_value.eval.return_value = 0
    assert not verify(DUPLICATE)
    client.add.assert_not_called()


@pytest.mark.parametrize("result", [None, -1, 1, 11, True, "2", 2.0])
def test_invalid_redis_result_is_retryable(client, result):
    client.get_client.return_value.eval.return_value = result
    with pytest.raises(captcha.CaptchaUnavailable):
        verify(DUPLICATE)
    client.add.assert_not_called()


@pytest.mark.parametrize("result", [None, 1])
def test_ambiguous_write_is_retryable(client, result):
    client.add.return_value = result
    with pytest.raises(captcha.CaptchaUnavailable):
        verify(SUCCESS)
    client.get_client.assert_not_called()


@pytest.mark.parametrize("operation", ["add", "eval"])
def test_store_error_is_sanitized_and_a_new_verification_can_retry(
    client, operation, monkeypatch,
):
    warning = Mock()
    monkeypatch.setattr(captcha.logger, "warning", warning)
    command = client.add if operation == "add" else client.get_client.return_value.eval
    command.side_effect = RuntimeError(f"{TOKEN} {NAME} {PASSWORD}")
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


def _events(caplog):
    return [json.loads(record.getMessage()) for record in caplog.records
            if record.name == captcha.logger.name]


@pytest.mark.parametrize("payload", [
    [], None, "ok",
    {"success": False, "error-codes": ["invalid-input-secret"]},
    {"success": False, "error-codes": ["invalid-input-response", "missing-input-secret"]},
])
def test_an_answer_that_does_not_judge_the_token_is_an_interruption(monkeypatch, caplog, payload):
    monkeypatch.setattr(captcha.requests, "post", Mock(
        return_value=SimpleNamespace(status_code=200, json=lambda: payload)))
    with pytest.raises(captcha.CaptchaUnavailable):
        captcha.siteverify(TOKEN)
    event, = _events(caplog)
    assert event["event"] == "captcha_siteverify_unavailable"


@pytest.mark.parametrize("token", [
    "\ud800", "é", "x" * (captcha.CAPTCHA_TOKEN_MAX_LENGTH + 1), " ", "", None, 7, ["x"],
])
def test_a_malformed_value_is_the_clients_error(monkeypatch, caplog, store, token):
    caplog.set_level("INFO")
    post = Mock()
    monkeypatch.setattr(captcha.requests, "post", post)
    payload = captcha.siteverify(token)
    assert payload is None
    assert verify(payload, token=token) is False
    post.assert_not_called()
    event, = _events(caplog)
    assert (event["event"], event["severity"], event["reason"]) == (
        "captcha_response_rejected", "INFO", "malformed")


def test_a_provider_refusal_is_the_clients_error(monkeypatch, caplog, store):
    caplog.set_level("INFO")
    refusal = {"success": False, "error-codes": ["invalid-input-response", TOKEN]}
    monkeypatch.setattr(captcha.requests, "post", Mock(
        return_value=SimpleNamespace(status_code=200, json=lambda: refusal)))
    assert verify(captcha.siteverify(TOKEN)) is False
    record, = [r for r in caplog.records if r.name == captcha.logger.name]
    assert record.levelname == "INFO"
    event = json.loads(record.getMessage())
    assert event["event"] == "captcha_response_rejected"
    assert event["reason"] == "provider"
    # Only the provider's documented codes are repeated.
    assert event["errors"] == ["invalid-input-response"]
    assert TOKEN not in record.getMessage()


def test_expired_and_used_solves_are_reported_as_rejections(caplog, store):
    caplog.set_level("INFO")
    old = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    assert verify({**SUCCESS, "challenge_ts": old}) is False
    assert verify(DUPLICATE) is False
    assert verify(DUPLICATE, login=False) is False
    assert [(e["event"], e["reason"]) for e in _events(caplog)] == [
        ("captcha_response_rejected", "expired"),
        ("captcha_response_rejected", "used"),
        ("captcha_response_rejected", "provider"),
    ]


@pytest.mark.django_db
def test_sign_up_answers_a_malformed_value_with_a_client_error(client, api_client, caplog, monkeypatch):
    caplog.set_level("INFO")
    monkeypatch.setattr(captcha.requests, "post", Mock(side_effect=UnicodeEncodeError(
        "utf-8", "\ud800", 0, 1, "surrogates not allowed")))
    response = api_client.post(
        "/api/start/",
        data=json.dumps({"username": NAME, "password": PASSWORD, "captcha_result": "\ud800"}),
        content_type="application/json",
    )
    assert response.status_code == 406, response.content
    assert [event["event"] for event in _events(caplog)] == ["captcha_response_rejected"]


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
    client.add.side_effect = client.get_client.return_value.eval.side_effect = OSError
    fields = dict(username=NAME, password=PASSWORD, captcha_result=TOKEN)
    response = SignUpView().create(SimpleNamespace(data=fields.copy()))
    assert response.status_code == 503
    assert response.data == {"error": captcha.CAPTCHA_UNAVAILABLE_MESSAGE}
    with pytest.raises(CaptchaServiceUnavailable) as exc:
        CreatorLoginSerializer().validate({**fields, "otp_token": "fixture"})
    assert exc.value.status_code == 503
    assert str(exc.value.detail) == captcha.CAPTCHA_UNAVAILABLE_MESSAGE
    key = client.add.call_args.args[0]
    client.make_key.assert_called_once_with(key)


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


@override_settings(CAPTCHA_GRANT_NAMESPACE="fixture")
def test_upgrade_requires_a_fresh_verification_for_token_only_grants(store):
    from hashlib import sha256

    old_key = "captcha-grant:fixture:" + sha256(TOKEN.encode()).hexdigest()
    store.set(old_key, 1, timeout=120)
    assert not verify(DUPLICATE)
    assert verify(SUCCESS, login=False)
    assert verify(DUPLICATE)
    assert store.get(old_key) == 1


def test_expired_challenge_cannot_open_a_grant(client):
    expired = datetime.now(timezone.utc) - timedelta(seconds=121)
    assert not verify({**SUCCESS, "challenge_ts": expired.isoformat()})
    assert client.mock_calls == []


def test_expired_continuation_keeps_the_login_validation_error(client, monkeypatch):
    from django.core.exceptions import ValidationError

    from dj.apps.g12f.serializers.creator import CreatorLoginSerializer

    monkeypatch.setattr(
        captcha.requests, "post",
        Mock(return_value=SimpleNamespace(status_code=200, json=lambda: DUPLICATE)),
    )
    client.get_client.return_value.eval.return_value = 0
    with pytest.raises(ValidationError, match="Invalid captcha"):
        CreatorLoginSerializer().validate(
            dict(username=NAME, password=PASSWORD, captcha_result=TOKEN)
        )
    client.add.assert_not_called()
