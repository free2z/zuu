"""One synchronous password-reset request per shared cache namespace.

An admitted request has a 45-second wall-clock budget. Its owner-token lease
lasts 90 seconds, allowing ordinary worker crashes to recover without another
request overlapping the live budget. Redis state loss can remove that bound.
Production requires shared Redis and a synchronous main-thread request worker.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import logging
import secrets
import signal
import threading
import time

from django.conf import settings
from django.core.cache import caches
from django.core.cache.backends.locmem import LocMemCache
from django.db import connection


logger = logging.getLogger(__name__)
RESET_REQUEST_SECONDS = 45
RESET_LEASE_SECONDS = 90
RESET_CACHE_SECONDS = 2
RESET_CLEANUP_SECONDS = 3
_LOCAL_LOCK = threading.Lock()
_PROVIDER_CALL_ACTIVE = ContextVar('password_reset_provider_call_active', default=False)
_RELEASE_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


class ResetAdmissionUnavailable(Exception):
    """No request was admitted; the caller can retry without an email lookup."""


class ResetRequestDeadline(BaseException):
    """Escape mail handlers which catch Exception, without replaying a send."""


@dataclass(frozen=True)
class ResetLease:
    token: str
    deadline: float

    def remaining_seconds(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ResetAdmissionUnavailable
        return remaining

    def work_seconds(self):
        remaining = self.remaining_seconds()
        # Include compensation and the ordinary lease release in the original
        # request budget. Scale the reserve for short test/development budgets.
        return remaining - min(RESET_CLEANUP_SECONDS, remaining / 10)


@contextmanager
def reset_deadline(seconds, *, close_database=False):
    """Bound tested synchronous psycopg/subprocess paths using the process timer."""
    if (
        threading.current_thread() is not threading.main_thread()
        or not hasattr(signal, "setitimer")
        or not hasattr(signal, "SIGALRM")
        or not hasattr(signal, "ITIMER_REAL")
        or not hasattr(signal, "pthread_sigmask")
    ):
        raise ResetAdmissionUnavailable
    previous_handler = signal.getsignal(signal.SIGALRM)
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    blocked = signal.pthread_sigmask(signal.SIG_BLOCK, set())
    if (previous_handler != signal.SIG_DFL or previous_timer[0] > 0
            or signal.SIGALRM in blocked):
        raise ResetAdmissionUnavailable

    def expired(_signum, _frame):
        try:
            if (close_database and not _PROVIDER_CALL_ACTIVE.get()
                    and connection.connection is not None):
                # PQfinish closes the socket without waiting for a ROLLBACK.
                # Django marks an active atomic block closed_in_transaction,
                # so its __exit__ cannot wait for a network rollback.
                connection.close()
        finally:
            raise ResetRequestDeadline

    try:
        # Install and arm only inside the cleanup region. Defer a timer that
        # expires during setup until that region can unwind it safely.
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
        signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, seconds)
        signal.pthread_sigmask(signal.SIG_SETMASK, blocked)
        yield
    finally:
        # Disarm while blocked, then deliver any pending owned alarm while
        # our handler is still installed. Restoring SIG_DFL before unmasking a
        # pending alarm would terminate the worker instead of raising a deadline.
        # Each restoration runs even if the preceding operation is interrupted.
        try:
            signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
        finally:
            try:
                signal.setitimer(signal.ITIMER_REAL, 0)
            finally:
                try:
                    signal.pthread_sigmask(signal.SIG_SETMASK, blocked)
                finally:
                    signal.signal(signal.SIGALRM, previous_handler)


@contextmanager
def provider_call_boundary():
    """Keep the ownership gate until the provider child is killed and reaped."""
    previous = _PROVIDER_CALL_ACTIVE.get()
    try:
        try:
            _PROVIDER_CALL_ACTIVE.set(True)
            yield
        finally:
            _PROVIDER_CALL_ACTIVE.set(previous)
    except ResetRequestDeadline:
        # Also covers an alarm during the inner finally. The alarm is one-shot,
        # so restoring the marker here cannot strand a future request in it.
        _PROVIDER_CALL_ACTIVE.set(previous)
        try:
            # The invocation has finished its BaseException cleanup before
            # this boundary unwinds. Close before Django's atomic __exit__,
            # preserving both authorization ordering and bounded rollback.
            if connection.connection is not None:
                connection.close()
        finally:
            raise ResetRequestDeadline


def _store():
    alias = "auth_throttle" if "auth_throttle" in settings.CACHES else "default"
    backend = caches[alias]
    if isinstance(backend, LocMemCache):
        if not getattr(settings, "PASSWORD_RESET_ALLOW_LOCAL_CACHE", False):
            raise ResetAdmissionUnavailable
        return backend, None
    # Use the raw client: a swallowed cache error is never admission.
    return backend, backend.client.get_client(write=True)


def _key(backend):
    # The auth cache's KEY_PREFIX separates deployed database environments.
    return backend.make_key("password-reset:request-capacity:v1")


def acquire_reset_request():
    token = secrets.token_urlsafe(24)
    # Budget starts before the SET, so a delayed acknowledgement or a pause
    # before the view runs cannot knowingly start work on an expired lease.
    lease = ResetLease(token, time.monotonic() + RESET_REQUEST_SECONDS)
    try:
        with reset_deadline(RESET_CACHE_SECONDS):
            backend, client = _store()
            if client is None:
                with _LOCAL_LOCK:
                    admitted = backend.add(
                        "password-reset:request-capacity:v1", token,
                        timeout=RESET_LEASE_SECONDS,
                    )
            else:
                admitted = client.set(
                    _key(backend), token, nx=True, ex=RESET_LEASE_SECONDS,
                )
            if admitted is not True:
                raise ResetAdmissionUnavailable
        lease.remaining_seconds()
        return lease
    except (Exception, ResetRequestDeadline) as exc:
        # The SET may have succeeded without an acknowledgement. Leave its
        # lease to expire; do not run work or try to delete an uncertain claim.
        raise ResetAdmissionUnavailable from exc


def release_reset_request(lease):
    try:
        with reset_deadline(min(RESET_CACHE_SECONDS, lease.remaining_seconds())):
            backend, client = _store()
            if client is None:
                with _LOCAL_LOCK:
                    key = "password-reset:request-capacity:v1"
                    if backend.get(key) == lease.token:
                        backend.delete(key)
            else:
                client.eval(_RELEASE_SCRIPT, 1, _key(backend), lease.token)
    except (Exception, ResetRequestDeadline):
        # A later owner must never be removed, including after a slow release
        # resumes. An unavailable store merely retains the bounded lease.
        logger.warning("password_reset_admission_release_unavailable")
