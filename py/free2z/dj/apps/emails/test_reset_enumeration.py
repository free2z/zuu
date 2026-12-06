"""Regression tests: password-reset must not leak which emails have accounts.

``RequestResetPasswordView`` used to answer a distinguishable 404 ("Email not
confirmed") for an unknown/unconfirmed address and a 406 for a throttled send,
both of which let an attacker enumerate registered emails. The response must now
be byte-identical whether or not the address is registered and confirmed.
"""
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory
from django.utils import timezone

from dj.apps.emails.models import Email, OptOutEmail
from procrastinate.contrib.django.models import ProcrastinateJob
from dj.apps.emails import tasks
from dj.util.middleware import AtomicMiddleware


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def _make_email(user, address, *, confirmed):
    return Email.objects.create(
        user=user,
        email=address,
        token="tok-" + address,
        expires_at=timezone.now() + timedelta(hours=1),
        confirmed_at=timezone.now() if confirmed else None,
    )


@pytest.mark.django_db
def test_unknown_and_known_emails_are_indistinguishable(api_client, creator_factory):
    confirmed_user = creator_factory()
    _make_email(confirmed_user, "confirmed@example.com", confirmed=True)

    known = api_client.post(
        "/api/emails/reset-password", {"email": "confirmed@example.com"}, format="json"
    )
    unknown = api_client.post(
        "/api/emails/reset-password", {"email": "nobody@example.com"}, format="json"
    )

    assert known.status_code == 200, known.content
    assert unknown.status_code == known.status_code
    assert unknown.json() == known.json()


@pytest.mark.django_db
def test_opted_out_reset_response_matches_known_and_unknown(api_client, creator_factory):
    _make_email(creator_factory(), "normal@example.com", confirmed=True)
    _make_email(creator_factory(), "opted-out@example.com", confirmed=True)
    OptOutEmail.objects.create(email="opted-out@example.com")
    responses = [
        api_client.post("/api/emails/reset-password", {"email": address}, format="json")
        for address in ("normal@example.com", "opted-out@example.com", "unknown@example.com")
    ]
    assert all(response.status_code == 200 for response in responses)
    assert len({response.content for response in responses}) == 1


@pytest.mark.django_db
def test_unconfirmed_email_matches_confirmed_response(api_client, creator_factory):
    confirmed_user = creator_factory()
    unconfirmed_user = creator_factory()
    _make_email(confirmed_user, "confirmed@example.com", confirmed=True)
    _make_email(unconfirmed_user, "pending@example.com", confirmed=False)

    confirmed = api_client.post(
        "/api/emails/reset-password", {"email": "confirmed@example.com"}, format="json"
    )
    unconfirmed = api_client.post(
        "/api/emails/reset-password", {"email": "pending@example.com"}, format="json"
    )

    assert unconfirmed.status_code == confirmed.status_code == 200
    assert unconfirmed.json() == confirmed.json()


@pytest.mark.django_db
def test_send_failure_does_not_leak_via_500(api_client, creator_factory, mocker):
    """Provider work cannot influence the request response."""
    confirmed_user = creator_factory()
    _make_email(confirmed_user, "confirmed@example.com", confirmed=True)
    send = mocker.patch(
        "dj.apps.emails.views.send_password_reset_email",
        side_effect=RuntimeError("SMTP down"),
    )

    known = api_client.post(
        "/api/emails/reset-password", {"email": "confirmed@example.com"}, format="json"
    )
    unknown = api_client.post(
        "/api/emails/reset-password", {"email": "nobody@example.com"}, format="json"
    )

    assert known.status_code == 200, known.content
    assert unknown.status_code == known.status_code
    assert unknown.json() == known.json()
    send.assert_not_called()


@pytest.mark.django_db
def test_missing_email_param_still_400(api_client):
    response = api_client.post("/api/emails/reset-password", {}, format="json")
    assert response.status_code == 400, response.content


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", [
    "/api/emails/reset-password",
    "/api/emails/resend",
    "/api/emails/add",
])
def test_email_delivery_commits_outside_request_wide_transaction(path):
    states = []
    middleware = AtomicMiddleware(
        lambda request: states.append(connection.in_atomic_block)
        or HttpResponse(),
    )

    middleware(RequestFactory().post(path))

    assert states == [False]




