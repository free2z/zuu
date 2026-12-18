"""RealtimeKit v4 control-plane contract: credentials, documented v4 response
shapes, retirement of the legacy v2 Basic mode, and the failure-log contract
that alerting depends on. Injected transports only; no network.

Response bodies below follow Cloudflare's RealtimeKit API reference
(developers.cloudflare.com/api/resources/realtime_kit/, reviewed 2026-12-14).
"""
import json
import logging
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from django.core.management import call_command
from django.core.management.base import CommandError

from . import client as module
from .client import (
    DyteClient, ProviderAuthError, ProviderNotFoundError,
    ProviderUnavailableError, ProviderInvalidResponse, PROVIDER_FAILURE_EVENT,
    MODE_SELECTED_EVENT, log_auth_mode, operation_for,
)

ROOM = '182bd5e5-6e1a-4fe4-a799-aa6d9a6ab26e'
ORG = '7dba0970-3d0b-45e4-97dc-17029162fcc5'
V2_KEY = 'legacy-org-api-key-value'
V4_TOKEN = 'test-only-api-token'
V4_ROOT = f'https://api.cloudflare.com/client/v4/accounts/{"a" * 32}/realtime/kit/{ROOM}'


def response(status=200, data=None, **body):
    return SimpleNamespace(status_code=status, json=lambda: {
        'success': 200 <= status < 300, 'data': {} if data is None else data,
        **body,
    })


def documented(status, body):
    return SimpleNamespace(status_code=status, json=lambda: body)


def transport(*responses):
    t = Mock()
    t.request.side_effect = responses
    return t


def events(caplog, event=PROVIDER_FAILURE_EVENT):
    out = []
    for record in caplog.records:
        try:
            payload = json.loads(record.getMessage())
        except ValueError:
            continue
        if isinstance(payload, dict) and payload.get('event') == event:
            out.append((record, payload))
    return out


# --------------------------------------------------------------------------- #
# v4 only: the legacy v2 Basic mode is retired
# --------------------------------------------------------------------------- #
def test_client_always_speaks_v4_bearer(settings):
    t = transport(response(data={'id': ROOM}))
    dc = DyteClient(transport=t)
    assert dc.auth_mode == 'v4'
    dc.create_meeting('creator')
    args, kwargs = t.request.call_args
    assert args == ('POST', f'{V4_ROOT}/meetings')
    assert kwargs['headers'] == {'Authorization': f'Bearer {V4_TOKEN}',
                                 'Content-Type': 'application/json'}
    assert kwargs['allow_redirects'] is False


def test_legacy_settings_are_ignored_and_never_sent(settings):
    """Stale DYTE_ORG/DYTE_KEY/RTK_API_MODE values select nothing."""
    settings.RTK_API_MODE = 'v2'
    settings.DYTE_ORG, settings.DYTE_KEY = ORG, V2_KEY
    settings.RTK_API_BASE_URL = 'https://api.realtime.cloudflare.com'
    t = transport(response(data={'id': ROOM}))
    DyteClient(transport=t).create_meeting('creator')
    args, kwargs = t.request.call_args
    assert args[1].startswith('https://api.cloudflare.com/client/v4/')
    assert '/v2/' not in args[1]
    assert kwargs['headers']['Authorization'] == f'Bearer {V4_TOKEN}'


def test_legacy_constructor_arguments_are_gone():
    with pytest.raises(TypeError):
        DyteClient(org=ORG, key=V2_KEY)
    with pytest.raises(TypeError):
        DyteClient(mode='v2')


@pytest.mark.parametrize('missing', ['RTK_ACCOUNT_ID', 'RTK_APP_ID', 'RTK_API_TOKEN'])
def test_missing_v4_value_fails_closed_even_with_legacy_secret(settings, caplog, missing):
    settings.DYTE_ORG, settings.DYTE_KEY = ORG, V2_KEY
    setattr(settings, missing, '')
    t = transport()
    with pytest.raises(ProviderAuthError) as caught:
        DyteClient(transport=t).create_meeting('creator')
    t.request.assert_not_called()
    assert caught.value.status == 0 and caught.value.request_sent is False
    [(record, payload)] = events(caplog)
    assert record.levelno == logging.ERROR
    assert payload['reason'] == 'not_configured' and payload['auth_mode'] == 'v4'


