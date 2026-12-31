"""How the public live views read participant counts.

* Discovery and the public list read every room's count in one cache round
  trip, so a slow cache costs one wait however many rooms are live.
* The per-creator live status and the single-room read answer from what the
  provider just said, whether or not the cache could store it. An unknown count
  is ``None``; a confirmed zero is "not live".

The caches here are doubles. None of them talks to a server except the loopback
socket at the end, which accepts connections and never answers.
"""
import socket
import threading
import time
import uuid
from datetime import timedelta

import pytest
import requests
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django_redis.cache import RedisCache

from dj.apps.dyte import client as provider
from dj.apps.dyte.client import (
    PARTICIPANT_COUNT_SNAPSHOT_TTL, DyteClient, _count_generation,
    _count_snapshot_key,
)
from dj.apps.dyte.models import CreatorMeeting
from dj.apps.dyte.recording_control import publish_public_recording


def _room(creator, meeting_id, **kwargs):
    return CreatorMeeting.objects.create(**{
        'creator': creator, 'meeting_id': meeting_id,
        'meeting_type': 'broadcast', 'is_public': True, 'live_now': True,
        'last_seen_at': timezone.now() - timedelta(seconds=5), **kwargs,
    })


def _snapshot(meeting_id, count, *, session=None, age=1):
    return {
        'version': 1, 'count': count, 'room_id': meeting_id,
        'provider_session_id': str(session) if session else None,
        'observed_at': (timezone.now() - timedelta(seconds=age)).isoformat(),
    }


class _RecordingCache:
    """Holds values and records each round trip as (operation, key count)."""

    def __init__(self, values=None):
        self.values = values or {}
        self.trips = []

    def get(self, key, default=None):
        self.trips.append(('get', 1))
        return self.values.get(key, default)

    def get_many(self, keys):
        self.trips.append(('get_many', len(keys)))
        return {key: self.values[key] for key in keys if key in self.values}


class _DeadCache:
    """A shared cache that is down, in either way a Redis alias reports it.

    With ``swallow`` the ordinary calls return their defaults, as django-redis
    does under IGNORE_EXCEPTIONS. The scripts run on the raw connection, so
    those raise in both. ``delay`` makes every call wait before it fails.
    """

    def __init__(self, *, swallow, delay=0):
        self.swallow = swallow
        self.delay = delay
        self.trips = []
        self.client = self

    def _fail(self, operation, answer=None):
        self.trips.append(operation)
        time.sleep(self.delay)
        if self.swallow:
            return answer
        raise TimeoutError('cache unavailable')

    def get_client(self, write=True):
        return self

    def make_key(self, key):
        return key

    def eval(self, *args):
        self.trips.append('eval')
        raise TimeoutError('cache unavailable')

    def get(self, key, default=None):
        return self._fail('get', default)

    def get_many(self, keys):
        return self._fail('get_many', {})

    def set(self, key, value, timeout=None):
        return self._fail('set')

    def delete(self, key):
        return self._fail('delete')


@pytest.fixture(params=[False, True], ids=['raises', 'swallows'])
def dead_cache(request, mocker):
    cache = _DeadCache(swallow=request.param)
    mocker.patch('dj.apps.dyte.client.cache', cache)
    mocker.patch('dj.apps.dyte.recording_control.cache', cache)
    return cache


def _provider(mocker, answer):
    """Replace the provider's count answer; an exception is a failed probe."""
    return mocker.patch.object(
        DyteClient, 'get_participants_count', side_effect=answer)


def _live_status(api_client, creator):
    response = api_client.get(
        reverse('live_meeting_status', args=[creator.username]))
    assert response.status_code == 200
    return response.json()


# --- discovery and the public list -------------------------------------------

