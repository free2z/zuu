import uuid
from django.db import models
from django.utils import timezone
from django.db.models.functions import Now
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateTimeRangeField, RangeOperators

# Meeting type constants
BROADCAST = 'broadcast'
PAY_PER_VIEW = 'ppv'
SUBSCRIBERS_ONLY = 'subscribers-only'
PRIVATE = 'private'
MEETING_TYPE_CHOICES = [
    (PRIVATE, 'Private'),
    (BROADCAST, 'Broadcast'),
    (PAY_PER_VIEW, 'Pay Per View'),
    (SUBSCRIBERS_ONLY, 'Subscribers Only'),
]
# Every value the `meeting_type` column is allowed to hold. `choices` alone is
# only enforced by full_clean(), which the API never calls, so any code path
# that takes a meeting type from the outside world must check membership here
# BEFORE it writes a row.
MEETING_TYPES = tuple(value for value, _ in MEETING_TYPE_CHOICES)

# The subset reachable through the public create/join route
# `/<username>/<type>` (dyte.views.DyteMeeting), which only ever manages
# is_public=True rooms. PRIVATE is deliberately absent: private rooms are
# is_public=False and have their own dedicated routes
# (`/<username>/private` and `/<username>/private/<secret>`), which are
# matched ahead of `<type>` in urls.py, so `private` never reaches
# DyteMeeting anyway.
PUBLIC_MEETING_TYPES = (BROADCAST, PAY_PER_VIEW, SUBSCRIBERS_ONLY)


class PpvCreditAdmission(models.Model):
    """Immutable original offer for credit sharing, with no cash-payable link."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    host = models.ForeignKey('g12f.Creator', models.PROTECT, related_name='+')
    viewer = models.ForeignKey('g12f.Creator', models.PROTECT, related_name='+')
    viewer_account_epoch = models.PositiveBigIntegerField()
    idempotency_key = models.UUIDField()
    app_id = models.UUIDField()
    meeting_id = models.CharField(max_length=64)
    creator_meeting_id = models.BigIntegerField()
    provider_session_id = models.UUIDField()
    provider_session_started_at = models.DateTimeField()
    host_session_id = models.UUIDField()
    price_per_minute = models.DecimalField(max_digits=6, decimal_places=2)
    # Terminal holds move to ledger_ai_usage, so this identity outlives the open row.
    hold_id = models.UUIDField(null=True, unique=True)
    pricing_version = models.PositiveSmallIntegerField(default=2)
    admitted_at = models.DateTimeField(db_default=Now())

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['viewer', 'idempotency_key'], name='dyte_ppv_credit_join_identity'),
            models.CheckConstraint(condition=models.Q(price_per_minute__gt=0)
                & (models.Q(pricing_version=1, hold_id__isnull=True)
                   | models.Q(pricing_version=2, hold_id__isnull=False))
                & ~models.Q(host=models.F('viewer')), name='dyte_ppv_credit_offer'),
        ]


class PpvCreditObservation(models.Model):
    """Authenticated delivery evidence retained independently of credit issuance."""
    provider_key = models.CharField(max_length=64, primary_key=True)
    admission = models.ForeignKey(PpvCreditAdmission, models.PROTECT)
    evidence = models.JSONField()
    created_at = models.DateTimeField(db_default=Now())
    attempts = models.PositiveIntegerField(default=0)
    next_retry_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True)
    review_required_at = models.DateTimeField(null=True)
    last_error = models.CharField(max_length=64, blank=True, default='')

    class Meta:
        indexes = [models.Index(fields=['completed_at','next_retry_at'], name='dyte_credit_recovery_due')]


class PpvCreditDelivery(models.Model):
    """Original collected credits and ledger references for one provider interval."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    admission = models.ForeignKey(PpvCreditAdmission, models.PROTECT)
    provider_key = models.CharField(max_length=240, unique=True)
    cohort = models.CharField(max_length=240)
    interval = DateTimeRangeField()
    platform_collected_m2z = models.BigIntegerField()
    creator_collected_m2z = models.BigIntegerField()
    creator_credited_m2z = models.BigIntegerField()
    creator_debt_repaid_m2z = models.BigIntegerField()
    uncollected_m2z = models.PositiveBigIntegerField(default=0)
    collection_reason = models.CharField(max_length=24, default="historical")
    evidence = models.JSONField()
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        constraints = [
            ExclusionConstraint(name='dyte_ppv_credit_nonoverlap', expressions=[
                ('cohort', RangeOperators.EQUAL), ('interval', RangeOperators.OVERLAPS)]),
            models.CheckConstraint(condition=models.Q(platform_collected_m2z__gte=0,
                creator_collected_m2z__gte=0, creator_credited_m2z__gte=0,
                creator_debt_repaid_m2z__gte=0,
                creator_collected_m2z=models.F('creator_credited_m2z') + models.F('creator_debt_repaid_m2z')),
                name='dyte_ppv_credit_conservation'),
        ]

