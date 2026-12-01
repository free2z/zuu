import multiprocessing
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest
import requests
from django.core.cache import cache
from dj.apps.dyte.client import (
    DyteClient, _count_cache_keys, _count_generation, _write_count_if_current,
    _count_snapshot_key, PARTICIPANT_COUNT_TTL,
    PARTICIPANT_COUNT_SNAPSHOT_TTL,
)
from dj.apps.dyte.models import PRIVATE, CreatorMeeting


class _ProcessSharedCache:
    """Small atomic cache surface backed by state shared across processes."""

    def __init__(self, values, lock):
        self.values = values
        self.lock = lock
        self.client = self

    def get_client(self, write=True):
        return self

    def make_key(self, key):
        return key


    def eval(self, script, key_count, *args):
        with self.lock:
            if key_count == 3:
                generation_key, current_key, snapshot_key, token, *_ = args
                generation = self.values.get(generation_key, 0) + 1
                self.values[generation_key] = generation
                self.values[current_key] = f"{generation}:{token}"
                self.values.pop(snapshot_key, None)
                return generation
            current_key, recent_key, stale_key, snapshot_key, generation, count, *rest = args
            if self.values.get(current_key) != generation:
                return 0
            self.values[recent_key] = int(count)
            self.values[stale_key] = int(count)
            if len(rest) >= 2 and rest[-2]:
                import json
                self.values[snapshot_key] = json.loads(rest[-2])
            else:
                self.values.pop(snapshot_key, None)
            return 1

    def get(self, key, default=None):
        with self.lock:
            return self.values.get(key, default)

    def add(self, key, value, timeout=None):
        with self.lock:
            if key in self.values:
                return False
            self.values[key] = value
            return True

    def incr(self, key, delta=1):
        with self.lock:
            value = self.values[key] + delta
            self.values[key] = value
            return value

    def touch(self, key, timeout=None):
        with self.lock:
            return key in self.values

    def set(self, key, value, timeout=None):
        with self.lock:
            self.values[key] = value
            return True

    def delete(self, key):
        with self.lock:
            return self.values.pop(key, None) is not None

@pytest.mark.django_db
def test_successful_host_alone_observation_writes_timestamped_snapshot(mocker):
    room = "snapshot-host-alone"
    session = uuid.uuid4()
    cache.delete(_count_snapshot_key(room))
    mocker.patch.object(DyteClient, "get_participants_count", return_value=1)

    assert DyteClient().get_cached_participants_count(room, session) == 1
    snapshot = DyteClient().get_cached_participant_snapshot(room, session)
    assert snapshot["count"] == 1
    assert snapshot["provider_session_id"] == str(session)
    assert snapshot["room_id"] == room
    assert timezone.datetime.fromisoformat(snapshot["observed_at"]).tzinfo


@pytest.mark.django_db
def test_snapshot_reader_rejects_legacy_malformed_expired_future_and_other_session(mocker):
    from django.utils import timezone

    room = "snapshot-invalid"
    key = _count_snapshot_key(room)
    session = uuid.uuid4()
    cache.set(_count_cache_keys(room)[0], 1, PARTICIPANT_COUNT_TTL)
    cache.delete(key)
    client = DyteClient()
    assert client.get_cached_participant_snapshot(room, session) is None
    now = timezone.now()
    base = {"version": 1, "count": 1, "room_id": room,
            "provider_session_id": str(session), "observed_at": now.isoformat()}
    for value in ("legacy", {**base, "observed_at": "bad"},
                  {**base, "observed_at": (now - timezone.timedelta(seconds=PARTICIPANT_COUNT_SNAPSHOT_TTL + 1)).isoformat()},
                  {**base, "observed_at": (now + timezone.timedelta(seconds=1)).isoformat()},
                  {**base, "provider_session_id": str(uuid.uuid4())}):
        cache.set(key, value, PARTICIPANT_COUNT_TTL)
        assert client.get_cached_participant_snapshot(room, session) is None


@pytest.mark.django_db
def test_provider_failure_does_not_refresh_snapshot(mocker):
    room = "snapshot-failed-observation"
    session = uuid.uuid4()
    key = _count_snapshot_key(room)
    old = {"version": 1, "count": 1, "room_id": room,
           "provider_session_id": str(session),
           "observed_at": "2026-01-01T00:00:00+00:00"}
    cache.set(key, old, PARTICIPANT_COUNT_TTL)
    cache.delete(_count_cache_keys(room)[0])
    mocker.patch.object(DyteClient, "get_participants_count", side_effect=requests.Timeout())
    with pytest.raises(requests.Timeout):
        DyteClient().get_cached_participants_count(room, session)
    # Beginning a replacement probe invalidates the prior public snapshot;
    # the later failed observation cannot republish the stale integer.
    assert cache.get(key) is None
    assert DyteClient().get_cached_participant_snapshot(room, session) is None


from django.utils import timezone