@pytest.mark.parametrize('field,value', [
    ('RTK_ACCOUNT_ID', 'not-hex'), ('RTK_APP_ID', 'bad/app'),
    ('RTK_API_TOKEN', 't\r\nX-Evil: 1')])
def test_malformed_v4_values_fail_closed(settings, field, value):
    setattr(settings, field, value)
    t = transport()
    with pytest.raises(ProviderAuthError):
        DyteClient(transport=t).create_meeting('creator')
    t.request.assert_not_called()


def test_explicit_app_credentials_override_settings():
    t = transport(response(), response())
    DyteClient(transport=t, account_id='b' * 32, app_id=ORG,
               api_token='other').retire_participant(ROOM, ROOM)
    paths = [c.args[1] for c in t.request.call_args_list]
    root = f'https://api.cloudflare.com/client/v4/accounts/{"b" * 32}/realtime/kit/{ORG}/'
    assert paths == [f'{root}meetings/{ROOM}/active-session/kick',
                     f'{root}meetings/{ROOM}/participants/{ROOM}']
    assert t.request.call_args.kwargs['headers']['Authorization'] == 'Bearer other'


def test_mode_is_fixed_at_construction(settings):
    t = transport()
    dc = DyteClient(transport=t)
    dc.account_id = ''
    with pytest.raises(ProviderAuthError):
        dc.create_meeting('creator')
    t.request.assert_not_called()


# --------------------------------------------------------------------------- #
# Documented v4 response shapes
# --------------------------------------------------------------------------- #
def test_documented_create_meeting_201():
    body = {'success': True, 'data': {
        'id': ROOM, 'status': 'ACTIVE', 'title': 'creator',
        'created_at': '2026-12-14T00:00:00.000Z', 'updated_at': '2026-12-14T00:00:00.000Z',
        'record_on_start': False, 'live_stream_on_start': False, 'persist_chat': False,
        'session_keep_alive_time_in_secs': 60}}
    t = transport(documented(201, body))
    assert DyteClient(transport=t).create_meeting('creator').json()['data']['id'] == ROOM


def test_documented_add_participant_201_returns_token_without_logging_it(caplog):
    participant = '0a1b2c3d-0000-4000-8000-000000000001'
    body = {'success': True, 'data': {
        'id': participant, 'token': 'eyJ.participant.token',
        'custom_participant_id': 'host_claim', 'preset_name': 'webinar1',
        'name': 'owner', 'picture': None,
        'created_at': '2026-12-14T00:00:00.000Z', 'updated_at': '2026-12-14T00:00:00.000Z'}}
    t = transport(documented(201, body))
    creator = SimpleNamespace(is_authenticated=True, username='owner', avatar_image=None)
    with caplog.at_level(logging.DEBUG):
        data = DyteClient(transport=t).add_participant(
            creator, ROOM, role='host', custom_participant_id='host_claim',
            cm=SimpleNamespace(creator=creator, creator_id=1)).json()['data']
    assert (data['id'], data['token']) == (participant, 'eyJ.participant.token')
    assert t.request.call_args.args == ('POST', f'{V4_ROOT}/meetings/{ROOM}/participants')
    assert 'eyJ.participant.token' not in caplog.text


def test_documented_active_session_live_count():
    body = {'success': True, 'data': {
        'id': ORG, 'associated_id': ROOM, 'status': 'LIVE', 'type': 'meeting',
        'live_participants': 3, 'max_concurrent_participants': 4,
        'minutes_consumed': 1.5, 'organization_id': ROOM,
        'started_at': '2026-12-14T00:00:00.000Z'}}
    t = transport(documented(200, body))
    assert DyteClient(transport=t).get_participants_count(ROOM) == 3
    assert t.request.call_args.args == ('GET', f'{V4_ROOT}/meetings/{ROOM}/active-session')


def test_documented_active_session_404_is_idle_after_meeting_confirmed(caplog):
    idle = {'success': False, 'error': {
        'code': 404, 'message': f'No active session found for meeting_id {ROOM}'}}
    t = transport(documented(404, idle), response(data={'id': ROOM}))
    assert DyteClient(transport=t).get_participants_count(ROOM) == 0
    assert events(caplog) == []