LIFECYCLE_OFFLINE = 'offline'
LIFECYCLE_STARTING = 'starting'
LIFECYCLE_LIVE = 'live'
LIFECYCLE_ENDING = 'ending'
LIFECYCLE_CREATE_UNKNOWN = 'create_unknown'
MEETING_LIFECYCLE_CHOICES = [
    (LIFECYCLE_OFFLINE, 'Offline'),
    (LIFECYCLE_STARTING, 'Starting'),
    (LIFECYCLE_LIVE, 'Live'),
    (LIFECYCLE_ENDING, 'Ending'),
    (LIFECYCLE_CREATE_UNKNOWN, 'Provider create outcome unknown'),
]

CLEANUP_PENDING = 'pending'
CLEANUP_IN_PROGRESS = 'in_progress'
CLEANUP_COMPLETE = 'complete'
CLEANUP_MANUAL_REVIEW = 'manual_review'
CLEANUP_STATUS_CHOICES = [
    (CLEANUP_PENDING, 'Pending'),
    (CLEANUP_IN_PROGRESS, 'In progress'),
    (CLEANUP_COMPLETE, 'Complete'),
    (CLEANUP_MANUAL_REVIEW, 'Manual review required'),
]


class CreatorMeeting(models.Model):
    creator = models.ForeignKey(
        'g12f.Creator', on_delete=models.CASCADE, related_name="meetings"
    )
    # Until the provider returns its generated room ID, this row has no
    # provider identity. NULL keeps concurrent pending rooms distinct under
    # the unique constraint; an empty string is a real, globally unique value
    # and can block unrelated creators after a failed create.
    meeting_id = models.CharField(
        max_length=64, unique=True, null=True, blank=True, default=None,
    )
    meeting_type = models.CharField(
        max_length=20, choices=MEETING_TYPE_CHOICES, default=SUBSCRIBERS_ONLY)
    is_public = models.BooleanField(default=True)
    live_now = models.BooleanField(default=False)
    # ``live_now`` is the deliberately small public projection. These private
    # fields make start/confirm/end operations compare-and-set operations, so a
    # delayed browser request cannot publish or end a newer start.
    lifecycle_state = models.CharField(
        max_length=16,
        choices=MEETING_LIFECYCLE_CHOICES,
        default=LIFECYCLE_OFFLINE,
        db_default=LIFECYCLE_OFFLINE,
        db_index=True,
    )
    # Provider create reconciliation must keep searching for the exact title
    # sent by the ambiguous create, even if the creator renames their account.
    create_unknown_title = models.CharField(
        max_length=255, null=True, blank=True, editable=False,
    )
    create_unknown_attempts = models.PositiveSmallIntegerField(
        default=0, db_default=0, editable=False,
    )
    create_unknown_next_attempt_at = models.DateTimeField(
        null=True, blank=True, editable=False, db_index=True,
    )
    start_id = models.UUIDField(null=True, blank=True, editable=False)
    provider_session_id = models.UUIDField(null=True, blank=True, editable=False)
    provider_session_started_at = models.DateTimeField(
        null=True, blank=True, editable=False,
    )
    # Authenticated provider presence for the current start/session. An HTTP
    # heartbeat proves tab ownership, not that its SDK remains in the room.
    # Retain a departed peer's join/leave timestamps so a delayed duplicate
    # join cannot reopen paid admission. Nullable for old-pod INSERTs; absence
    # of provider evidence never establishes paid-admission readiness.
    host_peer_id = models.UUIDField(null=True, blank=True, editable=False)
    host_joined_at = models.DateTimeField(null=True, blank=True, editable=False)
    host_left_at = models.DateTimeField(null=True, blank=True, editable=False)
    # Written only when a signed host start is adopted. A prior application
    # can replace host_participant_id without knowing these presence fields;
    # that mismatch invalidates the old proof, including delayed callbacks.
    host_presence_participant_id = models.CharField(
        max_length=128, null=True, blank=True, editable=False,
    )
    # Older callbacks can advance the room session without clearing presence.
    # Bind the proof to the exact provider session it actually observed.
    host_presence_session_id = models.UUIDField(null=True, blank=True, editable=False)
    host_presence_session_started_at = models.DateTimeField(
        null=True, blank=True, editable=False,
    )
    # Private room creation is a lease: the provider room can be attached
    # before the HTTP response reaches the browser.  These fields let the
    # server distinguish an unadopted response-loss lease from a room that a
    # browser or provider webhook has actually started using.
    private_lease_id = models.UUIDField(null=True, blank=True, editable=False)
    private_lease_created_at = models.DateTimeField(
        null=True, blank=True, editable=False,
    )
    private_lease_adopted_at = models.DateTimeField(
        null=True, blank=True, editable=False,
    )
    # Rows created before the start/confirm handshake remain explicitly
    # legacy.  Once a row is managed by the handshake this never goes back to
    # false, so an offline handshake row cannot fall through to legacy webhook
    # adoption after a terminal transition.
    handshake_managed = models.BooleanField(
        default=False, db_default=False, editable=False,
    )
    provider_room_cleanup_claimed = models.BooleanField(
        default=False, db_default=False, editable=False,
    )
    last_seen_at = models.DateTimeField(
        null=True, blank=True,
        help_text=(
            "Last time real presence was confirmed for this meeting: set at "
            "go-live and refreshed by the dyte.sweep_live_meetings worker "
            "whenever the provider reports live_participants > 0. Used as a "
            "belt-and-suspenders time bound on the public live list so a "
            "stalled worker cannot leave stale rooms visible forever."
        ),
    )
    zero_probe_since = models.DateTimeField(
        null=True, blank=True,
        help_text=(
            "First consecutive provider zero; live-state clearing waits a "
            "bounded grace so a transient zero cannot hide an active room."
        ),
    )
    created_at = models.DateTimeField(default=timezone.now)
    price_per_minute = models.DecimalField(
        max_digits=6, decimal_places=2, default=0,
        help_text="Optional fee set by Creator",
    )
    title = models.CharField(max_length=255, blank=True, default='', db_default='')
    secret = models.UUIDField(
        unique=True, null=True, editable=False,
        help_text="Secret UUID used to join private"
    )
    e2ee = models.BooleanField(default=False)
    # The broadcaster seat. A creator publishes from exactly ONE
    # browser tab at a time: the tab that started (or deliberately took over)
    # the stream holds this lease and renews it with a heartbeat. Any other
    # tab, window or device that asks to go live while the lease is fresh is
    # refused with 409 `already_live_elsewhere` instead of silently joining
    # the room as a second host (or, before, rotating the room out from
    # under the live broadcast). The partial unique constraint below makes
    # "one seat per creator" a database fact across every meeting type, not
    # a convention the view happens to follow.
    host_session_id = models.UUIDField(null=True, blank=True, editable=False)
    # Persisted before provider I/O. Every host start owns one generation;
    # release/takeover invalidates it so a late response cannot resurrect it.
    host_start_claim = models.UUIDField(null=True, blank=True, editable=False)
    host_start_claim_at = models.DateTimeField(null=True, blank=True, editable=False)
    host_session_seen_at = models.DateTimeField(
        null=True, blank=True, editable=False,
        help_text=(
            "Last heartbeat from the tab holding host_session_id. The seat "
            "is free once this is older than HOST_SESSION_TTL."
        ),
    )

    # The provider participant the seat holder joined with. When the seat
    # passes to another tab this participant is kicked from the room, so a
    # device that lost the Django API but kept its WebRTC connection cannot
    # keep publishing after someone else took over.
    # db_default, not just default: during a rollout (and after any
    # rollback) pods running the previous release still INSERT rows without
    # these columns, and a Python-only default would make those NOT NULL
    # violations (PR  review).
    host_participant_id = models.CharField(
        max_length=128, blank=True, default='', db_default='',
        editable=False)
    # Previous hosts whose retirement the provider has not confirmed yet:
    # [{"meeting_id", "participant_id", "attempts"}]. Retried on every
    # heartbeat of the current holder, so a failed kick is never forgotten
    # (a dropped entry would leave a publisher nobody tracks any more).
    host_evictions = models.JSONField(
        default=list, db_default=[], blank=True, editable=False)

    class Meta:
        # Exactly one private meeting of each type per creator
        # Exactly one public meeting of each type per creator
        # Total of 6 possible meetings per creator
        unique_together = ('creator', 'meeting_type', 'is_public')
        constraints = [
            models.UniqueConstraint(
                fields=['creator'],
                condition=models.Q(host_session_id__isnull=False),
                name='dyte_one_host_session_per_creator',
            ),
        ]
        indexes = [
            # Supports the single-query public "live now" list
            # (PublicMeetingViewSet) filtering is_public/live_now and, as a
            # belt-and-suspenders guard, bounding on last_seen_at.
            models.Index(
                fields=['is_public', 'live_now', 'last_seen_at'],
                name='dyte_live_now_idx',
            ),
        ]

    def __str__(self):
        return f"{self.get_meeting_type_display()} Room for {self.creator.username}"

    def recycle_secret(self):
        self.secret = uuid.uuid4()
        self.save()
        return self.secret


