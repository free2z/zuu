"""Tests for the emails API auth boundary, against real Postgres.

``AddEmailView`` was the one view in the app with neither ``permission_classes``
nor an ``is_authenticated`` guard: anonymous ``POST /api/emails/add`` hit
``Email.objects.get_or_create(user=AnonymousUser)`` → ``ValueError`` → 500.
"""
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from dj.apps.emails.models import Email
from dj.apps.identity.models import AuthContext


@pytest.mark.django_db
def test_add_email_rejects_anonymous(api_client):
    response = api_client.post(
        "/api/emails/add", {"email": "attacker@example.com"}, format="json"
    )
    assert response.status_code in (401, 403), response.content


# --- DELETE /api/emails/delete ----------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("confirmed", [True, False])
def test_removing_an_address_needs_a_recent_sign_in(
    confirmed, creator_factory, recent_login,
):
    user = creator_factory()
    row = Email.objects.create(
        user=user,
        email="owner@example.com",
        token="token",
        expires_at=timezone.now() + timedelta(hours=1),
        confirmed_at=timezone.now() if confirmed else None,
    )
    epoch = user.kt_account_epoch
    client = APIClient()
    client.force_authenticate(user=user)

    refused = client.delete("/api/emails/delete")

    assert refused.status_code == 401, refused.content
    assert refused.json()["code"] == "insufficient_user_authentication"
    assert "insufficient_user_authentication" in refused["WWW-Authenticate"]
    user.refresh_from_db()
    assert user.kt_account_epoch == epoch
    assert Email.objects.filter(pk=row.pk).exists()

    # The same request succeeds once this session has just signed in.
    recent_login(client, user)
    removed = client.delete("/api/emails/delete")

    assert removed.status_code == 204, removed.content
    assert not Email.objects.filter(pk=row.pk).exists()


@pytest.mark.django_db
def test_removing_an_address_refuses_a_sign_in_older_than_the_window(
    creator_factory, recent_login,
):
    user = creator_factory()
    Email.objects.create(
        user=user,
        email="owner@example.com",
        token="token",
        expires_at=timezone.now() + timedelta(hours=1),
        confirmed_at=timezone.now(),
    )
    client = APIClient()
    recent_login(client, user)
    AuthContext.objects.filter(creator=user).update(
        auth_time=timezone.now() - timedelta(minutes=6),
    )

    refused = client.delete("/api/emails/delete")

    assert refused.status_code == 401, refused.content
    assert Email.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_removing_an_address_that_is_not_there_is_a_404(creator_factory):
    client = APIClient()
    client.force_authenticate(user=creator_factory())

    assert client.delete("/api/emails/delete").status_code == 404
