"""POST /api/tuzis/subscribe/{username} charges only a price the fan sent.

The rule is the one POST /api/tuzis/subscribe-confirmed/{username} has always
had. What differs is the replay: this route's older receipts were made by
requests that carried no price, so a key that already completed still answers
with its receipt when the retry carries none.
"""
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import close_old_connections, connection
from django.utils import timezone
from rest_framework.test import APIClient

from dj.apps.events.models import Event
from dj.apps.g12f.models import Creator, Subscription
from dj.apps.tuzis import views as tuzis_views
from dj.apps.tuzis.models import IdempotencyKey
from dj.apps.tuzis.test_safe_money_contracts import (
    balance,
    legacy_subscribe,
)


@pytest.fixture
def pair(creator_factory):
    return (
        creator_factory(tuzis=Decimal("100")),
        creator_factory(tuzis=Decimal("0"), member_price=Decimal("10")),
    )


def new_key():
    return str(uuid.uuid4())


def assert_nothing_happened(fan, star, key=None):
    assert balance(fan) == Decimal("100")
    assert balance(star) == Decimal("0")
    assert not Subscription.objects.filter(fan=fan, star=star).exists()
    assert not Event.objects.filter(type__startswith="SUBSCRIPTION").exists()
    if key is not None:
        assert not IdempotencyKey.objects.filter(user=fan, key=key).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("keyed", [True, False])
@pytest.mark.parametrize("price", [None, "", "ten", "-1", "10.5", "1000000"])
def test_a_new_purchase_needs_a_valid_price(pair, keyed, price):
    fan, star = pair
    key = new_key() if keyed else None

    response = legacy_subscribe(fan, star, raw_key=key, price=price)

    assert response.status_code == 400, response.content
    assert response.data["code"] == "invalid_request"
    assert "expected_price" in response.data["error"]
    assert_nothing_happened(fan, star, key)

    # Same answer as the confirmed route.
    client = APIClient()
    client.force_authenticate(user=fan)
    confirmed = client.post(
        f"/api/tuzis/subscribe-confirmed/{star.username}",
        {} if price is None else {"expected_price": price}, format="json",
        HTTP_IDEMPOTENCY_KEY=new_key())
    assert confirmed.status_code == 400
    assert confirmed.data == response.data


@pytest.mark.django_db
def test_an_empty_post_is_refused(pair):
    fan, star = pair
    client = APIClient()
    client.force_authenticate(user=fan)

    response = client.post(f"/api/tuzis/subscribe/{star.username}")

    assert response.status_code == 400, response.content
    assert response.data["code"] == "invalid_request"
    assert_nothing_happened(fan, star)


@pytest.mark.django_db
def test_the_refused_key_buys_once_the_price_is_sent(pair):
    fan, star = pair
    key = new_key()
    assert legacy_subscribe(
        fan, star, raw_key=key, price=None).status_code == 400

    response = legacy_subscribe(fan, star, raw_key=key, price="10")

    assert response.status_code == 200, response.content
    assert response.data["charged"] is True
    assert response.data["replayed"] is False
    assert balance(fan) == Decimal("90")
    assert balance(star) == Decimal("10")


@pytest.mark.django_db
@pytest.mark.parametrize("keyed", [True, False])
@pytest.mark.parametrize("current", ["9", "11", "0"])
def test_a_changed_price_is_refused_with_the_current_one(pair, keyed, current):
    fan, star = pair
    Creator.objects.filter(pk=star.pk).update(member_price=Decimal(current))
    key = new_key() if keyed else None

    response = legacy_subscribe(fan, star, raw_key=key, price="10")

    assert response.status_code == 409, response.content
    assert response.data["code"] == "price_changed"
    assert response.data["current_price"] == current
    assert_nothing_happened(fan, star, key)

    accepted = legacy_subscribe(fan, star, raw_key=key, price=current)
    assert accepted.status_code == 200, accepted.content
    assert balance(fan) == Decimal("100") - Decimal(current)


@pytest.mark.django_db
def test_a_changed_price_is_refused_inside_the_debounce_window(pair):
    fan, star = pair
    assert legacy_subscribe(
        fan, star, raw_key=new_key(), price="10").status_code == 200
    Creator.objects.filter(pk=star.pk).update(member_price=Decimal("20"))

    response = legacy_subscribe(fan, star, raw_key=new_key(), price="10")

    assert response.status_code == 409, response.content
    assert response.data["code"] == "price_changed"
    assert balance(fan) == Decimal("90")


@pytest.mark.django_db
def test_the_price_also_sets_the_renewal_ceiling(pair):
    fan, star = pair

    assert legacy_subscribe(
        fan, star, raw_key=new_key(), price="10").status_code == 200

    assert Subscription.objects.get(
        fan=fan, star=star).max_price == Decimal("10")


@pytest.mark.django_db
def test_a_free_membership_is_confirmed_with_zero(pair):
    fan, star = pair
    Creator.objects.filter(pk=star.pk).update(member_price=0)

    response = legacy_subscribe(fan, star, raw_key=new_key(), price="0")

    assert response.status_code == 200, response.content
    assert balance(fan) == Decimal("100")
    assert Subscription.objects.get(fan=fan, star=star).expires > timezone.now()