class ProviderParticipantBinding(models.Model):
    """Immutable attribution recorded before a public participant token leaves."""

    app_id = models.UUIDField()
    meeting_id = models.CharField(max_length=64)
    participant_id = models.CharField(max_length=128)
    creator = models.ForeignKey('g12f.Creator', on_delete=models.PROTECT, related_name='+')
    actor = models.ForeignKey('g12f.Creator', on_delete=models.PROTECT, related_name='+', null=True)
    role = models.CharField(max_length=6, choices=[('host', 'Host'), ('viewer', 'Viewer')])
    custom_participant_id = models.CharField(max_length=255)
    start_claim = models.UUIDField(null=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['app_id', 'meeting_id', 'participant_id'], name='dyte_participant_binding_identity'),
            models.CheckConstraint(condition=(
                models.Q(role='host', actor=models.F('creator'), actor__isnull=False, start_claim__isnull=False)
                | models.Q(role='viewer', start_claim__isnull=True)
            ), name='dyte_participant_binding_role'),
        ]


class ProviderRoomCleanup(models.Model):
    """Durable cleanup or operator reconciliation for a provider room.

    The provider room ID and start generation are immutable here.  A newer
    start may reuse the CreatorMeeting row, but it can never cause this record
    to point at (or disable) the newer room. A missing provider ID records a
    create whose response was lost; RealtimeKit generates IDs and exposes no
    meeting-delete operation, so those rows require operator reconciliation.
    """

    creator_meeting = models.ForeignKey(
        CreatorMeeting,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='provider_room_cleanups',
    )
    # These are immutable snapshots of the generation being cleaned up. The
    # CreatorMeeting row is reusable and may already describe a newer room
    # when a delayed participantLeft webhook arrives.
    creator = models.ForeignKey(
        'g12f.Creator',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='dyte_provider_room_cleanups',
    )
    meeting_type = models.CharField(
        max_length=20, choices=MEETING_TYPE_CHOICES, null=True, blank=True,
    )
    provider_title = models.CharField(max_length=255, blank=True, default='')
    price_per_minute = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
    )
    # NULL is an explicit operator reconciliation record for a provider
    # create whose response was lost before its provider-generated ID arrived.
    provider_meeting_id = models.CharField(
        max_length=64, unique=True, null=True, blank=True,
    )
    provider_session_id = models.UUIDField(null=True, blank=True)
    start_id = models.UUIDField(null=True, blank=True, editable=False)
    status = models.CharField(
        max_length=16,
        choices=CLEANUP_STATUS_CHOICES,
        default=CLEANUP_PENDING,
        db_index=True,
    )
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(
        null=True, blank=True, default=timezone.now, db_index=True,
    )
    lease_until = models.DateTimeField(null=True, blank=True)
    lease_token = models.UUIDField(null=True, blank=True, editable=False)
    last_error = models.CharField(max_length=255, blank=True, default='')
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [
            models.Index(
                fields=['status', 'next_attempt_at'],
                name='dyte_cleanup_retry_idx',
            ),
        ]


