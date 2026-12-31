from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db import transaction

from dj.apps.ktauth.credentials import end_all_credentials
from dj.apps.ktauth.epoch import EVENT_TOTP_DISABLED, EVENT_TOTP_ENABLED

from .models import OTPSecret


def _lock_account(user_id):
    """Account before factor, the order of :func:`dj.apps.otp.utils.lock_factor`."""
    return get_user_model().objects.select_for_update().get(pk=user_id)


@admin.register(OTPSecret)
class OTPSecretAdmin(admin.ModelAdmin):
    exclude = ("secret",)
    readonly_fields = ("user", "created_at", "last_used_at")
    list_display = ["user", "is_active", "created_at", "last_used_at"]
    search_fields = ['user__username']

    def lookup_allowed(self, lookup, value, request=None):
        # Excluding the seed from the form and list does not stop Django from
        # filtering on local model fields. Secret predicates are an oracle for
        # view-only staff, so reject exact and transformed lookups alike.
        if lookup.split("__", 1)[0] == "secret":
            return False
        return super().lookup_allowed(lookup, value, request)

    def has_add_permission(self, request):
        # The seed is required to create a usable OTPSecret, but it must never
        # be rendered by the admin form.
        return False

    # Staff turning a factor on or off follows the self-service rule.

    def save_model(self, request, obj, form, change):
        with transaction.atomic():
            account = _lock_account(obj.user_id)
            super().save_model(request, obj, form, change)
            if 'is_active' in form.changed_data:
                end_all_credentials(
                    account,
                    EVENT_TOTP_ENABLED if obj.is_active else EVENT_TOTP_DISABLED,
                )

    def delete_model(self, request, obj):
        with transaction.atomic():
            account, was_active = _lock_account(obj.user_id), obj.is_active
            super().delete_model(request, obj)
            if was_active:
                end_all_credentials(account, EVENT_TOTP_DISABLED)

    def delete_queryset(self, request, queryset):
        # The "delete selected" action, which does not call delete_model.
        with transaction.atomic():
            accounts = [
                (_lock_account(user_id), was_active) for user_id, was_active
                in queryset.order_by('user_id').values_list('user_id', 'is_active')
            ]
            super().delete_queryset(request, queryset)
            for account, was_active in accounts:
                if was_active:
                    end_all_credentials(account, EVENT_TOTP_DISABLED)