@pytest.mark.django_db
def test_discovery_reads_every_count_in_one_round_trip(
    api_client, creator_factory, mocker,
):
    now = timezone.now()
    session = uuid.uuid4()
    creators = [creator_factory() for _ in range(6)]
    for index, creator in enumerate(creators):
        for offset, meeting_type in enumerate(
                ('broadcast', 'ppv', 'subscribers-only')):
            _room(creator, f'{meeting_type}-{index}', meeting_type=meeting_type,
                  provider_session_id=session,
                  last_seen_at=now - timedelta(seconds=index * 3 + offset))
    cached = {
        # Known: a positive count and a confirmed zero.
        'broadcast-0': _snapshot('broadcast-0', 7, session=session),
        'broadcast-1': _snapshot('broadcast-1', 0, session=session),
        # Unknown: another session, too old, and another room's value.
        'broadcast-2': _snapshot('broadcast-2', 5, session=uuid.uuid4()),
        'broadcast-3': _snapshot(
            'broadcast-3', 5, session=session,
            age=PARTICIPANT_COUNT_SNAPSHOT_TTL + 1),
        'broadcast-4': _snapshot('ppv-4', 5, session=session),
    }
    cache = _RecordingCache({
        _count_snapshot_key(room): value for room, value in cached.items()})
    mocker.patch('dj.apps.dyte.client.cache', cache)

    response = api_client.get(reverse('public-meeting-discovery'))

    assert response.status_code == 200
    assert cache.trips == [('get_many', 18)]
    rows = response.json()['results']
    assert [(row['username'], row['meeting_type']) for row in rows] == [
        (creator.username, meeting_type) for creator in creators
        for meeting_type in ('broadcast', 'ppv', 'subscribers-only')
    ]
    known = {
        (row['username'], row['meeting_type']):
            (row['participant_count'], row['participant_count_as_of'])
        for row in rows if row['participant_count'] is not None
    }
    assert known == {
        (creators[0].username, 'broadcast'):
            (7, cached['broadcast-0']['observed_at']),
        (creators[1].username, 'broadcast'):
            (0, cached['broadcast-1']['observed_at']),
    }
    assert all(row['participant_count_as_of'] is None
               for row in rows if row['participant_count'] is None)


@pytest.mark.django_db
def test_discovery_without_live_rooms_does_not_read_the_cache(api_client, mocker):
    cache = _RecordingCache()
    mocker.patch('dj.apps.dyte.client.cache', cache)

    response = api_client.get(reverse('public-meeting-discovery'))

    assert response.json()['results'] == []
    assert cache.trips == []


@pytest.mark.django_db
def test_public_list_reads_a_whole_page_of_counts_in_one_round_trip(
    api_client, creator_factory, mocker,
):
    now = timezone.now()
    for index in range(20):
        _room(creator_factory(), f'listed-{index}',
              created_at=now - timedelta(seconds=index))
    cache = _RecordingCache({
        _count_snapshot_key('listed-3'): _snapshot('listed-3', 4)})
    mocker.patch('dj.apps.dyte.client.cache', cache)

    response = api_client.get(reverse('public-meeting-list'), {'page_size': 15})

    assert response.status_code == 200
    assert cache.trips == [('get_many', 15)]
    payload = response.json()
    assert payload['count'] == 20 and payload['next']
    assert [row['meeting_id'] for row in payload['results']] == [
        f'listed-{index}' for index in range(15)]
    assert {row['meeting_id']: row['participant_count']
            for row in payload['results'] if row['participant_count'] is not None
            } == {'listed-3': 4}


@pytest.mark.django_db
@pytest.mark.parametrize('swallow', [False, True], ids=['raises', 'swallows'])
@pytest.mark.parametrize('route', [
    'public-meeting-discovery', 'public-meeting-list'])
def test_a_slow_cache_costs_a_live_listing_one_wait(
    api_client, creator_factory, mocker, route, swallow,
):
    for index in range(10):
        _room(creator_factory(), f'slow-{index}')
    cache = _DeadCache(swallow=swallow, delay=0.05)
    mocker.patch('dj.apps.dyte.client.cache', cache)

    response = api_client.get(reverse(route))

    assert response.status_code == 200
    assert cache.trips == ['get_many']
    rows = response.json()['results']
    assert len(rows) == 10
    assert all(row['participant_count'] is None
               and row['participant_count_as_of'] is None for row in rows)