def _run_count_probe_worker(shared_cache, first_started, release_first,
                            result_queue, result):
    import dj.apps.dyte.client as client_module

    client_module.cache = shared_cache
    client = DyteClient()

    def probe(_meeting_id):
        if result == 1:
            first_started.set()
            if not release_first.wait(5):
                raise TimeoutError("newer worker did not release the older probe")
        return result

    client.get_participants_count = probe
    result_queue.put(client.get_cached_participants_count("cross-worker-count-order"))


@pytest.mark.django_db
def test_participant_count_is_cached_and_survives_a_probe_failure(mocker):
    meeting_id = "cached-participant-count"
    recent_key, stale_key = _count_cache_keys(meeting_id)
    cache.delete_many([recent_key, stale_key])
    probe = mocker.patch.object(
        DyteClient, "get_participants_count", return_value=4,
    )
    client = DyteClient()

    assert client.get_cached_participants_count(meeting_id) == 4
    assert client.get_cached_participants_count(meeting_id) == 4
    probe.assert_called_once_with(meeting_id)

    cache.delete(recent_key)
    probe.side_effect = requests.Timeout("provider timeout")
    assert client.get_cached_participants_count(meeting_id) == 4


@pytest.mark.django_db
def test_participant_count_cache_backend_errors_do_not_break_probe(mocker):
    meeting_id = "cache-backend-down"
    probe = mocker.patch.object(
        DyteClient, "get_participants_count", return_value=0,
    )
    mocker.patch("dj.apps.dyte.client.cache.get", side_effect=RuntimeError("cache down"))
    mocker.patch("dj.apps.dyte.client.cache.set", side_effect=RuntimeError("cache down"))

    assert DyteClient().get_cached_participants_count(meeting_id) == 0
    probe.assert_called_once_with(meeting_id)


@pytest.mark.django_db
def test_concurrent_participant_count_misses_are_coalesced(mocker):
    meeting_id = "coalesced-count"
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def probe(_meeting_id):
        calls.append(_meeting_id)
        entered.set()
        assert release.wait(2)
        return 2

    mocker.patch.object(DyteClient, "get_participants_count", side_effect=probe)
    client = DyteClient()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.get_cached_participants_count, meeting_id)
        assert entered.wait(2)
        second = pool.submit(client.get_cached_participants_count, meeting_id)
        release.set()
        assert [first.result(), second.result()] == [2, 2]
    assert calls == [meeting_id]


def _reap_count_probe_process(proc):
    """Terminate and join one worker before the manager context closes.

    ``Manager.__exit__`` waits on its server with no deadline while a live
    child still holds a proxy. The joins in the test do not cover that wait.
    Signal the child pid directly so a worker that has left this process
    group cannot keep the server, or the CI process-group kill, waiting.
    Never raises: a cleanup error must not replace a failed count assertion.
    """
    if proc.pid is None:
        return
    for stop in (proc.terminate, proc.kill):
        try:
            alive = proc.is_alive()
        except Exception:
            alive = True
        if not alive:
            return
        try:
            stop()
        except Exception:
            pass
        try:
            proc.join(timeout=3)
        except Exception:
            continue


@pytest.mark.django_db
def test_older_probe_from_another_worker_cannot_overwrite_shared_cache():
    meeting_id = "cross-worker-count-order"
    recent_key, stale_key = _count_cache_keys(meeting_id)
    context = multiprocessing.get_context("fork")
    with context.Manager() as manager:
        shared_backend = _ProcessSharedCache(
            manager.dict(), manager.RLock(),
        )
        first_entered = manager.Event()
        release_first = manager.Event()
        result_queue = manager.Queue()
        older = context.Process(
            target=_run_count_probe_worker,
            args=(shared_backend, first_entered, release_first, result_queue, 1),
        )
        newer = context.Process(
            target=_run_count_probe_worker,
            args=(shared_backend, first_entered, release_first, result_queue, 9),
        )
        try:
            older.start()
            assert first_entered.wait(3)
            newer.start()
            assert result_queue.get(timeout=5) == 9
            release_first.set()
            assert result_queue.get(timeout=5) == 1
            older.join(timeout=3)
            newer.join(timeout=3)
            assert older.exitcode == 0
            assert newer.exitcode == 0

            assert shared_backend.get(recent_key) == 9
            assert shared_backend.get(stale_key) == 9
            assert shared_backend.get(_count_snapshot_key(meeting_id))["count"] == 9
        finally:
            _reap_count_probe_process(older)
            _reap_count_probe_process(newer)


def test_expired_writer_token_cannot_partially_update_count_snapshots(mocker):
    meeting_id = "atomic-count-fence"
    recent_key, stale_key = _count_cache_keys(meeting_id)
    shared = _ProcessSharedCache({}, threading.RLock())
    mocker.patch("dj.apps.dyte.client.cache", shared)

    old_generation = _count_generation(meeting_id)
    current_generation = _count_generation(meeting_id)
    _write_count_if_current(meeting_id, current_generation, 11)
    # Simulate the old lock lease's former failure mode: its token is no
    # longer current after a successor has entered, so both values stay put.
    _write_count_if_current(meeting_id, old_generation, 2)

    assert shared.get(recent_key) == 11
    assert shared.get(stale_key) == 11
    assert shared.get(_count_snapshot_key(meeting_id)) is None


