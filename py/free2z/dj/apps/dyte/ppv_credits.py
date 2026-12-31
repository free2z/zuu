"""Original PPV offers and delivery receipts denominated only in platform credits."""
import json
import uuid
from datetime import timedelta
from math import ceil
from decimal import Decimal

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from dj.apps.economy.epoch import pin_supported_policy
from dj.apps.economy.models import ServiceAdmission
from dj.apps.economy.services import EconomicRefusal
from dj.apps.g12f.models import Creator
from dj.apps.ledger import holds
from dj.apps.ledger.models import LedgerHold
from dj.apps.tuzis.ledger import InsufficientFunds
from .host_presence import host_is_present
from .host_seat import host_seat_is_fresh
from .models import CreatorMeeting, PpvCreditAdmission, PpvCreditDelivery, PpvParticipantRetirement
from .participant_binding import bind_participant, current_provider_app_id

WINDOW_MINUTES = 30
RENEW_EARLY = timedelta(minutes=5)
HOLD_SECONDS = 3600


def reservation_amount(price, minutes=WINDOW_MINUTES):
    # Total credits needed for the entire authorized interval, rounded once.
    return ceil(price * minutes) + minutes // 2


def require_credit_integration():
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regprocedure('economy.guard_ppv_credit_hold()')")
        if cursor.fetchone()[0] is None:
            raise EconomicRefusal('livestream_credit_integration_unavailable')


def require_paid_joins_open(viewer_id):
    """Operators keep joining while paid joins are closed to everyone else."""
    if (not settings.PPV_PAID_JOINS_OPEN
            and viewer_id not in settings.PPV_PAID_JOIN_OPERATOR_IDS):
        raise EconomicRefusal('livestream_paid_joins_closed')


@transaction.atomic
def prepare_credit_admission(*, host_id, viewer_id, meeting_id, price_per_minute,
        idempotency_key, viewer_account_epoch):
    require_paid_joins_open(viewer_id)
    pin_supported_policy()
    require_credit_integration()
    price = Decimal(str(price_per_minute))
    if (not price.is_finite() or not 0 < price <= Decimal('9999.99')
            or price != price.quantize(Decimal('.01'))):
        raise EconomicRefusal('livestream_price_invalid')
    try:
        key = uuid.UUID(str(idempotency_key))
    except (ValueError, TypeError, AttributeError) as exc:
        raise EconomicRefusal('livestream_admission_identity_required') from exc
    actors = list(Creator.objects.select_for_update().filter(
        pk__in=sorted({host_id, viewer_id})).order_by('pk'))
    if len(actors) != 2 or any(not actor.is_active for actor in actors):
        raise EconomicRefusal('livestream_actor_unavailable')
    viewer = next(actor for actor in actors if actor.pk == viewer_id)
    if viewer.kt_account_epoch != viewer_account_epoch:
        raise EconomicRefusal('actor_authentication_changed')
    meeting = CreatorMeeting.objects.select_for_update(of=('self',)).filter(
        meeting_id=meeting_id, creator_id=host_id, meeting_type='ppv',
        is_public=True, live_now=True, lifecycle_state='live').first()
    if (meeting is None or not host_is_present(meeting)
            or not host_seat_is_fresh(meeting, timezone.now())):
        raise EconomicRefusal('livestream_offer_unavailable')
    if meeting.price_per_minute != price:
        raise EconomicRefusal('livestream_price_changed')
    captured = dict(host_id=host_id, viewer_account_epoch=viewer_account_epoch,
        app_id=current_provider_app_id(), meeting_id=str(meeting_id),
        creator_meeting_id=meeting.pk, provider_session_id=meeting.provider_session_id,
        provider_session_started_at=meeting.provider_session_started_at,
        host_session_id=meeting.host_session_id, price_per_minute=price, pricing_version=2)
    historical = ServiceAdmission.objects.filter(service='livestream_ppv',
        event_id=f'ppv-viewer:{viewer_id}:join:{key}').first()
    if historical is not None:
        original = historical.source
        expected = dict(meeting_id=str(meeting_id), creator_meeting_id=meeting.pk,
            provider_session_id=str(meeting.provider_session_id),
            host_session_id=str(meeting.host_session_id), subject_creator_id=viewer_id,
            price_per_minute_2z=str(price))
        if historical.creator_id != host_id or any(
                original.get(name) != value for name, value in expected.items()):
            raise EconomicRefusal('livestream_admission_identity_conflict')
        # The same key retains its original possibly minted participant across
        # the receipt-format transition; it cannot authorize another POST.
        raise EconomicRefusal('livestream_provider_outcome_unknown')
    existing = PpvCreditAdmission.objects.filter(viewer_id=viewer_id, idempotency_key=key).first()
    if existing is not None:
        if any(getattr(existing, name) != value for name, value in captured.items()):
            raise EconomicRefusal('livestream_admission_identity_conflict')
        # Add Participant has no proven idempotency or missing-result guarantee.
        # Never issue another participant after an ambiguous original POST.
        raise EconomicRefusal('livestream_provider_outcome_unknown')
    admission_id = uuid.uuid4()
    logical_key = f'ppv:{admission_id}'
    required = reservation_amount(price)
    result = holds.call('hold_internal', viewer.public_id, holds.FIRST_PARTY_APP_ID,
        required * 1000, logical_key, logical_key, 0, HOLD_SECONDS)
    if result['status'] in ('insufficient_balance', 'in_debt'):
        raise InsufficientFunds(viewer, required,
            balance=Decimal(result['available'] or 0) / 1000, action='stream_join')
    if result['status'] != 'held' or result['amount'] != required * 1000:
        raise EconomicRefusal('livestream_reservation_unavailable')
    return PpvCreditAdmission.objects.create(pk=admission_id, viewer_id=viewer_id,
        hold_id=result['hold_id'], idempotency_key=key, **captured)