def test_batch_read_waits_for_one_redis_timeout(monkeypatch):
    """The deployed client library, against a server that never answers."""
    server = socket.create_server(('127.0.0.1', 0))
    monkeypatch.setattr(provider, 'cache', RedisCache(
        f'redis://127.0.0.1:{server.getsockname()[1]}/0', {'OPTIONS': {
            'IGNORE_EXCEPTIONS': True,
            'SOCKET_CONNECT_TIMEOUT': 0.5, 'SOCKET_TIMEOUT': 0.5,
        }}))
    rooms = [(f'silent-{index}', None) for index in range(36)]
    try:
        started = time.monotonic()
        snapshots = DyteClient().get_cached_participant_snapshots(rooms)
        waited = time.monotonic() - started
    finally:
        provider.cache.close()
        server.close()

    assert snapshots == {room: None for room, _session in rooms}
    # 36 separate reads would take 18 seconds.
    assert 0.4 < waited < 5


# --- per-creator live status --------------------------------------------------

@pytest.mark.django_db
def test_live_status_keeps_a_positive_count_the_cache_cannot_store(
    api_client, creator_factory, mocker, dead_cache,
):
    creator = creator_factory()
    session = uuid.uuid4()
    _room(creator, 'positive', provider_session_id=session,
          last_seen_at=timezone.now() - timedelta(hours=1))
    probe = _provider(mocker, [3])
    before = timezone.now()

    row = _live_status(api_client, creator)['broadcast']

    probe.assert_called_once_with('positive')
    assert row['participants'] == 3
    assert before <= parse_datetime(row['participant_count_as_of']) <= timezone.now()
    assert row['session_id'] == str(session)
    # An unreadable recording flag is left out, not turned into an error.
    assert row.get('recording', False) is False
    assert ('recording' in row) is dead_cache.swallow
    assert 'last_seen_at' not in row and 'provider_session_id' not in row


@pytest.mark.django_db
def test_live_status_treats_an_uncached_zero_as_not_live(
    api_client, creator_factory, mocker, dead_cache,
):
    creator = creator_factory()
    _room(creator, 'empty')
    _provider(mocker, [0])

    assert _live_status(api_client, creator) == {}


@pytest.mark.django_db
def test_live_status_reports_a_failed_probe_as_unknown(
    api_client, creator_factory, mocker, dead_cache,
):
    """Nobody observed a count: neither a number nor "not live" is true."""
    creator = creator_factory()
    _room(creator, 'unknown')
    _provider(mocker, requests.Timeout('provider unavailable'))

    row = _live_status(api_client, creator)['broadcast']

    assert row['participants'] is None
    assert row['participant_count_as_of'] is None


@pytest.mark.django_db
@pytest.mark.parametrize('last_seen', [None, 'expired'])
def test_live_status_drops_an_unknown_room_without_recent_presence(
    api_client, creator_factory, mocker, last_seen,
):
    creator = creator_factory()
    _room(creator, 'long-unseen', last_seen_at=last_seen and (
        timezone.now() - timedelta(
            seconds=settings.DYTE_LIVE_LAST_SEEN_TTL_SECONDS + 1)))
    _provider(mocker, requests.Timeout('provider unavailable'))

    assert _live_status(api_client, creator) == {}


@pytest.mark.django_db
def test_live_status_judges_each_room_separately(
    api_client, creator_factory, mocker, dead_cache,
):
    creator = creator_factory()
    for meeting_type in ('broadcast', 'ppv', 'subscribers-only'):
        _room(creator, meeting_type, meeting_type=meeting_type)
    answers = {'broadcast': 2, 'ppv': 0}

    def probe(meeting_id):
        if meeting_id not in answers:
            raise requests.Timeout('provider unavailable')
        return answers[meeting_id]

    mocker.patch.object(DyteClient, 'get_participants_count', side_effect=probe)

    status = _live_status(api_client, creator)

    assert {kind: row['participants'] for kind, row in status.items()} == {
        'broadcast': 2, 'subscribers-only': None}


@pytest.mark.django_db
def test_live_status_keeps_the_recording_flag_of_an_unknown_count(
    api_client, creator_factory, mocker,
):
    creator = creator_factory()
    _room(creator, 'recorded-unknown')
    publish_public_recording('recorded-unknown', 'RECORDING')
    _provider(mocker, requests.Timeout('provider unavailable'))

    row = _live_status(api_client, creator)['broadcast']

    assert row['participants'] is None
    assert row['recording'] is True


