"""Bounded admission and delivery of password-reset requests.

Requests queue only row identifiers, an account epoch and a keyed address digest.
The worker checks that identity again before using the existing delivery gate.
Jobs expire after five minutes and never retry an ambiguous provider outcome.
Workers share the application SECRET_KEY; rotating it invalidates pending jobs.
Deploy the default-queue consumer before activating the HTTP producer.
"""

from contextlib import contextmanager
import secrets

from django.db import DatabaseError, connection, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.exceptions import AlreadyEnqueued, ConnectorException

from .models import Email

RESET_TASK_NAME = "emails.send_password_reset"
RESET_MAX_UNEXPIRED_REQUESTS = 32
RESET_QUEUE_TTL_SECONDS = 300
# Transaction-scoped, shared across every API replica; does not wait for an
# occupied admission slot. Two-key namespace avoids single-key app locks.
RESET_ADMISSION_LOCK = (0x46325A, 0x525354)


class ResetAdmissionUnavailable(Exception):
    """Admission is busy or unavailable; no request was accepted."""


class ResetRequestExpired(Exception):
    """The queued request expired before delivery could begin."""


def address_digest(address):
    return salted_hmac(
        "emails.password-reset-queue",
        address,
        algorithm="sha256",
    ).hexdigest()


@contextmanager
def _bounded_admission():
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_setting('lock_timeout'), current_setting('statement_timeout')"
            )
            previous = cursor.fetchone()
            cursor.execute(
                "SELECT set_config('lock_timeout', '50ms', true), set_config('statement_timeout', '200ms', true)"
            )
        # An exception rolls back both work and SET LOCAL. On success restore
        # the caller's settings too, including when nested in a transaction.
        yield
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT set_config('lock_timeout', %s, true), set_config('statement_timeout', %s, true)",
                previous,
            )


def enqueue_password_reset(address):
    """Admit the same bounded work for known and unknown valid addresses."""
    digest = address_digest(address)
    try:
        with _bounded_admission():
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_try_advisory_xact_lock(%s, %s)", RESET_ADMISSION_LOCK
                )
                if not cursor.fetchone()[0]:
                    raise ResetAdmissionUnavailable
            # One indexed lookup, including unknown and unconfirmed addresses.
            identity = Email.objects.filter(email=address).values_list(
                "pk",
                "user_id",
                "user__kt_account_epoch",
            ).first() or (None, None, None)
            now = timezone.now().timestamp()
            active = ProcrastinateJob.objects.filter(
                task_name=RESET_TASK_NAME,
                status__in=("todo", "doing", "aborting"),
                args__expires_at__gt=now,
            )
            # The cap concerns unexpired requests, not historical orphan rows.
            # Check it before recipient dedupe so saturation answers identically
            # for a slow delivery and an unknown recipient whose task finished.
            pending_ids = list(
                active.values_list("pk", flat=True)[:RESET_MAX_UNEXPIRED_REQUESTS]
            )
            if len(pending_ids) >= RESET_MAX_UNEXPIRED_REQUESTS:
                raise ResetAdmissionUnavailable
            # A request bound to an obsolete account identity cannot satisfy a
            # fresh request after registration, transfer, or password change.
            if active.filter(
                args__recipient_digest=digest,
                args__email_id=identity[0],
                args__user_id=identity[1],
                args__epoch=identity[2],
            ).exists():
                return
            # An expired ambiguous attempt stays recorded and is never replayed.
            # A fresh explicit request needs its own execution identity so the
            # former attempt's unique doing-lock cannot block it indefinitely.
            queue_key = f"password-reset:{digest}:{secrets.token_hex(16)}"
            try:
                with transaction.atomic():
                    send_password_reset.configure(
                        lock=queue_key,
                        queueing_lock=queue_key,
                    ).defer(
                        email_id=identity[0],
                        user_id=identity[1],
                        epoch=identity[2],
                        recipient_digest=digest,
                        expires_at=int(timezone.now().timestamp())
                        + RESET_QUEUE_TTL_SECONDS,
                    )
            except AlreadyEnqueued:
                pass
    except (DatabaseError, ConnectorException) as exc:
        raise ResetAdmissionUnavailable from exc


@app.task(name=RESET_TASK_NAME, queue="default", retry=False)
def send_password_reset(*, email_id, user_id, epoch, recipient_digest, expires_at):
    """Resolve the original identity, then let the existing gate issue and send.

    A rollback to workers without this task marks queued jobs failed without
    running a body or retrying; the worker continues with other jobs. The
    requester can submit a fresh request. Never replay a failed delivery job.
    """
    if timezone.now().timestamp() >= expires_at:
        raise ResetRequestExpired
    with _bounded_admission():
        email = (
            Email.objects.select_related("user")
            .filter(
                pk=email_id,
                user_id=user_id,
                confirmed_at__isnull=False,
            )
            .first()
        )
    if timezone.now().timestamp() >= expires_at:
        raise ResetRequestExpired
    if (
        email is None
        or email.user.kt_account_epoch != epoch
        or not secrets.compare_digest(address_digest(email.email), recipient_digest)
    ):
        return
    from .views import send_password_reset_email

    send_password_reset_email(email)