def test_new_generation_invalidates_snapshot_before_late_old_writer(mocker):
    meeting_id = "pre-invalidation-snapshot"
    shared = _ProcessSharedCache({}, threading.RLock())
    mocker.patch("dj.apps.dyte.client.cache", shared)
    old = _count_generation(meeting_id)
    snapshot = {"version": 1, "count": 1, "observed_at": "old",
                "room_id": meeting_id, "provider_session_id": "old-session"}
    _write_count_if_current(meeting_id, old, 1, snapshot)
    assert shared.get(_count_snapshot_key(meeting_id)) == snapshot

    _count_generation(meeting_id)  # invalidates current snapshot atomically
    _write_count_if_current(meeting_id, old, 1, snapshot)
    assert shared.get(_count_snapshot_key(meeting_id)) is None


@pytest.mark.django_db
@pytest.mark.parametrize("failure", ["http", "transport", "missing-token"])
def test_public_viewer_provider_failures_are_retryable_503(
    api_client, creator_factory, mocker, failure,
):
    host = creator_factory(username=f"provider-host-{failure}")
    CreatorMeeting.objects.create(
        creator=host, meeting_id=f"provider-room-{failure}",
        meeting_type="broadcast", is_public=True, live_now=True,
    )
    if failure == "transport":
        mocker.patch(
            "dj.apps.dyte.views.DyteClient.add_participant",
            side_effect=requests.ConnectionError("unavailable"),
        )
    else:
        response = Mock()
        response.status_code = 503 if failure == "http" else 200
        response.json.return_value = (
            {"error": {"code": 503}} if failure == "http" else {"data": {}}
        )
        mocker.patch(
            "dj.apps.dyte.views.DyteClient.add_participant",
            return_value=response,
        )

    result = api_client.post(
        f"/api/dyte/{host.username}/broadcast", {}, format="json",
    )

    assert result.status_code == 503
    assert result["Retry-After"] == "5"


@pytest.mark.django_db
def test_private_viewer_provider_transport_error_is_retryable_503(
    api_client, creator_factory, mocker,
):
    host = creator_factory(username="private-provider-host")
    viewer = creator_factory(username="private-provider-viewer")
    meeting = CreatorMeeting.objects.create(
        creator=host, meeting_id="private-provider-room",
        meeting_type=PRIVATE, is_public=False, secret=uuid.uuid4(),
    )
    api_client.force_authenticate(user=viewer)
    mocker.patch(
        "dj.apps.dyte.views.DyteClient.add_participant",
        side_effect=requests.Timeout("provider timeout"),
    )

    result = api_client.post(
        f"/api/dyte/{host.username}/private/{meeting.secret}", {},
        format="json",
    )

    assert result.status_code == 503
    assert result["Retry-After"] == "5"


@pytest.mark.django_db
def test_live_status_exposes_public_provider_session_for_ppv_key_scope(
    api_client, creator_factory, mocker,
):
    host = creator_factory(username="ppv-session-host")
    session_id = uuid.uuid4()
    CreatorMeeting.objects.create(
        creator=host, meeting_id="ppv-session-room", meeting_type="ppv",
        is_public=True, live_now=True, provider_session_id=session_id,
    )
    mocker.patch(
        "dj.apps.dyte.views.DyteClient.get_cached_participants_count",
        return_value=2,
    )
    cache.set(_count_snapshot_key("ppv-session-room"), {
        "version": 1, "count": 2,
        "observed_at": timezone.now().isoformat(),
        "room_id": "ppv-session-room",
        "provider_session_id": str(session_id),
    }, PARTICIPANT_COUNT_TTL)

    result = api_client.get(f"/api/dyte/{host.username}/live-status")

    assert result.status_code == 200
    assert result.data["ppv"]["session_id"] == str(session_id)


@pytest.mark.django_db
def test_add_participant_uses_passed_meeting_without_owner_queries(
    mocker, creator_factory,
):
    owner = creator_factory(username="provider-query-owner")
    viewer = creator_factory(username="provider-query-viewer")
    cm = CreatorMeeting.objects.create(
        creator=owner, meeting_id="provider-query-room",
        meeting_type="broadcast", is_public=True, live_now=True,
    )
    response = Mock(status_code=200)
    response.json.return_value = {"success": True, "data": {"id": "182bd5e5-6e1a-4fe4-a799-aa6d9a6ab26e", "token": "token"}}
    post = mocker.patch("dj.apps.dyte.client._SESSION.post", return_value=response)

    DyteClient().add_participant(viewer, cm.meeting_id, role="viewer", cm=cm)

    assert post.call_count == 1
    assert post.call_args.kwargs["json"]["preset_name"] == "webinar-participant"