@pytest.mark.django_db
def test_live_status_keeps_an_observation_another_probe_superseded(
    api_client, creator_factory, mocker,
):
    """A newer probe owns the cache entry, not this response."""
    creator = creator_factory()
    _room(creator, 'superseded')

    def probe(meeting_id):
        _count_generation(meeting_id)
        return 6

    mocker.patch.object(DyteClient, 'get_participants_count', side_effect=probe)

    assert _live_status(api_client, creator)['broadcast']['participants'] == 6
    assert DyteClient().get_cached_participant_snapshot('superseded') is None


@pytest.mark.django_db
def test_live_status_does_not_give_a_new_session_the_old_sessions_count(
    api_client, creator_factory, mocker, dead_cache,
):
    creator = creator_factory()
    room = _room(creator, 'rotated', provider_session_id=uuid.uuid4())
    successor = uuid.uuid4()

    def probe(_meeting_id):
        CreatorMeeting.objects.filter(pk=room.pk).update(
            provider_session_id=successor)
        return 9

    mocker.patch.object(DyteClient, 'get_participants_count', side_effect=probe)

    row = _live_status(api_client, creator)['broadcast']

    assert row['session_id'] == str(successor)
    assert row['participants'] is None


@pytest.mark.django_db
@pytest.mark.parametrize('change', [{'live_now': False}, {'is_public': False}])
def test_live_status_leaves_out_a_room_that_closed_during_the_probe(
    api_client, creator_factory, mocker, dead_cache, change,
):
    creator = creator_factory()
    room = _room(creator, 'closed')

    def probe(_meeting_id):
        CreatorMeeting.objects.filter(pk=room.pk).update(**change)
        return 9

    mocker.patch.object(DyteClient, 'get_participants_count', side_effect=probe)

    assert _live_status(api_client, creator) == {}


@pytest.mark.django_db
def test_live_status_of_an_offline_creator_is_one_query(
    api_client, creator_factory, mocker,
):
    creator = creator_factory()
    probe = _provider(mocker, AssertionError('nothing to probe'))

    with CaptureQueriesContext(connection) as queries:
        assert _live_status(api_client, creator) == {}

    assert len(queries) == 1
    probe.assert_not_called()


@pytest.mark.django_db
def test_live_status_reads_the_rooms_again_only_after_a_probe(
    api_client, creator_factory, mocker,
):
    creator = creator_factory()
    room = f'requeried-{uuid.uuid4()}'
    _room(creator, room)
    probe = _provider(mocker, [4])

    with CaptureQueriesContext(connection) as probed:
        first = _live_status(api_client, creator)
    with CaptureQueriesContext(connection) as cached:
        second = _live_status(api_client, creator)

    assert first == second and first['broadcast']['participants'] == 4
    probe.assert_called_once_with(room)
    assert (len(probed), len(cached)) == (2, 1)


# --- one room -----------------------------------------------------------------

@pytest.mark.django_db
@pytest.mark.parametrize('answer,status_code,body', [
    ([3], 200, 3),
    ([0], 404, 'Not Live'),
    (requests.Timeout('provider unavailable'), 200,
     {'participants': None, 'participant_count_as_of': None}),
], ids=['positive', 'zero', 'unknown'])
def test_room_read_answers_from_the_observation_without_a_cache(
    api_client, creator_factory, mocker, dead_cache, answer, status_code, body,
):
    creator = creator_factory(tuzis=1000)
    _room(creator, 'single')
    _provider(mocker, answer)

    response = api_client.get(f'/api/dyte/{creator.username}/broadcast')

    assert response.status_code == status_code
    assert response.json() == body


def test_a_waiting_reader_reuses_the_snapshot_the_first_one_stored(mocker):
    """The in-process lock still turns two misses into one probe."""
    entered, release = threading.Event(), threading.Event()
    calls = []

    def probe(meeting_id):
        calls.append(meeting_id)
        entered.set()
        assert release.wait(5)
        return 2

    mocker.patch.object(DyteClient, 'get_participants_count', side_effect=probe)
    results = []

    def read():
        results.append(DyteClient().observe_participants('shared-miss', 'session'))

    threads = [threading.Thread(target=read, daemon=True) for _ in range(2)]
    threads[0].start()
    assert entered.wait(5)
    threads[1].start()
    release.set()
    for thread in threads:
        thread.join(timeout=5)
    assert calls == ['shared-miss']
    assert len(results) == 2 and results[0] == results[1]
    assert results[0]['provider_session_id'] == 'session'