def test_documented_kick_200():
    kicked = {'success': True, 'data': {'action': 'kick', 'participants': [{'id': ROOM}]}}
    deleted = {'success': True, 'data': {}}
    t = transport(documented(200, kicked), documented(200, deleted))
    assert DyteClient(transport=t).retire_participant(ROOM, ROOM)
    assert t.request.call_args_list[0].kwargs['json'] == {'participant_ids': [ROOM]}


@pytest.mark.parametrize('status,body,error,code', [
    (400, {'success': False, 'error': {'code': 400, 'message': 'Request validation failed',
           'details': [{'code': 'invalid_format', 'field': 'participant_ids',
                        'location': 'body', 'message': 'Invalid GUID'}]}},
     module.ProviderRejectedError, 400),
    (401, {'success': False, 'error': {'code': 401, 'message': 'app not found'}},
     ProviderAuthError, 401),
    (403, {'success': False, 'errors': [{'code': 10000, 'message': 'Authentication error'}]},
     ProviderAuthError, 10000),
    (500, {'success': False, 'error': {'code': 500, 'message': 'Internal Server Error'}},
     ProviderUnavailableError, 500),
])
def test_documented_error_envelopes_are_typed(status, body, error, code, caplog):
    with pytest.raises(error) as caught:
        DyteClient(transport=transport(documented(status, body))).request(
            'POST', f'meetings/{ROOM}/active-session/kick',
            payload={'participant_ids': [ROOM]}, allow_ack=True)
    assert caught.value.provider_code == code and caught.value.provider_envelope is True
    assert 'app not found' not in caplog.text and 'Invalid GUID' not in caplog.text


# --------------------------------------------------------------------------- #
# rtk_provider_request_failed -- the alerting contract
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize('status,level', [(401, logging.ERROR), (403, logging.ERROR),
                                          (400, logging.WARNING), (404, logging.WARNING),
                                          (429, logging.WARNING), (500, logging.WARNING),
                                          (302, logging.WARNING)])
def test_failure_event_schema(caplog, status, level):
    body = SimpleNamespace(status_code=status, json=lambda: {
        'success': False, 'error': {'code': status, 'message': 'secret-prose ' + V2_KEY},
        'errors': [{'code': 10000, 'message': V4_TOKEN}]})
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(module.ProviderError) as caught:
            DyteClient(transport=transport(body)).create_meeting('creator')
    assert caught.value.status == status
    [(record, payload)] = events(caplog)
    assert record.levelno == level
    assert record.name == 'dj.apps.dyte.client'
    assert payload == {
        'severity': logging.getLevelName(level),
        'message': payload['message'],
        'event': 'rtk_provider_request_failed',
        'operation': 'create_meeting',
        'status': status,
        'auth_mode': 'v4',
        'reason': 'http_status',
        'provider_code': status,
    }
    for secret in (V2_KEY, V4_TOKEN, 'secret-prose', ROOM, 'a' * 32):
        assert secret not in caplog.text
    # One physical line of JSON: what GKE promotes to jsonPayload.
    assert '\n' not in record.getMessage()


def test_v4_envelope_provider_code(caplog):
    body = SimpleNamespace(status_code=403, json=lambda: {
        'success': False, 'errors': [{'code': 10000, 'message': 'Authentication error'}]})
    with pytest.raises(ProviderAuthError):
        DyteClient(transport=transport(body)).create_meeting('creator')
    [(_, payload)] = events(caplog)
    assert payload['provider_code'] == 10000


@pytest.mark.parametrize('code', ['401', True, None, {'x': 1}, 'eyJ.secret.sig'])
def test_non_integer_provider_code_is_omitted(caplog, code):
    body = SimpleNamespace(status_code=401, json=lambda: {'error': {'code': code}})
    with pytest.raises(ProviderAuthError):
        DyteClient(transport=transport(body)).create_meeting('creator')
    [(_, payload)] = events(caplog)
    assert 'provider_code' not in payload


def test_non_json_error_body_still_reports(caplog):
    body = SimpleNamespace(status_code=502, json=Mock(side_effect=ValueError('<html>')))
    with pytest.raises(ProviderUnavailableError):
        DyteClient(transport=transport(body)).create_meeting('creator')
    [(record, payload)] = events(caplog)
    assert payload['status'] == 502 and record.levelno == logging.WARNING
    assert 'provider_code' not in payload


