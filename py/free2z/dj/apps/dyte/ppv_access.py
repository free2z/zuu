"""Renew a paid viewer's reservation or retire that exact participant."""

import logging
import time
from datetime import timedelta

from django.db import connection, transaction
from django.utils import timezone

from dj.apps.economy.epoch import pin_supported_policy
from dj.apps.g12f.models import Creator
from .client import DyteClient
from .host_presence import host_is_present
from .host_seat import host_seat_is_fresh
from .models import CreatorMeeting, PpvCreditObservation, PpvParticipantRetirement
from .participant_binding import current_provider_app_id
from .recovery_db import recovery_database
from .ppv_credits import HOLD_SECONDS, RENEW_EARLY, WINDOW_MINUTES, reservation_amount

logger = logging.getLogger(__name__)

# Leave a half-hour for the final delivery before the ledger's 24-hour limit.
MAX_MINUTES = 23 * 60 + 30
MAX_ATTEMPTS = 12
BUDGET_SECONDS = 5
BATCH_SIZE = 50


class _RetirementClient(DyteClient):
    """Share the tick's remaining time across kick, delete and 404 checks."""

    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline

    def request(self, *args, **kwargs):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('PPV retirement budget exhausted')
        return super().request(*args, timeout=(min(1, remaining / 2), remaining / 2), **kwargs)


def confirm_join(admission, identity, joined_at):
    """Only an authenticated join of the bound participant permits extensions."""
    if admission.admitted_at <= joined_at <= timezone.now():
        PpvParticipantRetirement.objects.filter(
            admission=admission, binding_id=identity.binding_id,
            joined_at__isnull=True, retired_at__isnull=True, attempts=0,
        ).update(joined_at=joined_at)


def _renew(access, meeting, viewer, now):
    admission = access.admission
    minutes = access.reserved_minutes + WINDOW_MINUTES
    if (minutes > MAX_MINUTES or not access.joined_at
            or not viewer.is_active or viewer.kt_account_epoch != admission.viewer_account_epoch
            or not meeting or meeting.lifecycle_state != 'live' or not meeting.live_now or not meeting.is_public
            or meeting.host_session_id != admission.host_session_id
            or meeting.provider_session_id != admission.provider_session_id
            or meeting.provider_session_started_at != admission.provider_session_started_at
            or not host_is_present(meeting) or not host_seat_is_fresh(meeting, now)):
        return False
    target = reservation_amount(admission.price_per_minute, minutes) * 1000
    # The amount is cumulative. Retries cannot reserve the same interval twice.
    with connection.cursor() as cursor:
        cursor.execute('SELECT status, amount, expires_at FROM ledger.extend_internal(%s,%s,%s)',
            [admission.hold_id, target, HOLD_SECONDS])
        status, amount, expires = cursor.fetchone()
    if status != 'held' or amount != target:
        return False
    deadline = admission.admitted_at + timedelta(minutes=minutes)
    if expires <= deadline:
        raise RuntimeError('PPV renewal does not cover the admitted interval')
    access.reserved_minutes = minutes
    access.next_attempt_at = deadline - RENEW_EARLY
    access.save(update_fields=['reserved_minutes', 'next_attempt_at'])
    return True


@transaction.atomic
def _claim(admission, lease):
    """Serialize with settlement in actor order. Provider I/O runs after commit."""
    if timezone.now() < admission.admitted_at + timedelta(minutes=lease.reserved_minutes):
        pin_supported_policy()
    actors = {c.pk: c for c in Creator.objects.select_for_update().filter(
        pk__in=[admission.viewer_id, admission.host_id]).order_by('pk')}
    meeting = CreatorMeeting.objects.select_for_update().filter(
        pk=admission.creator_meeting_id, creator_id=admission.host_id,
        meeting_id=admission.meeting_id, meeting_type='ppv').first()
    now = timezone.now()
    access = PpvParticipantRetirement.objects.select_related('binding', 'admission').select_for_update(
        of=('self',), skip_locked=True).filter(admission=admission, retired_at__isnull=True,
        review_required_at__isnull=True, next_attempt_at=lease.next_attempt_at).first()
    if not access:
        return None
    if access.attempts >= MAX_ATTEMPTS:
        access.review_required_at = now
        access.save(update_fields=['review_required_at'])
        logger.error('PPV participant retirement requires review admission=%s', admission.pk)
        return None
    binding = access.binding
    if (admission.app_id != current_provider_app_id() or binding.app_id != admission.app_id
            or binding.meeting_id != admission.meeting_id or binding.role != 'viewer'
            or binding.custom_participant_id != f'pc_{admission.pk.hex}'
            or binding.creator_id != admission.host_id or binding.actor_id != admission.viewer_id):
        raise RuntimeError('PPV participant scope changed')
    deadline = admission.admitted_at + timedelta(minutes=access.reserved_minutes)
    if not access.attempts and now < deadline and not PpvCreditObservation.objects.filter(
            admission=admission).exists():
        if actors[admission.host_id].is_active and _renew(
                access, meeting, actors[admission.viewer_id], now):
            return None
        # The viewer is entitled to the full interval already reserved.
        access.next_attempt_at = deadline
        access.save(update_fields=['next_attempt_at'])
        return None
    access.attempts += 1
    access.next_attempt_at = now + timedelta(seconds=min(60 * 2**min(access.attempts-1, 4), 900))
    access.save(update_fields=['attempts', 'next_attempt_at'])
    return access


def _lease(deadline):
    # Advance one item durably before actor locks or network work. A failed
    # claim cannot monopolize a page or suppress a more urgent pending leave.
    with recovery_database(deadline=deadline, timeout_ms=500):
        now = timezone.now()
        item = PpvParticipantRetirement.objects.select_related('admission').select_for_update(
            skip_locked=True, of=('self',)).filter(
            retired_at__isnull=True, review_required_at__isnull=True,
            next_attempt_at__lte=now).order_by('next_attempt_at', 'pk').first()
        if item:
            item.next_attempt_at = now + timedelta(seconds=30)
            item.save(update_fields=['next_attempt_at'])
        return item


def maintain_access(*, deadline):
    """Use a small part of the live sweep's probe budget for due participants."""
    # The lease and retirement claim must commit before provider I/O. An
    # enclosing transaction would also expose its socket to our watchdog.
    if connection.in_atomic_block or not connection.get_autocommit():
        logger.warning('PPV access maintenance deferred without autocommit')
        return
    for _ in range(BATCH_SIZE):
        if time.monotonic() >= deadline:
            break
        item = _lease(deadline)
        if not item:
            break
        try:
            with recovery_database(deadline=deadline, timeout_ms=500):
                access = _claim(item.admission, item)
            if not access:
                continue
            # The claim already set a retry time in case this process exits.
            try:
                retired = _RetirementClient(deadline).retire_participant(
                    access.binding.meeting_id, access.binding.participant_id)
            except Exception:
                retired = False
            with recovery_database(deadline=deadline, timeout_ms=500):
                rows = PpvParticipantRetirement.objects.filter(pk=item.pk, retired_at__isnull=True)
                if retired is True:
                    rows.update(retired_at=timezone.now())
                elif access.attempts >= MAX_ATTEMPTS:
                    rows.update(review_required_at=timezone.now())
                    logger.error('PPV participant retirement requires review admission=%s', item.pk)
        except Exception:
            logger.error('PPV reservation check pending admission=%s', item.pk)
