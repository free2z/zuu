"""Usernames kept for the account that stopped using them (``g12f.usernames``)."""
from django.conf import settings
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone


class UsernameHold(models.Model):
    """One name an account renamed away from, reserved for it until a date.

    Written only by :func:`dj.apps.g12f.usernames.record_rename`, in the same
    transaction as the rename. A row whose ``held_until`` has passed reserves
    nothing and is deleted by the hourly ``g12f.release_deleted_usernames``.
    Staff free a name early by deleting its row in the admin.

    A deleted account needs no row for the name it had: that one stays on the
    account itself (``account_deletion.USERNAME_RESERVATION``).
    """

    # No database constraint: creating the table then takes no lock on the
    # account table, and a release that does not know this model can still
    # delete an account. A row left behind that way lapses like any other.
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name="username_holds", db_constraint=False,
    )
    username = models.CharField(max_length=150)
    released_at = models.DateTimeField(default=timezone.now)
    held_until = models.DateTimeField(db_index=True)

    class Meta:
        constraints = [
            # Case-insensitive, like ``creator_username_ci_unique``.
            models.UniqueConstraint(
                Lower("username"), name="g12f_username_hold_ci_unique",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.username} until {self.held_until:%Y-%m-%d}"