@pytest.mark.django_db
def test_requests_store_only_bound_identifiers_and_never_start_provider(api_client, creator_factory, mocker):
    email = _make_email(creator_factory(), 'queued@example.com', confirmed=True)
    provider = mocker.patch('dj.apps.emails.views._bounded_recovery_send')
    sleep = mocker.patch('time.sleep', side_effect=AssertionError('request must not sleep'))
    for address in (email.email, 'unknown@example.com'):
        for _ in range(2):
            assert api_client.post('/api/emails/reset-password', {'email': address}, format='json').status_code == 200
    rows = list(ProcrastinateJob.objects.filter(task_name=tasks.RESET_TASK_NAME).order_by('id'))
    assert len(rows) == 2
    assert rows[0].args['email_id'] == email.pk
    assert rows[0].args['user_id'] == email.user_id
    assert rows[0].args['epoch'] == email.user.kt_account_epoch
    assert rows[1].args['email_id'] is None
    assert rows[1].args['user_id'] is None
    assert rows[1].args['epoch'] is None
    for row, address in zip(rows, (email.email, 'unknown@example.com')):
        assert row.args['recipient_digest'] == tasks.address_digest(address)
        assert address not in str(row.args) + row.lock + row.queueing_lock
        assert 298 <= row.args['expires_at'] - timezone.now().timestamp() <= 300
    provider.assert_not_called()
    sleep.assert_not_called()


@pytest.mark.django_db
def test_full_admission_is_identical_for_known_and_unknown(api_client, creator_factory, monkeypatch):
    monkeypatch.setattr(tasks, 'RESET_MAX_UNEXPIRED_REQUESTS', 1)
    _make_email(creator_factory(), 'known@example.com', confirmed=True)
    assert api_client.post('/api/emails/reset-password', {'email': 'first@example.com'}, format='json').status_code == 200
    replies = [api_client.post('/api/emails/reset-password', {'email': address}, format='json')
               for address in ('known@example.com', 'unknown@example.com')]
    assert [response.status_code for response in replies] == [503, 503]
    assert replies[0].content == replies[1].content
    assert replies[0]['Retry-After'] == '5'
    # Capacity is checked before recipient-specific duplicate handling.
    assert api_client.post('/api/emails/reset-password', {'email': 'first@example.com'}, format='json').status_code == 503


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('change', ['registration', 'epoch', 'owner'])
def test_obsolete_identity_does_not_suppress_a_fresh_request(change, api_client, creator_factory, mocker):
    from procrastinate.contrib.django import app, DjangoApp
    address = 'new-identity@example.com'
    if change != 'registration':
        email = _make_email(creator_factory(), address, confirmed=True)
    first = api_client.post('/api/emails/reset-password', {'email': address}, format='json')
    old = ProcrastinateJob.objects.get(task_name=tasks.RESET_TASK_NAME)
    if change == 'registration':
        email = _make_email(creator_factory(), address, confirmed=True)
    elif change == 'epoch':
        type(email.user).objects.filter(pk=email.user_id).update(kt_account_epoch=email.user.kt_account_epoch + 1)
    else:
        Email.objects.filter(pk=email.pk).update(user=creator_factory())
    second = api_client.post('/api/emails/reset-password', {'email': address}, format='json')
    duplicate = api_client.post('/api/emails/reset-password', {'email': address}, format='json')
    assert first.status_code == second.status_code == duplicate.status_code == 200
    assert first.content == second.content == duplicate.content
    fresh = ProcrastinateJob.objects.filter(task_name=tasks.RESET_TASK_NAME).exclude(pk=old.pk).get()
    old.refresh_from_db()
    assert old.status == fresh.status == 'todo'
    assert old.args != fresh.args
    test_app = DjangoApp(connector=app.connector)
    test_app.tasks[tasks.RESET_TASK_NAME] = tasks.send_password_reset
    provider = mocker.patch('dj.apps.emails.views._bounded_recovery_send', return_value=1)
    with test_app.replace_connector(app.connector.get_worker_connector()) as worker:
        worker.run_worker(wait=False, concurrency=1, queues=['default'],
                          install_signal_handlers=False, listen_notify=False)
    old.refresh_from_db()
    fresh.refresh_from_db()
    assert old.status == fresh.status == 'succeeded'
    assert old.attempts == fresh.attempts == 1
    provider.assert_called_once()
    assert provider.call_args.args[0].to == [address]