class RecordingDeliveryTarget(models.Model):
    """Immutable owner routing for recordings from a provider session.

    ``CreatorMeeting`` is a reusable current-state row.  Its provider room,
    session, and secret are intentionally detached when a stream ends or is
    recycled, but recording callbacks can arrive after that transition.  This
    row preserves the historical room/session identity and owner without
    allowing a later generation to retarget an old recording.
    """

    provider_meeting_id = models.CharField(max_length=64)
    # A NULL session identifies a room that existed before the lifecycle
    # generation was introduced.  It is still an immutable room target; a
    # session-qualified callback must not be guessed onto it for public access
    # or lifecycle state. Private recording delivery can use its immutable
    # room owner when no contradictory session target exists; it grants no
    # public access and does not replay participant or lifecycle events.
    provider_session_id = models.UUIDField(null=True, blank=True)
    creator = models.ForeignKey(
        'g12f.Creator',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='dyte_recording_targets',
    )
    # The FK is only a live routing convenience. Keep the historical owner
    # even if the Creator is later deleted, so delayed recording callbacks and
    # recovery diagnostics cannot be retargeted or lose attribution.
    creator_id_snapshot = models.PositiveBigIntegerField(
        null=True, blank=True, editable=False,
    )
    creator_meeting = models.ForeignKey(
        CreatorMeeting,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recording_delivery_targets',
    )
    meeting_type = models.CharField(max_length=20, choices=MEETING_TYPE_CHOICES)
    is_public = models.BooleanField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['provider_meeting_id', 'provider_session_id'],
                name='dyte_recording_target_room_session_uniq',
            ),
            models.UniqueConstraint(
                fields=['provider_meeting_id'],
                condition=models.Q(provider_session_id__isnull=True),
                name='dyte_recording_target_legacy_room_uniq',
            ),
        ]