def test_transport_error_reports_status_zero(caplog):
    with pytest.raises(ProviderUnavailableError):
        DyteClient(transport=transport(requests.ConnectTimeout(V4_TOKEN))).add_participant(
            SimpleNamespace(is_authenticated=True, username='u', avatar_image=None), ROOM,
            role='viewer', cm=SimpleNamespace(creator_id=1, creator=SimpleNamespace(username='o')))
    [(record, payload)] = events(caplog)
    assert (payload['operation'], payload['status'], payload['reason']) == (
        'add_participant', 0, 'transport')
    assert record.levelno == logging.WARNING
    assert V4_TOKEN not in caplog.text


def test_invalid_2xx_envelope_reports_its_status(caplog):
    body = SimpleNamespace(status_code=200, json=lambda: {'success': True, 'data': {'id': 'x'}})
    with pytest.raises(ProviderInvalidResponse):
        DyteClient(transport=transport(body)).create_meeting('creator')
    [(_, payload)] = events(caplog)
    assert (payload['operation'], payload['status'], payload['reason']) == (
        'create_meeting', 200, 'invalid_response')


def test_expected_idle_404_is_not_a_failure_event(caplog):
    t = transport(response(404), response(data={'id': ROOM}))
    assert DyteClient(transport=t).get_participants_count(ROOM) == 0
    assert events(caplog) == []


def test_confirmation_404_after_idle_404_is_reported(caplog):
    t = transport(response(404), response(404))
    with pytest.raises(ProviderNotFoundError):
        DyteClient(transport=t).get_participants_count(ROOM)
    [(_, payload)] = events(caplog)
    assert (payload['operation'], payload['status']) == ('get_meeting', 404)


def test_webhook_key_failure_is_reported(caplog):
    t = Mock()
    t.get.return_value = SimpleNamespace(status_code=503, json=lambda: {})
    with pytest.raises(ProviderUnavailableError):
        DyteClient(transport=t).webhook_public_key()
    [(_, payload)] = events(caplog)
    assert (payload['operation'], payload['status']) == ('webhook_keys', 503)


@pytest.mark.parametrize('method,path,operation', [
    ('POST', 'meetings', 'create_meeting'),
    ('GET', 'meetings', 'list_meetings'),
    ('GET', f'meetings/{ROOM}', 'get_meeting'),
    ('GET', f'meetings/{ROOM}/active-session', 'active_session'),
    ('POST', f'meetings/{ROOM}/active-session/kick', 'kick_participants'),
    ('POST', f'meetings/{ROOM}/participants', 'add_participant'),
    ('GET', f'meetings/{ROOM}/participants', 'list_participants'),
    ('DELETE', f'meetings/{ROOM}/participants/{ROOM}', 'delete_participant'),
    ('POST', 'recordings', 'start_recording'),
    ('GET', f'recordings/active-recording/{ROOM}', 'active_recording'),
    ('GET', f'recordings/{ROOM}', 'get_recording'),
    ('PUT', f'recordings/{ROOM}', 'update_recording'),
    ('GET', 'presets', 'list_presets'),
    ('GET', f'presets/{ROOM}', 'get_preset'),
    ('PATCH', f'meetings/{ROOM}', 'update_meeting'),
    ('GET', f'sessions/{ROOM}/participants/{ROOM}', 'get_session_participant'),
    ('GET', 'sessions', 'other'),
])
def test_operation_vocabulary(method, path, operation):
    assert operation_for(method, path) == operation


# --------------------------------------------------------------------------- #
# Startup line and the credential-check command
# --------------------------------------------------------------------------- #
def test_startup_line_has_no_secret_values(settings, caplog):
    report = log_auth_mode()
    assert report == {'auth_mode': 'v4', 'v4_keys_present': True,
                      'keys_present': True}
    [(record, payload)] = events(caplog, MODE_SELECTED_EVENT)
    assert record.levelno == logging.INFO and payload['severity'] == 'INFO'
    for secret in (V4_TOKEN, ROOM, 'a' * 32):
        assert secret not in caplog.text