@pytest.mark.django_db
@pytest.mark.parametrize('state', ['unknown', 'unconfirmed', 'suppressed', 'address', 'owner', 'epoch', 'expired', 'deleted', 'key'])
def test_worker_never_sends_a_stale_or_ineligible_request(state, creator_factory, mocker, settings):
    email = _make_email(creator_factory(), 'bound@example.com', confirmed=True)
    tasks.enqueue_password_reset('missing@example.com' if state == 'unknown' else email.email)
    args = ProcrastinateJob.objects.get(task_name=tasks.RESET_TASK_NAME).args
    if state == 'unconfirmed':
        Email.objects.filter(pk=email.pk).update(confirmed_at=None)
    elif state == 'suppressed':
        OptOutEmail.objects.create(email=email.email)
    elif state == 'address':
        Email.objects.filter(pk=email.pk).update(email='replacement@example.com')
    elif state == 'owner':
        Email.objects.filter(pk=email.pk).update(user=creator_factory())
    elif state == 'epoch':
        type(email.user).objects.filter(pk=email.user_id).update(kt_account_epoch=email.user.kt_account_epoch + 1)
    elif state == 'expired':
        args['expires_at'] = int(timezone.now().timestamp()) - 1
    elif state == 'deleted':
        email.delete()
    elif state == 'key':
        settings.SECRET_KEY = 'rotated-test-key'
    provider = mocker.patch('dj.apps.emails.views._bounded_recovery_send')
    if state == 'expired':
        with pytest.raises(tasks.ResetRequestExpired):
            tasks.send_password_reset(**args)
    else:
        tasks.send_password_reset(**args)
    provider.assert_not_called()


@pytest.mark.django_db
def test_worker_uses_existing_delivery_gate(creator_factory, mocker):
    email = _make_email(creator_factory(), 'deliver@example.com', confirmed=True)
    tasks.enqueue_password_reset(email.email)
    args = ProcrastinateJob.objects.get(task_name=tasks.RESET_TASK_NAME).args
    provider = mocker.patch('dj.apps.emails.views._bounded_recovery_send', return_value=1)
    tasks.send_password_reset(**args)
    provider.assert_called_once()
    assert provider.call_args.args[0].to == [email.email]
    assert tasks.send_password_reset.retry_strategy is None


@pytest.mark.django_db
def test_admission_database_failure_fails_closed(api_client, mocker):
    from django.db import OperationalError
    mocker.patch.object(Email.objects, 'filter', side_effect=OperationalError('unavailable'))
    for address in ('known@example.com', 'unknown@example.com'):
        assert api_client.post('/api/emails/reset-password', {'email': address}, format='json').status_code == 503


@pytest.mark.django_db
def test_signed_in_and_anonymous_requests_share_ip_budget(api_client, creator_factory):
    from dj.free2z.throttling import PasswordResetRequestRateThrottle
    from rest_framework.request import Request
    from django.contrib.auth.models import AnonymousUser
    throttle = PasswordResetRequestRateThrottle()
    anonymous = Request(RequestFactory().post('/'))
    anonymous.user = AnonymousUser()
    signed_in = Request(RequestFactory().post('/'))
    signed_in.user = creator_factory()
    assert throttle.get_cache_key(anonymous, None) == throttle.get_cache_key(signed_in, None)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('held_resource', ['admission', 'enqueue'])
def test_busy_admission_does_not_wait_for_another_request(api_client, held_resource, monkeypatch):
    import threading
    import time
    from django.db import connections, transaction
    held, release = threading.Event(), threading.Event()
    errors = []
    monkeypatch.setattr(tasks.secrets, 'token_hex', lambda size: 'fixed-request')

    def hold():
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                if held_resource == 'admission':
                    cursor.execute('SELECT pg_advisory_xact_lock(%s, %s)', tasks.RESET_ADMISSION_LOCK)
                else:
                    # An independent producer holds an uncommitted queue insert.
                    # Our admission lock is free; timeout must cover defer itself.
                    key = f"password-reset:{tasks.address_digest('waiting@example.com')}:fixed-request"
                    tasks.send_password_reset.configure(lock=key, queueing_lock=key).defer(
                        email_id=None, user_id=None, epoch=None,
                        recipient_digest=tasks.address_digest('waiting@example.com'),
                        expires_at=int(timezone.now().timestamp()) + 300,
                    )
                held.set()
                assert release.wait(10)
        except Exception as exc:
            errors.append(exc)
        finally:
            connections.close_all()

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert held.wait(5)
        start = time.monotonic()
        response = api_client.post('/api/emails/reset-password', {'email': 'waiting@example.com'}, format='json')
        assert response.status_code == 503
        assert time.monotonic() - start < 1
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert not errors