@pytest.mark.django_db
@pytest.mark.parametrize("first_route", ["legacy", "confirmed"])
def test_a_completed_key_replays_without_a_price(pair, first_route):
    """A retry from a client that never sent a price still learns the truth."""
    fan, star = pair
    key = new_key()
    if first_route == "legacy":
        first = legacy_subscribe(fan, star, raw_key=key, price="10")
    else:
        client = APIClient()
        client.force_authenticate(user=fan)
        first = client.post(
            f"/api/tuzis/subscribe-confirmed/{star.username}",
            {"expected_price": "10"}, format="json", HTTP_IDEMPOTENCY_KEY=key)
    assert first.status_code == 200, first.content
    # Past the debounce, and at another price: only the receipt can answer.
    Subscription.objects.filter(fan=fan, star=star).update(
        last_charged_at=timezone.now() - timedelta(hours=1))
    Creator.objects.filter(pk=star.pk).update(member_price=Decimal("20"))

    replay = legacy_subscribe(fan, star, raw_key=key, price=None)

    assert replay.status_code == 200, replay.content
    assert replay.data["replayed"] is True
    assert replay.data["expires"] == first.data["expires"]
    assert balance(fan) == Decimal("90")


@pytest.mark.django_db
def test_an_unfinished_key_without_a_price_is_still_undecided(pair):
    """400 would say "nothing was charged"; the first request may be charging."""
    fan, star = pair
    key = new_key()
    IdempotencyKey.objects.create(
        scope=f"{tuzis_views.LEGACY_SUBSCRIBE_SCOPE}:{star.pk}",
        user=fan, key=key)

    response = legacy_subscribe(fan, star, raw_key=key, price=None)

    assert response.status_code == 409, response.content
    assert balance(fan) == Decimal("100")


@pytest.mark.django_db
def test_creator_id_must_be_the_creator_in_the_url(pair, creator_factory):
    fan, star = pair
    other = creator_factory(member_price=Decimal("10"))

    refused = legacy_subscribe(
        fan, star, raw_key=new_key(), price="10", creator_id=other.pk)
    assert refused.status_code == 409, refused.content
    assert refused.data["code"] == "creator_changed"
    assert_nothing_happened(fan, star)

    accepted = legacy_subscribe(
        fan, star, raw_key=new_key(), price="10", creator_id=star.pk)
    assert accepted.status_code == 200, accepted.content


@pytest.mark.django_db
def test_an_unchargeable_creator_keeps_its_own_answers(pair):
    """The price check comes after these, so they read the same as before."""
    fan, star = pair
    Creator.objects.filter(pk=star.pk).update(member_price=-1)
    unpriced = legacy_subscribe(fan, star, raw_key=new_key(), price=None)
    assert unpriced.status_code == 400
    assert unpriced.data == {"error": "Creator did not set member price"}

    Creator.objects.filter(pk=star.pk).update(member_price=10, is_active=False)
    inactive = legacy_subscribe(fan, star, raw_key=new_key(), price=None)
    assert inactive.status_code == 404


@pytest.mark.django_db(transaction=True)
def test_a_price_edited_while_the_request_runs_is_refused(pair, monkeypatch):
    """The price in force at the charge counts, not the one first read."""
    fan, star = pair
    read_price = threading.Event()
    price_edited = threading.Event()
    real = tuzis_views._recent_subscription_snapshot

    def pause_after_the_view_read_the_creator(*args):
        read_price.set()
        assert price_edited.wait(timeout=20)
        return real(*args)

    monkeypatch.setattr(
        tuzis_views, "_recent_subscription_snapshot",
        pause_after_the_view_read_the_creator)

    def buy():
        try:
            return legacy_subscribe(fan, star, raw_key=new_key(), price="10")
        finally:
            close_old_connections()
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(buy)
        assert read_price.wait(timeout=20)
        Creator.objects.filter(pk=star.pk).update(member_price=Decimal("90"))
        price_edited.set()
        response = future.result(timeout=30)

    assert response.status_code == 409, response.content
    assert response.data["code"] == "price_changed"
    assert response.data["current_price"] == "90"
    assert_nothing_happened(fan, star)


@pytest.mark.django_db
def test_the_published_contract_names_the_price():
    from drf_spectacular.generators import SchemaGenerator

    schema = SchemaGenerator().get_schema(request=None, public=True)
    legacy = schema["paths"]["/api/tuzis/subscribe/{username}"]["post"]
    confirmed = schema["paths"][
        "/api/tuzis/subscribe-confirmed/{username}"]["post"]
    assert legacy["requestBody"] == confirmed["requestBody"]
    assert legacy["requestBody"]["required"] is True
    component = legacy["requestBody"]["content"]["application/json"][
        "schema"]["$ref"].rsplit("/", 1)[-1]
    assert "expected_price" in schema["components"]["schemas"][
        component]["required"]
    conflict = legacy["responses"]["409"]["content"]["application/json"][
        "schema"]["properties"]
    assert "current_price" in conflict
    assert "`price_changed`" in conflict["code"]["description"]