@transaction.atomic
def bind_credit_participant(admission, participant_id):
    """Return a token only after its viewer and removal deadline are durable."""
    pin_supported_policy()
    actors = {c.pk: c for c in Creator.objects.select_for_update().filter(
        pk__in=[admission.viewer_id, admission.host_id]).order_by('pk')}
    viewer = actors[admission.viewer_id]
    if (not actors[admission.host_id].is_active or not viewer.is_active
            or viewer.kt_account_epoch != admission.viewer_account_epoch
            or current_provider_app_id() != admission.app_id
            or not LedgerHold.objects.filter(pk=admission.hold_id,
                expires_at__gt=timezone.now()).exists()):
        raise EconomicRefusal('livestream_reservation_unavailable')
    meeting = CreatorMeeting.objects.select_for_update().get(pk=admission.creator_meeting_id)
    if (str(meeting.meeting_id) != admission.meeting_id or meeting.creator_id != admission.host_id
            or meeting.meeting_type != 'ppv' or not meeting.is_public or meeting.lifecycle_state != 'live'
            or meeting.price_per_minute != admission.price_per_minute
            or meeting.provider_session_started_at != admission.provider_session_started_at
            or meeting.provider_session_id != admission.provider_session_id
            or meeting.host_session_id != admission.host_session_id
            or not meeting.live_now or not host_is_present(meeting)
            or not host_seat_is_fresh(meeting, timezone.now())):
        raise EconomicRefusal('livestream_offer_unavailable')
    binding = bind_participant(meeting_id=admission.meeting_id,
        participant_id=participant_id, creator_id=admission.host_id,
        actor_id=admission.viewer_id, role='viewer', custom_id=f'pc_{admission.pk.hex}')
    due = admission.admitted_at + timedelta(minutes=WINDOW_MINUTES) - RENEW_EARLY
    if due <= timezone.now():
        raise EconomicRefusal('livestream_offer_unavailable')
    PpvParticipantRetirement.objects.create(
        admission=admission, binding=binding, next_attempt_at=due)
    return binding


def release_failed_admission(admission):
    """No participant token reached the caller. Keep the join key consumed."""
    if admission is not None:
        result = holds.call('release', admission.hold_id)
        if result['status'] not in ('released', 'expired'):
            raise EconomicRefusal('livestream_release_unconfirmed')


@transaction.atomic
def settle_credit_delivery(*, admission_id, event_key, evidence):
    pin_supported_policy()
    with connection.cursor() as cursor:
        cursor.execute('SELECT economy.settle_ppv_credit_delivery(%s,%s,%s::jsonb)',
            [admission_id, event_key, json.dumps(evidence)])
        return PpvCreditDelivery.objects.get(pk=cursor.fetchone()[0])