@pytest.mark.django_db(transaction=True)
def test_old_worker_fails_new_task_once_and_continues():
    """Real locked-version worker dispatch with the task absent after rollback."""
    from procrastinate.contrib.django import app
    from procrastinate.contrib.django import DjangoApp
    queue = 'reset-rollback-test'
    task_id = tasks.send_password_reset.configure(queue=queue).defer(
        email_id=None, user_id=None, epoch=None,
        recipient_digest=tasks.address_digest('unknown@example.com'),
        expires_at=int(timezone.now().timestamp()) + 300,
    )
    old_app = DjangoApp(connector=app.connector)
    seen = []

    @old_app.task(name='test.reset.rollback_probe', queue=queue)
    def probe():
        seen.append(True)

    probe_id = probe.defer()
    with old_app.replace_connector(app.connector.get_worker_connector()) as worker:
        worker.run_worker(wait=False, concurrency=1, queues=[queue],
                          install_signal_handlers=False, listen_notify=False)
    failed = ProcrastinateJob.objects.get(pk=task_id)
    assert failed.status == 'failed'
    assert failed.attempts == 1
    assert ProcrastinateJob.objects.get(pk=probe_id).status == 'succeeded'
    assert seen == [True]


@pytest.mark.django_db
def test_admission_restores_outer_transaction_timeouts():
    from django.db import transaction
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '9s'")
        cursor.execute("SET LOCAL statement_timeout = '19s'")
        tasks.enqueue_password_reset('timeout-settings@example.com')
        cursor.execute("SELECT current_setting('lock_timeout'), current_setting('statement_timeout')")
        assert cursor.fetchone() == ('9s', '19s')


@pytest.mark.django_db
def test_signed_in_caller_cannot_skip_the_recovery_rate(api_client, creator_factory, monkeypatch):
    from dj.free2z.throttling import PasswordResetRequestRateThrottle
    monkeypatch.setattr(PasswordResetRequestRateThrottle, 'rate', '2/min', raising=False)
    api_client.force_authenticate(user=creator_factory())
    replies = [api_client.post('/api/emails/reset-password', {'email': f'unknown{i}@example.com'}, format='json') for i in range(3)]
    assert [reply.status_code for reply in replies] == [200, 200, 429]


@pytest.mark.django_db(transaction=True)
def test_worker_does_not_retry_an_ambiguous_delivery(creator_factory, mocker):
    from procrastinate.contrib.django import app, DjangoApp
    from dj.apps.emails.models import PasswordResetToken
    email = _make_email(creator_factory(), 'ambiguous@example.com', confirmed=True)
    tasks.enqueue_password_reset(email.email)
    row = ProcrastinateJob.objects.get(task_name=tasks.RESET_TASK_NAME)
    # Use the production Task object, including its actual retry strategy.
    test_app = DjangoApp(connector=app.connector)
    test_app.tasks[tasks.RESET_TASK_NAME] = tasks.send_password_reset
    provider = mocker.patch('dj.apps.emails.views._bounded_recovery_send', side_effect=TimeoutError('outcome unknown'))
    with test_app.replace_connector(app.connector.get_worker_connector()) as worker:
        worker.run_worker(wait=False, concurrency=1, queues=['default'],
                          install_signal_handlers=False, listen_notify=False)
    row.refresh_from_db()
    assert row.status == 'failed'
    assert row.attempts == 1
    provider.assert_called_once()
    assert PasswordResetToken.objects.filter(email=email, used=False).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('state', ['doing', 'aborting'])
