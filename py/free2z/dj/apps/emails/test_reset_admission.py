"""Shared reset capacity and actual interruption of DB/provider work."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
import os
import secrets
import signal
import threading
import time

import pytest
from django.core.cache import cache, caches
from django.db import connection

from dj.apps.emails import reset_admission as admission, views
from dj.apps.emails.models import Email, PasswordResetToken
from dj.apps.emails.test_reset_enumeration import _make_email


URL = '/api/emails/reset-password'


@pytest.fixture(autouse=True)
def clear_local_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.mark.django_db
def test_busy_refuses_before_lookup_for_known_and_unknown(api_client, creator_factory, mocker):
    _make_email(creator_factory(), 'known@example.com', confirmed=True)
    owner = admission.acquire_reset_request()
    lookup = mocker.patch.object(Email.objects, 'get')
    provider = mocker.patch.object(views, '_bounded_recovery_send')
    try:
        replies = [api_client.post(URL, {'email': address}, format='json')
                   for address in ('known@example.com', 'missing@example.com')]
        assert [reply.status_code for reply in replies] == [503, 503]
        assert replies[0].content == replies[1].content
        assert replies[0]['Retry-After'] == '5'
        lookup.assert_not_called()
        provider.assert_not_called()
    finally:
        admission.release_reset_request(owner)


@pytest.mark.django_db
@pytest.mark.parametrize('outcome', [False, None, RuntimeError('cache unavailable')])
def test_unacknowledged_admission_refuses_before_lookup(outcome, api_client, mocker):
    backend, raw = mocker.Mock(), mocker.Mock()
    if isinstance(outcome, Exception):
        raw.set.side_effect = outcome
    else:
        raw.set.return_value = outcome
    mocker.patch.object(admission, '_store', return_value=(backend, raw))
    lookup = mocker.patch.object(Email.objects, 'get')
    assert api_client.post(URL, {'email': 'known@example.com'}, format='json').status_code == 503
    lookup.assert_not_called()
    raw.eval.assert_not_called()


def test_cache_acquire_and_release_have_real_deadlines(mocker):
    backend, raw = mocker.Mock(), mocker.Mock()
    raw.set.side_effect = lambda *args, **kwargs: time.sleep(2)
    raw.eval.side_effect = lambda *args, **kwargs: time.sleep(2)
    mocker.patch.object(admission, '_store', return_value=(backend, raw))
    mocker.patch.object(admission, 'RESET_CACHE_SECONDS', .05)
    before = time.monotonic()
    with pytest.raises(admission.ResetAdmissionUnavailable):
        admission.acquire_reset_request()
    admission.release_reset_request(admission.ResetLease('owned-test-lease', time.monotonic() + 45))
    assert time.monotonic() - before < 1
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0
    assert signal.getsignal(signal.SIGALRM) == signal.SIG_DFL


def test_release_uses_only_the_remaining_request_budget(mocker):
    backend, raw = mocker.Mock(), mocker.Mock()
    raw.eval.side_effect = lambda *args, **kwargs: time.sleep(2)
    mocker.patch.object(admission, '_store', return_value=(backend, raw))
    lease = admission.ResetLease('last-slice-owner', time.monotonic() + .05)
    before = time.monotonic()
    admission.release_reset_request(lease)
    assert time.monotonic() - before < .5
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0


def test_actual_timer_expiring_during_installation_restores_admission(mocker):
    install = signal.setitimer
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())

    def delayed_install(which, seconds, *args):
        result = install(which, seconds, *args)
        if seconds > 0:
            time.sleep(.03)
        return result

    mocker.patch.object(signal, 'setitimer', side_effect=delayed_install)
    with pytest.raises(admission.ResetRequestDeadline):
        with admission.reset_deadline(.01):
            pytest.fail('the expired setup must not admit work')
    assert signal.getsignal(signal.SIGALRM) == signal.SIG_DFL
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0
    assert signal.pthread_sigmask(signal.SIG_BLOCK, set()) == mask
    owner = admission.acquire_reset_request()
    admission.release_reset_request(owner)


def test_handler_installation_exception_restores_signal_state(mocker):
    install = signal.signal
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())

    def interrupted_install(signum, handler):
        result = install(signum, handler)
        if callable(handler) and handler.__name__ == 'expired':
            raise admission.ResetRequestDeadline
        return result

    mocker.patch.object(signal, 'signal', side_effect=interrupted_install)
    with pytest.raises(admission.ResetRequestDeadline):
        with admission.reset_deadline(.1):
            pytest.fail('interrupted handler installation cannot admit work')
    assert signal.getsignal(signal.SIGALRM) == signal.SIG_DFL
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0
    assert signal.pthread_sigmask(signal.SIG_BLOCK, set()) == mask


def test_pending_alarm_during_cleanup_runs_before_default_handler_is_restored(mocker):
    install = signal.setitimer
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())
    queued = []
    db = mocker.patch.object(admission, 'connection')

    def alarm_during_disarm(which, seconds, *args):
        if seconds == 0 and not queued:
            assert signal.SIGALRM in signal.pthread_sigmask(signal.SIG_BLOCK, set())
            queued.append('pending')
            os.kill(os.getpid(), signal.SIGALRM)
        return install(which, seconds, *args)

    mocker.patch.object(signal, 'setitimer', side_effect=alarm_during_disarm)
    with pytest.raises(admission.ResetRequestDeadline):
        with admission.reset_deadline(.2, close_database=True):
            pass
    assert queued == ['pending']
    db.close.assert_called_once()
    assert signal.getsignal(signal.SIGALRM) == signal.SIG_DFL
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0
    assert signal.pthread_sigmask(signal.SIG_BLOCK, set()) == mask
    owner = admission.acquire_reset_request()
    admission.release_reset_request(owner)


def test_local_cache_is_refused_in_deployed_mode(settings):
    settings.PASSWORD_RESET_ALLOW_LOCAL_CACHE = False
    with pytest.raises(admission.ResetAdmissionUnavailable):
        admission.acquire_reset_request()


def test_unsupported_thread_and_existing_alarm_fail_closed():
    results = []
    def in_thread():
        try:
            admission.acquire_reset_request()
        except admission.ResetAdmissionUnavailable:
            results.append('refused')
    thread = threading.Thread(target=in_thread)
    thread.start()
    thread.join(2)
    assert results == ['refused']
    previous = signal.getsignal(signal.SIGALRM)
    handler = lambda *_args: None
    signal.signal(signal.SIGALRM, handler)
    try:
        with pytest.raises(admission.ResetAdmissionUnavailable):
            admission.acquire_reset_request()
        assert signal.getsignal(signal.SIGALRM) is handler
    finally:
        signal.signal(signal.SIGALRM, previous)
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
    try:
        with pytest.raises(admission.ResetAdmissionUnavailable):
            admission.acquire_reset_request()
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)


def test_deadline_during_provider_marker_cleanup_still_closes_database(mocker):
    class InterruptedMarker:
        value = False
        interrupted = False

        def get(self):
            return self.value

        def set(self, value):
            if self.value and not value and not self.interrupted:
                self.interrupted = True
                raise admission.ResetRequestDeadline
            self.value = value

    marker = InterruptedMarker()
    mocker.patch.object(admission, '_PROVIDER_CALL_ACTIVE', marker)
    db = mocker.patch.object(admission, 'connection')
    with pytest.raises(admission.ResetRequestDeadline):
        with admission.provider_call_boundary():
            pass
    assert marker.interrupted and marker.value is False
    db.close.assert_called_once()


@pytest.mark.django_db
def test_known_stale_lease_never_reaches_lookup(api_client, mocker):
    stale = admission.ResetLease('stale-test-owner', time.monotonic() - 1)
    mocker.patch.object(admission, 'acquire_reset_request', return_value=stale)
    lookup = mocker.patch.object(Email.objects, 'get')
    assert api_client.post(URL, {'email': 'known@example.com'}, format='json').status_code == 503
    lookup.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_deadline_before_lookup_starts_no_dummy_or_padding(api_client, mocker):
    mocker.patch.object(admission, 'RESET_REQUEST_SECONDS', .05)
    mocker.patch.object(Email.objects, 'get', side_effect=lambda **kwargs: time.sleep(2))
    provider = mocker.patch.object(views, '_bounded_recovery_send')
    previous_provider = views._recovery_provider_started.set(True)
    previous_elapsed = views._recovery_worker_elapsed.set(17.0)
    try:
        before = time.monotonic()
        response = api_client.post(URL, {'email': 'missing@example.com'}, format='json')
        assert response.status_code == 200
        assert time.monotonic() - before < 1
        provider.assert_not_called()
        assert views._recovery_provider_started.get() is True
        assert views._recovery_worker_elapsed.get() == 17.0
    finally:
        views._recovery_worker_elapsed.reset(previous_elapsed)
        views._recovery_provider_started.reset(previous_provider)
    with pytest.raises(admission.ResetAdmissionUnavailable):
        admission.acquire_reset_request()


@pytest.mark.django_db(transaction=True)
def test_deadline_closes_an_active_issuance_transaction(api_client, creator_factory, mocker):
    email = _make_email(creator_factory(), 'issuance@example.com', confirmed=True)
    create = PasswordResetToken.objects.create
    def stalled_create(**kwargs):
        token = create(**kwargs)
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_sleep(2)')
        return token
    mocker.patch.object(PasswordResetToken.objects, 'create', side_effect=stalled_create)
    mocker.patch.object(admission, 'RESET_REQUEST_SECONDS', .15)
    provider = mocker.patch.object(views, '_bounded_recovery_send')
    rollback = mocker.spy(connection, 'rollback')
    before = time.monotonic()
    response = api_client.post(URL, {'email': email.email}, format='json')
    assert response.status_code == 200
    assert time.monotonic() - before < 1
    provider.assert_not_called()
    rollback.assert_not_called()
    assert connection.connection is None
    assert not PasswordResetToken.objects.filter(email=email).exists()


@pytest.mark.django_db(transaction=True)
def test_outer_deadline_interrupts_a_real_account_lock(api_client, creator_factory, mocker):
    import psycopg
    from psycopg import sql
    email = _make_email(creator_factory(), 'lock-wait@example.com', confirmed=True)
    mocker.patch.object(admission, 'RESET_REQUEST_SECONDS', .15)
    provider = mocker.patch.object(views, '_bounded_recovery_send')
    with psycopg.connect(**connection.get_connection_params()) as blocker:
        blocker.execute(sql.SQL('SELECT id FROM {} WHERE id=%s FOR UPDATE').format(
            sql.Identifier(email.user._meta.db_table)), [email.user_id])
        before = time.monotonic()
        assert api_client.post(URL, {'email': email.email}, format='json').status_code == 200
        assert time.monotonic() - before < 1
        provider.assert_not_called()
    assert not PasswordResetToken.objects.filter(email=email).exists()


@pytest.mark.django_db(transaction=True)
def test_provider_observes_committed_issuance(api_client, creator_factory, mocker):
    import psycopg
    email = _make_email(creator_factory(), 'committed@example.com', confirmed=True)
    def provider(message):
        assert message is not None
        views._recovery_provider_started.set(True)
        with psycopg.connect(**connection.get_connection_params()) as observer:
            count = observer.execute('SELECT count(*) FROM emails_passwordresettoken WHERE email_id=%s', [email.pk]).fetchone()[0]
        assert count == 1
        return 1
    mocker.patch.object(views, '_bounded_recovery_send', side_effect=provider)
    assert api_client.post(URL, {'email': email.email}, format='json').status_code == 200


@pytest.mark.django_db(transaction=True)
def test_outer_deadline_kills_provider_and_retains_ambiguous_issuance(api_client, creator_factory, settings, monkeypatch, mocker, tmp_path, reset_quota_redis):
    import psycopg
    from psycopg import sql
    settings.EMAIL_SEND_TIMEOUT_SECONDS = 30
    settings.EMAIL_BACKEND = 'dj.apps.emails.test_suppression_policy.DelayedProviderBackend'
    started, finished = tmp_path / 'started', tmp_path / 'finished'
    monkeypatch.setenv('RECOVERY_TEST_STARTED', str(started))
    monkeypatch.setenv('RECOVERY_TEST_FINISHED', str(finished))
    monkeypatch.setattr(admission, 'RESET_REQUEST_SECONDS', 10)
    email = _make_email(creator_factory(), 'outer-deadline@example.com', confirmed=True)
    provider = mocker.spy(views, '_bounded_recovery_send')
    popen = views.subprocess.Popen
    child_pids = []
    def spawn(*args, **kwargs):
        child = popen(*args, **kwargs)
        child_pids.append(child.pid)
        return child
    mocker.patch.object(views.subprocess, 'Popen', side_effect=spawn)
    close = connection.close
    close_observations = []
    lock_query = sql.SQL('SELECT id FROM {} WHERE id=%s FOR UPDATE NOWAIT').format(
        sql.Identifier(email.user._meta.db_table))
    params = connection.get_connection_params()
    def close_after_reap():
        assert len(child_pids) == 1
        with pytest.raises(ChildProcessError):
            os.waitpid(child_pids[0], os.WNOHANG)
        # The authorization gate is held even after child death, right up
        # until the timeout cleanup explicitly closes the Django connection.
        with psycopg.connect(**params) as observer:
            with pytest.raises(psycopg.errors.LockNotAvailable):
                observer.execute(lock_query, [email.user_id])
        close_observations.append('reaped-before-gate-release')
        close()
    mocker.patch.object(connection, 'close', side_effect=close_after_reap)
    stop = threading.Event()
    def expire_after_provider_started():
        while not stop.wait(.01):
            if started.exists():
                os.kill(os.getpid(), signal.SIGALRM)
                return
    watcher = threading.Thread(target=expire_after_provider_started)
    watcher.start()
    before = time.monotonic()
    try:
        response = api_client.post(URL, {'email': email.email}, format='json')
    finally:
        stop.set()
        watcher.join(1)
    assert not watcher.is_alive()
    assert response.status_code == 200
    assert time.monotonic() - before < 10
    assert started.exists(), 'provider must start for the ambiguity assertion'
    assert PasswordResetToken.objects.filter(email=email, used=False).exists()
    assert views.cache.get(f'reset_email_count_v2_{email.email}') == 1
    provider.assert_called_once()
    assert len(child_pids) == 1
    with pytest.raises(ChildProcessError):
        os.waitpid(child_pids[0], os.WNOHANG)
    assert close_observations == ['reaped-before-gate-release']
    with psycopg.connect(**params) as observer:
        observer.execute(lock_query, [email.user_id])
    assert admission._PROVIDER_CALL_ACTIVE.get() is False
    time.sleep(3.5)
    assert not finished.exists(), 'provider continued after the outer deadline'


@pytest.mark.django_db(transaction=True)
def test_pending_deadline_after_actual_spawn_kills_and_reaps_mail_child(api_client, mocker):
    original = views.subprocess.Popen._execute_child
    children = []
    def slow_return(instance, *args, **kwargs):
        original(instance, *args, **kwargs)
        children.append(instance.pid)
        time.sleep(.2)
    mocker.patch.object(views.subprocess.Popen, '_execute_child', slow_return)
    mocker.patch.object(admission, 'RESET_REQUEST_SECONDS', .1)
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())
    before = time.monotonic()
    assert api_client.post(URL, {'email': 'missing@example.com'}, format='json').status_code == 200
    assert time.monotonic() - before < 1
    assert len(children) == 1
    with pytest.raises(ChildProcessError):
        os.waitpid(children[0], os.WNOHANG)
    assert signal.pthread_sigmask(signal.SIG_BLOCK, set()) == mask
    assert admission._PROVIDER_CALL_ACTIVE.get() is False


class AlarmMaskBackend:
    def __init__(self, **kwargs):
        pass

    def send_messages(self, messages):
        from pathlib import Path
        assert signal.SIGALRM not in signal.pthread_sigmask(signal.SIG_BLOCK, set())
        Path(os.environ['RESET_ALARM_MASK_MARKER']).write_text('unmasked')
        return len(messages)


def test_actual_provider_child_restores_its_alarm_mask(settings, monkeypatch, tmp_path):
    from django.core.mail import EmailMessage
    settings.EMAIL_BACKEND = 'dj.apps.emails.test_reset_admission.AlarmMaskBackend'
    # This case checks the inherited signal mask, not provider timeout. Leave
    # startup room under CI load; separate tests interrupt the actual child.
    settings.EMAIL_SEND_TIMEOUT_SECONDS = 10
    marker = tmp_path / 'alarm-mask'
    monkeypatch.setenv('RESET_ALARM_MASK_MARKER', str(marker))
    message = EmailMessage('fixture', 'fixture', to=['fixture@example.com'])
    assert views._bounded_recovery_send(message) == 1
    assert marker.read_text() == 'unmasked'


@pytest.mark.django_db
def test_signed_in_callers_pay_the_recovery_ip_budget(api_client, creator_factory, monkeypatch, mocker):
    from dj.free2z.throttling import PasswordResetRequestRateThrottle
    monkeypatch.setattr(PasswordResetRequestRateThrottle, 'rate', '2/min', raising=False)
    mocker.patch.object(admission, 'acquire_reset_request', side_effect=admission.ResetAdmissionUnavailable)
    api_client.force_authenticate(user=creator_factory())
    replies = [api_client.post(URL, {'email': f'unknown{i}@example.com'}, format='json') for i in range(3)]
    assert [reply.status_code for reply in replies] == [503, 503, 429]


@pytest.fixture
def shared_redis(settings):
    if not os.environ.get('REDIS_HOST'):
        pytest.skip('REDIS_HOST is required for the shared Redis contract')
    prefix = f'reset-admission-test-{os.getpid()}-{secrets.token_hex(6)}'
    settings.CACHES = dict(settings.CACHES, auth_throttle={
        'BACKEND': 'django_redis.cache.RedisCache',
        'LOCATION': f"redis://{os.environ['REDIS_HOST']}:{os.environ.get('REDIS_PORT', '6379')}/1",
        'KEY_PREFIX': prefix,
        'OPTIONS': {'CLIENT_CLASS': 'django_redis.client.DefaultClient', 'IGNORE_EXCEPTIONS': False},
    })
    backend = caches['auth_throttle']
    raw = backend.client.get_client(write=True)
    try:
        yield backend, raw
    finally:
        keys = list(raw.scan_iter(match=f'{prefix}:*'))
        if keys:
            raw.delete(*keys)


def test_real_redis_admission_is_atomic_and_release_is_owner_checked(shared_redis, mocker):
    backend, raw = shared_redis
    # Exercise atomic Redis operations from independent clients; separate tests
    # prove the actual main-thread deadline guard used by sync API workers.
    mocker.patch.object(admission, 'reset_deadline', side_effect=lambda *_args, **_kwargs: nullcontext())
    def attempt(_index):
        try:
            return admission.acquire_reset_request()
        except admission.ResetAdmissionUnavailable:
            return None
    with ThreadPoolExecutor(max_workers=20) as pool:
        owners = [token for token in pool.map(attempt, range(20)) if token]
    assert len(owners) == 1
    key = admission._key(backend)
    assert 88 <= raw.ttl(key) <= 90
    raw.set(key, 'successor', ex=90)
    admission.release_reset_request(owners[0])
    assert raw.get(key) == b'successor'
    admission.release_reset_request(replace(owners[0], token='successor'))
    assert raw.get(key) is None


def test_abandoned_redis_lease_recovers_after_expiry(shared_redis, monkeypatch):
    monkeypatch.setattr(admission, 'RESET_LEASE_SECONDS', 1)
    old = admission.acquire_reset_request()
    with pytest.raises(admission.ResetAdmissionUnavailable):
        admission.acquire_reset_request()
    time.sleep(1.05)
    fresh = admission.acquire_reset_request()
    assert fresh != old
    admission.release_reset_request(old)
    with pytest.raises(admission.ResetAdmissionUnavailable):
        admission.acquire_reset_request()
    admission.release_reset_request(fresh)


@pytest.fixture
def reset_quota_redis(shared_redis, mocker):
    """Use real Redis for both admission and the existing recipient counter."""
    backend, raw = shared_redis
    mocker.patch.object(views, 'cache', backend)
    mocker.patch.object(admission, 'RESET_REQUEST_SECONDS', 4)
    return backend, raw


def _expire_reset_work_soon():
    # Arm the real handler at the state under test, independently of database
    # setup/import speed. The original lease still bounds the cleanup slice.
    signal.setitimer(signal.ITIMER_REAL, .1)


def _wait_for_reset_deadline(*_args, **_kwargs):
    _expire_reset_work_soon()
    time.sleep(3)


@pytest.mark.django_db(transaction=True)
def test_deadline_refunds_confirmed_redis_claim_after_real_insert_rollback(
    api_client, creator_factory, reset_quota_redis, mocker,
):
    backend, raw = reset_quota_redis
    email = _make_email(creator_factory(), 'quota-rollback@example.com', confirmed=True)
    key = backend.make_key(f'reset_email_count_v2_{email.email}')
    create = PasswordResetToken.objects.create
    observations = []

    def stalled_create(**kwargs):
        token = create(**kwargs)
        assert raw.get(key) == b'1', 'exercise a confirmed, real Redis claim'
        observations.append('inserted-with-claim')
        _expire_reset_work_soon()
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_sleep(3)')
        return token

    mocker.patch.object(PasswordResetToken.objects, 'create', side_effect=stalled_create)
    provider = mocker.patch.object(views, '_bounded_recovery_send')
    rollback = mocker.spy(connection, 'rollback')
    before = time.monotonic()
    response = api_client.post(URL, {'email': email.email}, format='json')
    assert response.status_code == 200
    assert time.monotonic() - before < 1.5
    assert observations == ['inserted-with-claim']
    rollback.assert_not_called()
    provider.assert_not_called()
    assert connection.connection is None
    assert raw.get(key) == b'0'
    assert not PasswordResetToken.objects.filter(email=email).exists()
    assert views._reset_email_attempt.get() is None


@pytest.mark.django_db(transaction=True)
def test_deadline_before_provider_retracts_known_committed_token_then_refunds(
    api_client, creator_factory, reset_quota_redis, mocker,
):
    backend, raw = reset_quota_redis
    email = _make_email(creator_factory(), 'quota-before-send@example.com', confirmed=True)
    key = backend.make_key(f'reset_email_count_v2_{email.email}')
    mocker.patch.object(views, 'render_to_string', side_effect=_wait_for_reset_deadline)
    provider = mocker.patch.object(views, '_bounded_recovery_send')
    discard = views._discard_unused_reset_token
    observations = []

    def discarded_after_teardown(token):
        assert not connection.in_atomic_block
        assert connection.connection is None
        assert views._reset_email_attempt.get().phase == 'committed'
        # This is the cleanup timer, armed only after the work timer restored
        # its handler and the original connection/transaction unwound.
        assert 0 < signal.getitimer(signal.ITIMER_REAL)[0] <= 3
        observations.append('old-connection-closed')
        return discard(token)

    mocker.patch.object(views, '_discard_unused_reset_token', side_effect=discarded_after_teardown)
    before = time.monotonic()
    assert api_client.post(URL, {'email': email.email}, format='json').status_code == 200
    assert time.monotonic() - before < 1.5
    assert observations == ['old-connection-closed']
    provider.assert_not_called()
    assert raw.get(key) == b'0'
    assert not PasswordResetToken.objects.filter(email=email).exists()


@pytest.mark.django_db(transaction=True)
def test_deadline_during_commit_acknowledgement_keeps_token_and_quota(
    api_client, creator_factory, reset_quota_redis, mocker,
):
    backend, raw = reset_quota_redis
    email = _make_email(creator_factory(), 'quota-commit-unknown@example.com', confirmed=True)
    key = backend.make_key(f'reset_email_count_v2_{email.email}')
    commit = connection.commit
    committed = []

    def lost_acknowledgement():
        commit()
        attempt = views._reset_email_attempt.get()
        if attempt is not None and attempt.phase == 'commit_unknown':
            committed.append('committed-before-deadline')
            _wait_for_reset_deadline()

    mocker.patch.object(connection, 'commit', side_effect=lost_acknowledgement)
    provider = mocker.patch.object(views, '_bounded_recovery_send')
    assert api_client.post(URL, {'email': email.email}, format='json').status_code == 200
    assert committed == ['committed-before-deadline']
    provider.assert_not_called()
    assert raw.get(key) == b'1'
    assert PasswordResetToken.objects.filter(email=email, used=False).count() == 1


@pytest.mark.django_db(transaction=True)
def test_accepted_provider_then_send_gate_commit_error_keeps_token_and_quota(
    api_client, creator_factory, reset_quota_redis, settings, mocker,
):
    from django.db import OperationalError
    from django.core import mail
    backend, raw = reset_quota_redis
    settings.EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
    settings.EMAIL_SEND_TIMEOUT_SECONDS = 10
    mocker.patch.object(admission, 'RESET_REQUEST_SECONDS', 15)
    email = _make_email(creator_factory(), 'quota-accepted-gate-error@example.com', confirmed=True)
    key = backend.make_key(f'reset_email_count_v2_{email.email}')
    commit = connection.commit
    failures = []

    def gate_commit_error():
        commit()
        attempt = views._reset_email_attempt.get()
        if attempt is not None and attempt.provider_may_have_started and not failures:
            assert len(mail.outbox) == 1, 'the real child returned provider acceptance'
            failures.append('gate-commit-error-after-acceptance')
            raise OperationalError('send gate commit acknowledgement lost')

    mocker.patch.object(connection, 'commit', side_effect=gate_commit_error)
    discard = mocker.spy(views, '_discard_unused_reset_token')
    refund = mocker.spy(views, '_release_reset_email_quota')
    assert api_client.post(URL, {'email': email.email}, format='json').status_code == 200
    assert failures == ['gate-commit-error-after-acceptance']
    discard.assert_not_called()
    refund.assert_not_called()
    assert raw.get(key) == b'1'
    assert PasswordResetToken.objects.filter(email=email, used=False).count() == 1


@pytest.mark.django_db(transaction=True)
def test_deadline_after_real_refund_does_not_decrement_another_claim(
    api_client, creator_factory, reset_quota_redis, mocker,
):
    backend, raw = reset_quota_redis
    email = _make_email(creator_factory(), 'quota-refund-unknown@example.com', confirmed=True)
    key = backend.make_key(f'reset_email_count_v2_{email.email}')
    raw.set(key, 1, ex=86400)  # A prior valid delivery owns this slot.
    mocker.patch.object(PasswordResetToken.objects, 'create', side_effect=RuntimeError('no insert'))
    refund = views._release_reset_email_quota
    calls = []

    def refund_then_lose_acknowledgement(address):
        calls.append('refunded')
        assert raw.get(key) == b'2'
        refund(address)
        assert raw.get(key) == b'1'
        _wait_for_reset_deadline()

    mocker.patch.object(views, '_release_reset_email_quota', side_effect=refund_then_lose_acknowledgement)
    assert api_client.post(URL, {'email': email.email}, format='json').status_code == 200
    assert calls == ['refunded']
    assert raw.get(key) == b'1', 'never refund the prior valid delivery'
    assert not PasswordResetToken.objects.filter(email=email).exists()


@pytest.mark.django_db(transaction=True)
def test_deadline_with_unacknowledged_redis_claim_does_not_refund(
    api_client, creator_factory, reset_quota_redis, mocker,
):
    backend, raw = reset_quota_redis
    email = _make_email(creator_factory(), 'quota-claim-unknown@example.com', confirmed=True)
    key = backend.make_key(f'reset_email_count_v2_{email.email}')
    claim = views._spend_reset_email_quota

    def claim_then_lose_acknowledgement(address):
        assert claim(address) is True
        assert raw.get(key) == b'1'
        _wait_for_reset_deadline()

    mocker.patch.object(views, '_spend_reset_email_quota', side_effect=claim_then_lose_acknowledgement)
    refund = mocker.spy(views, '_release_reset_email_quota')
    assert api_client.post(URL, {'email': email.email}, format='json').status_code == 200
    refund.assert_not_called()
    assert raw.get(key) == b'1'
    assert not PasswordResetToken.objects.filter(email=email).exists()


@pytest.mark.django_db(transaction=True)
def test_redis_contention_cannot_extend_deadline_compensation(
    api_client, creator_factory, reset_quota_redis, mocker, caplog,
):
    backend, raw = reset_quota_redis
    email = _make_email(creator_factory(), 'quota-redis-wait@example.com', confirmed=True)
    key = backend.make_key(f'reset_email_count_v2_{email.email}')
    create = PasswordResetToken.objects.create
    mocker.patch.object(admission, 'RESET_CLEANUP_SECONDS', .2)

    def stalled_create(**kwargs):
        token = create(**kwargs)
        assert raw.get(key) == b'1'
        raw.execute_command('CLIENT', 'PAUSE', 1000, 'WRITE')
        _expire_reset_work_soon()
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_sleep(3)')
        return token

    mocker.patch.object(PasswordResetToken.objects, 'create', side_effect=stalled_create)
    before = time.monotonic()
    assert api_client.post(URL, {'email': email.email}, format='json').status_code == 200
    assert time.monotonic() - before < 1.5
    assert 'password_reset_deadline_compensation_unavailable' in caplog.text
    assert connection.connection is None
    assert not PasswordResetToken.objects.filter(email=email).exists()
    # A timed-out refund is not retried. Redis may have applied it after the
    # caller lost its response, so neither outcome authorizes another DECR.
    time.sleep(1.1)
    assert raw.get(key) in (b'0', b'1')


@pytest.mark.django_db(transaction=True)
def test_postcommit_cleanup_database_wait_stays_in_original_request_budget(
    api_client, creator_factory, reset_quota_redis, mocker, caplog,
):
    backend, raw = reset_quota_redis
    email = _make_email(creator_factory(), 'quota-cleanup-pg@example.com', confirmed=True)
    key = backend.make_key(f'reset_email_count_v2_{email.email}')
    mocker.patch.object(views, 'render_to_string', side_effect=_wait_for_reset_deadline)
    mocker.patch.object(admission, 'RESET_CLEANUP_SECONDS', .2)
    discard = views._discard_unused_reset_token

    def blocked_discard(token):
        assert connection.connection is None
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_sleep(3)')
        return discard(token)

    mocker.patch.object(views, '_discard_unused_reset_token', side_effect=blocked_discard)
    before = time.monotonic()
    assert api_client.post(URL, {'email': email.email}, format='json').status_code == 200
    assert time.monotonic() - before < 1.5
    assert 'password_reset_deadline_compensation_unavailable' in caplog.text
    assert connection.connection is None
    assert raw.get(key) == b'1'
    assert PasswordResetToken.objects.filter(email=email, used=False).count() == 1