def test_startup_line_warns_when_v4_values_missing(settings, caplog):
    settings.RTK_API_TOKEN = ''
    settings.DYTE_ORG, settings.DYTE_KEY = ORG, V2_KEY
    assert log_auth_mode()['keys_present'] is False
    [(record, payload)] = events(caplog, MODE_SELECTED_EVENT)
    assert record.levelno == logging.WARNING and payload['severity'] == 'WARNING'


def _run_check(monkeypatch, responses, *args):
    t = transport(*responses)
    monkeypatch.setattr(module, '_SESSION', t)
    out = StringIO()
    code = 0
    try:
        call_command('rtk_check_credentials', *args, stdout=out)
    except SystemExit as exc:
        code = exc.code
    return code, json.loads(out.getvalue()), t


def test_check_credentials_success_v4(monkeypatch):
    code, report, t = _run_check(monkeypatch, [response(data=[])])
    assert code == 0
    assert report['ok'] is True and report['status'] == 200
    assert report['auth_mode'] == 'v4' and report['operation'] == 'list_meetings'
    args, kwargs = t.request.call_args
    assert args[0] == 'GET' and args[1].endswith(f'/realtime/kit/{ROOM}/meetings')
    assert kwargs['params'] == {'page_no': 1, 'per_page': 1}
    assert kwargs['json'] is None


def test_check_credentials_401_exits_nonzero_without_secrets(monkeypatch, caplog):
    code, report, t = _run_check(monkeypatch, [SimpleNamespace(
        status_code=403, json=lambda: {'success': False, 'errors': [
            {'code': 10000, 'message': f'Authentication error {V4_TOKEN}'}]})])
    assert code == 1
    assert report['ok'] is False and report['status'] == 403
    assert report['auth_mode'] == 'v4' and report['provider_code'] == 10000
    assert report['error'] == 'ProviderAuthError'
    assert t.request.call_args.args[1] == f'{V4_ROOT}/meetings'
    assert V4_TOKEN not in json.dumps(report) and V4_TOKEN not in caplog.text


@pytest.mark.parametrize('mode', ['auto', 'v4'])
def test_check_credentials_mode_flag_is_a_compat_alias_for_v4(monkeypatch, mode):
    code, report, t = _run_check(monkeypatch, [response(data=[])], '--mode', mode)
    assert code == 0 and report['auth_mode'] == 'v4'
    assert report['requested_mode'] == mode
    assert t.request.call_args.args[1].startswith('https://api.cloudflare.com/client/v4/')


def test_check_credentials_rejects_retired_v2_mode(monkeypatch):
    with pytest.raises(CommandError):
        _run_check(monkeypatch, [], '--mode', 'v2')


# --------------------------------------------------------------------------- #
# Review follow-ups: ambiguity of 408, recording-control classification
# --------------------------------------------------------------------------- #
def test_http_408_is_ambiguous_not_a_refusal(caplog):
    body = SimpleNamespace(status_code=408, json=lambda: {})
    with pytest.raises(ProviderUnavailableError) as caught:
        DyteClient(transport=transport(body)).create_meeting('creator')
    assert caught.value.status == 408


@pytest.mark.parametrize('status', [401, 403])
def test_recording_credential_refusal_is_a_definite_rejection(status):
    from django.core.cache import cache
    from . import recording_control as rc
    cache.delete(rc.PROVIDER_CIRCUIT)
    body = SimpleNamespace(status_code=status, json=lambda: {'success': False})
    t = transport(body)
    original = module._SESSION
    module._SESSION = t
    try:
        with pytest.raises(rc.ProviderRejected):
            rc.provider('POST', 'recordings', payload={'meeting_id': ROOM})
    finally:
        module._SESSION = original
    assert not cache.get(rc.PROVIDER_CIRCUIT)


def test_recording_408_keeps_start_outcome_ambiguous():
    from django.core.cache import cache
    from . import recording_control as rc
    cache.delete(rc.PROVIDER_CIRCUIT)
    t = transport(SimpleNamespace(status_code=408, json=lambda: {}))
    original = module._SESSION
    module._SESSION = t
    try:
        with pytest.raises(rc.ProviderUnavailable) as caught:
            rc.provider('POST', 'recordings', payload={'meeting_id': ROOM})
    finally:
        module._SESSION = original
    assert not isinstance(caught.value, rc.ProviderRejected)
    assert cache.get(rc.PROVIDER_CIRCUIT)
    cache.delete(rc.PROVIDER_CIRCUIT)