class WebhookDelivery(models.Model):
    """A successfully processed provider webhook delivery.

    Cloudflare RealtimeKit (and legacy Dyte) keeps the UUID stable when it
    retries an event.  The UUID is the primary key so concurrent deliveries
    race at the database constraint instead of both applying their effects.

    This row must be created in the same transaction as the webhook's database
    effects.  A processing exception then rolls back the claim as well, which
    lets a genuine provider retry try the work again.

    The UUID identifies a delivery, not the underlying business event, and the
    provider signature does not cover that header. ``business_event_key`` is a
    normalized, unique identity for the effect, so alias/JSON-order changes or
    a fresh UUID cannot settle the same business event twice.
    """

    provider_event_id = models.UUIDField(primary_key=True, editable=False)
    event_type = models.CharField(max_length=100)
    endpoint = models.CharField(max_length=32)
    payload_sha256 = models.CharField(max_length=64, editable=False)
    business_event_key = models.CharField(
        max_length=64, editable=False, unique=True)
    processed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-processed_at']

    def __str__(self):
        return f"{self.event_type}:{self.provider_event_id}"


class RecordingDelivery(models.Model):
    """Processing lease, recovery state, and result for one recording.

    ``download_url`` is a short-lived provider capability. It is retained only
    while bounded recovery is pending and is cleared when the recording is
    complete or recovery is terminal, so a missed callback cannot silently
    discard the only durable work item without leaving an operational signal.
    """

    idempotency_key = models.UUIDField(primary_key=True, editable=False)
    source_url_key = models.CharField(
        max_length=64, default='', db_index=True, editable=False)
    legacy_fallback = models.BooleanField(default=False, editable=False)
    generic_file = models.OneToOneField(
        'uploads.GenericFile', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='dyte_recording_delivery',
    )
    creator = models.ForeignKey(
        'g12f.Creator', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='dyte_recording_deliveries', editable=False,
    )
    # Unlike creator_id, this value is immutable recording identity rather
    # than a live relationship that can be nulled by Creator deletion.
    creator_id_snapshot = models.PositiveBigIntegerField(
        null=True, blank=True, editable=False,
    )
    meeting_pk = models.PositiveBigIntegerField(null=True, blank=True, editable=False)
    download_url = models.TextField(default='', editable=False)
    retry_count = models.PositiveIntegerField(default=0, editable=False)
    first_failure_at = models.DateTimeField(null=True, blank=True, editable=False)
    next_retry_at = models.DateTimeField(null=True, blank=True, editable=False)
    recovery_started_at = models.DateTimeField(
        null=True, blank=True, editable=False)
    recovery_queued_at = models.DateTimeField(
        null=True, blank=True, editable=False)
    last_failure_status = models.PositiveSmallIntegerField(
        null=True, blank=True, editable=False,
    )
    retry_exhausted_at = models.DateTimeField(null=True, blank=True, editable=False)
    stuck_alerted_at = models.DateTimeField(
        null=True, blank=True, editable=False)
    processed_at = models.DateTimeField(auto_now_add=True)
    lease_token = models.UUIDField(null=True, blank=True, editable=False)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-processed_at']

    def __str__(self):
        return str(self.idempotency_key)


