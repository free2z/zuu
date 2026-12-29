from django.contrib import admin

from .models import (
    CreatorMeeting,
    ProviderRoomCleanup,
    RecordingDelivery,
    WebhookDelivery,
    LivestreamChargeReview,
    PpvCreditDelivery,
    PpvCreditObservation,
    PpvParticipantRetirement,
)


@admin.register(CreatorMeeting)
class CreatorMeetingAdmin(admin.ModelAdmin):
    list_display = ('meeting_id', 'creator', 'meeting_type', 'is_public', 'live_now', 'created_at', 'price_per_minute')
    list_filter = ('meeting_type', 'is_public', 'live_now')
    search_fields = ('creator__username', 'meeting_id')
    ordering = ('-created_at',)
    readonly_fields = ('meeting_id', 'creator', 'created_at')


@admin.register(WebhookDelivery)
class WebhookDeliveryAdmin(admin.ModelAdmin):
    list_display = (
        'provider_event_id', 'event_type', 'endpoint', 'processed_at',
    )
    list_filter = ('event_type', 'endpoint')
    search_fields = (
        'provider_event_id', 'payload_sha256', 'business_event_key',
    )
    ordering = ('-processed_at',)
    readonly_fields = (
        'provider_event_id', 'event_type', 'endpoint', 'payload_sha256',
        'business_event_key', 'processed_at',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PpvCreditObservation)
class PpvCreditObservationAdmin(WebhookDeliveryAdmin):
    list_display = ('provider_key','attempts','next_retry_at','completed_at','review_required_at','last_error')
    list_filter = ('completed_at','review_required_at','last_error')
    search_fields = ('provider_key',)
    ordering = ('-created_at',)
    readonly_fields = tuple(field.name for field in PpvCreditObservation._meta.fields)


@admin.register(PpvCreditDelivery)
class PpvCreditDeliveryAdmin(WebhookDeliveryAdmin):
    list_display = ('provider_key', 'collection_reason', 'uncollected_m2z', 'created_at')
    list_filter = ('collection_reason',)
    search_fields = ('provider_key',)
    ordering = ('-created_at',)
    readonly_fields = tuple(field.name for field in PpvCreditDelivery._meta.fields)


@admin.register(LivestreamChargeReview)
class LivestreamChargeReviewAdmin(WebhookDeliveryAdmin):
    list_display = ('webhook_id', 'reason', 'requested_m2z', 'collected_m2z', 'created_at')
    list_filter = ('reason',)
    search_fields = ('meeting_id',)
    ordering = ('-created_at',)
    readonly_fields = tuple(field.name for field in LivestreamChargeReview._meta.fields)


@admin.register(PpvParticipantRetirement)
class PpvParticipantRetirementAdmin(WebhookDeliveryAdmin):
    list_display = ('admission_id', 'reserved_minutes', 'next_attempt_at', 'retired_at', 'review_required_at')
    list_filter = ('review_required_at', 'retired_at')
    search_fields = ('admission__meeting_id',)
    ordering = ('next_attempt_at',)
    readonly_fields = tuple(field.name for field in PpvParticipantRetirement._meta.fields)


@admin.register(ProviderRoomCleanup)
class ProviderRoomCleanupAdmin(admin.ModelAdmin):
    list_display = (
        'provider_meeting_id', 'provider_title', 'creator', 'meeting_type',
        'start_id', 'status',
        'last_error', 'created_at',
    )
    list_filter = ('status', 'meeting_type')
    search_fields = (
        'provider_meeting_id', 'provider_title', 'creator__username',
        'last_error',
    )
    readonly_fields = (
        'id', 'creator_meeting', 'creator', 'meeting_type', 'provider_title',
        'price_per_minute', 'provider_meeting_id', 'provider_session_id',
        'start_id', 'status', 'attempts', 'next_attempt_at', 'lease_until',
        'lease_token', 'last_error', 'completed_at', 'created_at',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RecordingDelivery)
class RecordingDeliveryAdmin(admin.ModelAdmin):
    list_display = (
        'idempotency_key', 'creator', 'legacy_fallback', 'generic_file',
        'retry_count', 'next_retry_at', 'retry_exhausted_at', 'completed_at',
        'lease_token', 'lease_expires_at', 'processed_at',
    )
    list_select_related = ('creator', 'generic_file__owner')
    search_fields = (
        'idempotency_key', 'source_url_key', 'creator__username',
        'generic_file__owner__username',
    )
    ordering = ('-processed_at',)
    readonly_fields = (
        'idempotency_key', 'source_url_key', 'legacy_fallback', 'generic_file',
        'creator', 'meeting_pk', 'retry_count', 'first_failure_at',
        'next_retry_at', 'recovery_started_at', 'recovery_queued_at',
        'last_failure_status', 'retry_exhausted_at', 'stuck_alerted_at',
        'completed_at', 'lease_token', 'lease_expires_at', 'processed_at',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