def test_expired_ambiguous_job_does_not_block_a_fresh_explicit_request(state, creator_factory, mocker):
    import json
    email = _make_email(creator_factory(), 'retry-expired@example.com', confirmed=True)
    tasks.enqueue_password_reset(email.email)
    old = ProcrastinateJob.objects.get(task_name=tasks.RESET_TASK_NAME)
    old_args = dict(old.args, expires_at=int(timezone.now().timestamp()) - 1)
    with connection.cursor() as cursor:
        cursor.execute('UPDATE procrastinate_jobs SET status=%s, args=%s WHERE id=%s', [state, json.dumps(old_args), old.pk])
    tasks.enqueue_password_reset(email.email)
    fresh = ProcrastinateJob.objects.filter(task_name=tasks.RESET_TASK_NAME).exclude(pk=old.pk).get()
    old.refresh_from_db()
    assert old.status == state
    assert old.args == old_args
    assert fresh.status == 'todo'
    assert fresh.lock != old.lock
    assert fresh.queueing_lock != old.queueing_lock
    assert fresh.args['email_id'] == email.pk
    assert fresh.args['expires_at'] > timezone.now().timestamp()
    from procrastinate.contrib.django import app, DjangoApp
    test_app = DjangoApp(connector=app.connector)
    test_app.tasks[tasks.RESET_TASK_NAME] = tasks.send_password_reset
    provider = mocker.patch('dj.apps.emails.views._bounded_recovery_send', return_value=1)
    with test_app.replace_connector(app.connector.get_worker_connector()) as worker:
        worker.run_worker(wait=False, concurrency=1, queues=['default'],
                          install_signal_handlers=False, listen_notify=False)
    fresh.refresh_from_db()
    old.refresh_from_db()
    assert fresh.status == 'succeeded'
    assert old.status == state
    provider.assert_called_once()


@pytest.mark.django_db
def test_expired_history_does_not_spend_current_request_capacity(monkeypatch):
    import json
    monkeypatch.setattr(tasks, 'RESET_MAX_UNEXPIRED_REQUESTS', 2)
    for index in range(5):
        tasks.enqueue_password_reset(f'expired-{index}@example.com')
        row = ProcrastinateJob.objects.filter(task_name=tasks.RESET_TASK_NAME, status='todo').get()
        args = dict(row.args, expires_at=int(timezone.now().timestamp()) - 1)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE procrastinate_jobs SET status='doing', args=%s WHERE id=%s", [json.dumps(args), row.pk])
    tasks.enqueue_password_reset('fresh@example.com')
    assert ProcrastinateJob.objects.filter(task_name=tasks.RESET_TASK_NAME, status='doing').count() == 5
    assert ProcrastinateJob.objects.filter(task_name=tasks.RESET_TASK_NAME, status='todo').count() == 1


@pytest.mark.django_db
def test_saturation_answers_identically_when_known_and_unknown_jobs_drain(api_client, creator_factory, monkeypatch):
    monkeypatch.setattr(tasks, 'RESET_MAX_UNEXPIRED_REQUESTS', 2)
    email = _make_email(creator_factory(), 'slow@example.com', confirmed=True)
    tasks.enqueue_password_reset(email.email)
    tasks.enqueue_password_reset('finished@example.com')
    rows = list(ProcrastinateJob.objects.filter(task_name=tasks.RESET_TASK_NAME).order_by('id'))
    with connection.cursor() as cursor:
        cursor.execute("UPDATE procrastinate_jobs SET status='doing' WHERE id=%s", [rows[0].pk])
        cursor.execute("UPDATE procrastinate_jobs SET status='succeeded' WHERE id=%s", [rows[1].pk])
    tasks.enqueue_password_reset('fill@example.com')
    replies = [api_client.post('/api/emails/reset-password', {'email': address}, format='json')
               for address in (email.email, 'finished@example.com')]
    assert [response.status_code for response in replies] == [503, 503]
    assert replies[0].content == replies[1].content


@pytest.mark.django_db(transaction=True)
def test_expiry_is_a_failed_job_without_provider_work(mocker):
    from procrastinate.contrib.django import app, DjangoApp
    task_id = tasks.send_password_reset.defer(
        email_id=None, user_id=None, epoch=None, recipient_digest='fixture',
        expires_at=int(timezone.now().timestamp()) - 1,
    )
    test_app = DjangoApp(connector=app.connector)
    test_app.tasks[tasks.RESET_TASK_NAME] = tasks.send_password_reset
    provider = mocker.patch('dj.apps.emails.views._bounded_recovery_send')
    with test_app.replace_connector(app.connector.get_worker_connector()) as worker:
        worker.run_worker(wait=False, concurrency=1, queues=['default'],
                          install_signal_handlers=False, listen_notify=False)
    row = ProcrastinateJob.objects.get(pk=task_id)
    assert row.status == 'failed'
    assert row.attempts == 1
    provider.assert_not_called()