class ProducerActorClaim(models.Model):
    """Committed fencing ownership; never a connection/session lock."""

    creator = models.OneToOneField('g12f.Creator', on_delete=models.PROTECT)
    token = models.UUIDField(null=True, editable=False)
    expires_at = models.DateTimeField(null=True, db_index=True, editable=False)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=(models.Q(token__isnull=True, expires_at__isnull=True)
                       | models.Q(token__isnull=False, expires_at__isnull=False)),
            name='dyte_producer_claim_pair',
        )]


class ProducerStream(models.Model):
    """Historical, immutable room generation; one outstanding stream per owner."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    creator = models.ForeignKey('g12f.Creator', on_delete=models.PROTECT)
    account_epoch = models.PositiveIntegerField()
    title = models.CharField(max_length=120)
    description = models.CharField(max_length=2000, blank=True)
    audience = models.CharField(max_length=24, default='public')
    access = models.CharField(max_length=24, default='free')
    state = models.CharField(max_length=24, default='draft', db_index=True)
    version = models.PositiveIntegerField(default=1)
    owner = models.UUIDField()
    room_id = models.UUIDField(null=True)
    # Durable write-ahead markers. A crash after either POST never permits
    # another create/mint; only reconciliation or room deactivation is safe.
    create_attempted = models.BooleanField(default=False)
    token_attempted = models.BooleanField(default=False)
    participant_id = models.UUIDField(null=True)
    token_ciphertext = models.TextField(blank=True)
    token_expires_at = models.DateTimeField(null=True)
    session_id = models.UUIDField(null=True)
    participants = models.PositiveIntegerField(null=True)
    confirmed_at = models.DateTimeField(null=True)
    heartbeat_at = models.DateTimeField(default=timezone.now)
    interrupted_at = models.DateTimeField(null=True)
    ended_at = models.DateTimeField(null=True)
    cleanup_attempts = models.PositiveIntegerField(default=0)
    next_cleanup_at = models.DateTimeField(default=timezone.now)
    error_code = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    meeting = models.ForeignKey(CreatorMeeting, null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['creator'], condition=~models.Q(state='cleaned_up'),
            name='dyte_one_outstanding_producer',
        )]


class ProducerOperation(models.Model):
    creator = models.ForeignKey('g12f.Creator', on_delete=models.PROTECT)
    key = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    stream = models.ForeignKey(ProducerStream, on_delete=models.PROTECT)
    # Operation/version and optional private legacy-retirement receipt ID;
    # never a host token. The HTTP reply exposes only operation/version.
    result = models.JSONField(default=dict)
    status = models.PositiveSmallIntegerField(default=202)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['creator', 'key'], name='dyte_producer_actor_key',
        )]


class SweepCursor(models.Model):
    """Durable resume point for a bounded periodic scan.

    The host-retirement catch-up inspects a bounded keyset page per tick and
    must remember where it stopped, or a long prefix of rows it cannot act on
    (manual-review obligations) is revisited forever. The shared cache cannot
    hold that position: in production it swallows errors, so an outage reads
    as "start over" and discards every write without raising. One row per
    scan, written with an upsert, keeps progress in the same database as the
    obligations it walks.
    """
    name = models.CharField(max_length=64, primary_key=True)
    position = models.BigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)


class PpvParticipantRetirement(models.Model):
    """A single-use paid participant, due for provider removal at the access deadline."""
    admission = models.OneToOneField(PpvCreditAdmission, models.PROTECT, primary_key=True)
    binding = models.OneToOneField(ProviderParticipantBinding, models.PROTECT)
    reserved_minutes = models.PositiveSmallIntegerField(default=30)
    joined_at = models.DateTimeField(null=True)
    next_attempt_at = models.DateTimeField(db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    retired_at = models.DateTimeField(null=True)
    review_required_at = models.DateTimeField(null=True)


class LivestreamChargeReview(models.Model):
    """Immutable record of a host fee write-off or a pre-reservation departure."""
    webhook = models.OneToOneField(WebhookDelivery, models.PROTECT, primary_key=True)
    host = models.ForeignKey('g12f.Creator', models.PROTECT, related_name='+')
    binding = models.ForeignKey(ProviderParticipantBinding, models.PROTECT, null=True)
    reason = models.CharField(max_length=32)
    meeting_id = models.CharField(max_length=64)
    provider_session_id = models.UUIDField()
    joined_at = models.DateTimeField()
    left_at = models.DateTimeField()
    historical_admission_id = models.UUIDField(null=True)
    requested_m2z = models.PositiveBigIntegerField(null=True)
    collected_m2z = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(db_default=Now())