def test_idle_recording_confirmation_uses_short_deadline_and_circuit():
    from django.core.cache import cache
    from . import recording_control as rc
    cache.delete(rc.PROVIDER_CIRCUIT)
    idle = lambda: response(404, error={  # noqa: E731
        'code': 404, 'message': f'No active recording for meeting {ROOM}'})
    t = transport(idle(), response(data={'id': ROOM}))
    original = module._SESSION
    module._SESSION = t
    try:
        assert rc.provider('GET', f'recordings/active-recording/{ROOM}',
                           allow_empty=True) is None
        assert [c.kwargs['timeout'] for c in t.request.call_args_list] == [
            rc.PROVIDER_TIMEOUT, rc.PROVIDER_TIMEOUT]
        t.request.side_effect = [idle(), requests.ReadTimeout('x')]
        with pytest.raises(rc.ProviderUnavailable):
            rc.provider('GET', f'recordings/active-recording/{ROOM}', allow_empty=True)
        assert cache.get(rc.PROVIDER_CIRCUIT)
    finally:
        module._SESSION = original
        cache.delete(rc.PROVIDER_CIRCUIT)


@pytest.mark.parametrize('json_body,envelope,code', [
    (lambda: {'success': False, 'error': {'code': 404}}, True, 404),
    (lambda: {'success': False, 'errors': []}, True, None),
    (Mock(side_effect=ValueError('<html>404</html>')), False, None),
    (lambda: ['not', 'an', 'object'], False, None),
])
def test_error_records_whether_the_provider_answered_an_envelope(json_body, envelope, code):
    body = SimpleNamespace(status_code=404, json=json_body)
    with pytest.raises(ProviderNotFoundError) as caught:
        DyteClient(transport=transport(body)).create_meeting('creator')
    assert caught.value.provider_envelope is envelope
    assert caught.value.provider_code == code


@pytest.mark.parametrize('body,idle', [
    ({'success': False, 'error': {'code': 404, 'message': f'No active recording for meeting {ROOM}'}}, True),
    ({'success': False, 'error': {'code': 404, 'message': f'No active session found for meeting id: {ROOM}'}}, True),
    ({'success': False, 'errors': [{'code': 7003, 'message': 'No active recording'}]}, True),
    ({'success': False, 'error': {'code': 404, 'message': 'Not found'}}, False),
    ({'success': False, 'error': {'code': 404}}, False),
])
def test_idle_answer_is_derived_without_keeping_the_message(body, idle, caplog):
    with pytest.raises(ProviderNotFoundError) as caught:
        DyteClient(transport=transport(SimpleNamespace(
            status_code=404, json=lambda: body))).create_meeting('creator')
    assert caught.value.provider_idle is idle
    assert 'No active' not in repr(vars(caught.value)) + caplog.text


@pytest.mark.parametrize('rid,kept', [(ROOM, ROOM), ('room_1-a', 'room_1-a'),
                                      ('x' * 129, None), ('bad id!', None), (17, None)])
def test_failed_response_keeps_only_a_validated_resource_id(rid, kept, caplog):
    body = {'success': False, 'error': {'code': 422},
            'data': {'id': rid, 'token': V4_TOKEN}}
    with pytest.raises(module.ProviderRejectedError) as caught:
        DyteClient(transport=transport(SimpleNamespace(
            status_code=422, json=lambda: body))).create_meeting('creator')
    assert caught.value.provider_resource_id == kept
    assert V4_TOKEN not in repr(vars(caught.value)) + caplog.text


def test_unusable_2xx_participant_keeps_its_id_but_not_its_token(caplog):
    body = {'success': True, 'data': {'id': ROOM, 'token': ''}}
    with pytest.raises(ProviderInvalidResponse) as caught:
        DyteClient(transport=transport(SimpleNamespace(status_code=201, json=lambda: body))).add_participant(
            SimpleNamespace(is_authenticated=True, username='u', avatar_image=None), ROOM,
            role='host', cm=SimpleNamespace(creator_id=1, creator=SimpleNamespace(username='u')))
    assert caught.value.provider_resource_id == ROOM
    assert caught.value.provider_envelope is True and caught.value.status == 201
