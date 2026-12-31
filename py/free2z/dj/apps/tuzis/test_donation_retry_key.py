"""POST /api/tuzis/donate/{username} with and without an Idempotency-Key.

One key is one donation, on this route and on /donate-idempotent/ alike: they
write one shared receipt. A request without the header stays an independent
donation, because clients that never send one are still installed.
"""
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from dj.apps.events.models import Event
from dj.apps.g12f.models import Creator
from dj.apps.tuzis.models import IdempotencyKey, STALE_CLAIM
from dj.apps.tuzis.test_money_atomicity import balance, run_concurrently
from dj.apps.tuzis.views import DONATION_SCOPE


def new_key():
    return str(uuid.uuid4())


def donate(fan, username, key=None, *, route="donate", client=None, **body):
    if client is None:
        client = APIClient()
        client.force_authenticate(user=Creator.objects.get(pk=fan.pk))
    headers = {"HTTP_IDEMPOTENCY_KEY": key} if key is not None else {}
    return client.post(
        f"/api/tuzis/{route}/{username}",
        {"amount": 10, **body}, format="json", **headers,
    )


@pytest.fixture
def pair(creator_factory):
    return (
        creator_factory(tuzis=Decimal("100")),
        creator_factory(tuzis=Decimal("0")),
    )


def notices(star):
    return Event.objects.filter(payee=star).count()


@pytest.mark.django_db
def test_a_retry_with_the_same_key_moves_one_donation(pair):
    fan, star = pair
    key = new_key()

    first = donate(fan, star.username, key)
    again = donate(fan, star.username, key)

    assert first.status_code == again.status_code == 200
    # The scalar this route has always answered with, not the receipt object.
    assert first.data == again.data == "90.000"
    assert (balance(fan), balance(star)) == (Decimal("90"), Decimal("10"))
    assert notices(star) == 2  # one sent, one received


@pytest.mark.django_db
def test_a_replay_reports_the_balance_the_donor_has_now(pair):
    fan, star = pair
    key = new_key()
    assert donate(fan, star.username, key).data == "90.000"
    assert donate(fan, star.username, new_key(), amount=5).data == "85.000"

    assert donate(fan, star.username, key).data == "85.000"
    assert balance(fan) == Decimal("85")


@pytest.mark.django_db
@pytest.mark.parametrize("routes", [
    ("donate", "donate-idempotent"),
    ("donate-idempotent", "donate"),
])
def test_one_key_is_one_donation_across_both_donation_routes(pair, routes):
    fan, star = pair
    key = new_key()

    answers = [
        donate(fan, star.username, key, route=route) for route in routes
    ]

    assert [answer.status_code for answer in answers] == [200, 200]
    assert (balance(fan), balance(star)) == (Decimal("90"), Decimal("10"))
    receipt = next(a.data for a in answers if isinstance(a.data, dict))
    assert receipt["charged"] == "10.000"
    assert receipt["replayed"] is (routes[1] == "donate-idempotent")


@pytest.mark.django_db
@pytest.mark.parametrize("routes", [
    ("donate", "donate-idempotent"),
    ("donate-idempotent", "donate"),
])
@pytest.mark.parametrize("spellings, hidden", [
    ((False, "false"), False),
    (("False", False), False),
    ((None, "FALSE"), False),
    ((True, "true"), True),
    (("TRUE", True), True),
])
def test_a_retry_replays_on_the_other_route_however_anon_is_spelled(
    pair, routes, spellings, hidden,
):
    """``None`` stands for a request that leaves the field out."""
    fan, star = pair
    key = new_key()

    answers = [
        donate(fan, star.username, key, route=route,
               **({} if anon is None else {"anon": anon}))
        for route, anon in zip(routes, spellings, strict=True)
    ]

    assert [answer.status_code for answer in answers] == [200, 200]
    assert (balance(fan), balance(star)) == (Decimal("90"), Decimal("10"))
    received = Event.objects.get(payee=star, type="DONATION_RECEIVED")
    assert (received.contributor is None) is hidden


@pytest.mark.django_db
@pytest.mark.parametrize("route", ["donate", "donate-idempotent"])
@pytest.mark.parametrize("anon", ["yes", "", "1", 1, 0, None, [], {"a": 1}])
def test_any_other_anon_is_refused_alike_on_both_routes(pair, route, anon):
    fan, star = pair
    key = new_key()

    refused = donate(fan, star.username, key, route=route, anon=anon)

    assert refused.status_code == 400
    assert refused.data == {
        "code": "invalid_request", "error": "anon must be true or false."}
    assert balance(fan) == Decimal("100")
    assert not IdempotencyKey.objects.filter(key=key).exists()


@pytest.mark.django_db
def test_a_form_post_spells_anon_as_text(pair):
    fan, star = pair
    client = APIClient()
    client.force_authenticate(user=fan)
    for anon, hidden in (("true", True), ("False", False), ("", False)):
        key = new_key()
        for route in ("donate", "donate-idempotent"):
            response = client.post(
                f"/api/tuzis/{route}/{star.username}",
                {"amount": "10", "anon": anon}, format="multipart",
                HTTP_IDEMPOTENCY_KEY=key,
            )
            assert response.status_code == 200, response.content
        received = Event.objects.filter(
            payee=star, type="DONATION_RECEIVED").latest("pk")
        assert (received.contributor is None) is hidden
    assert balance(star) == Decimal("30")


@pytest.mark.django_db
@pytest.mark.parametrize("change", [{"amount": 11}, {"anon": True}])
def test_a_key_is_bound_to_the_donation_it_was_first_sent_with(pair, change):
    fan, star = pair
    key = new_key()
    assert donate(fan, star.username, key).status_code == 200

    changed = donate(fan, star.username, key, **change)

    assert changed.status_code == 409
    assert changed.data["code"] == "idempotency_mismatch"
    assert (balance(fan), balance(star)) == (Decimal("90"), Decimal("10"))


@pytest.mark.django_db
def test_a_key_is_bound_to_its_recipient(pair, creator_factory):
    fan, star = pair
    other = creator_factory(tuzis=Decimal("0"))
    key = new_key()
    assert donate(fan, star.username, key).status_code == 200

    response = donate(fan, other.username, key)

    assert response.status_code == 409
    assert balance(other) == Decimal("0")
    assert balance(fan) == Decimal("90")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("routes", [
    ("donate",) * 4,
    ("donate", "donate-idempotent") * 2,
])
def test_simultaneous_requests_under_one_key_move_one_donation(pair, routes):
    fan, star = pair
    key = new_key()

    results = run_concurrently(
        lambda i: donate(
            fan, star.username, key, route=routes[i]).status_code,
        n=4,
    )

    assert 200 in results
    assert set(results) <= {200, 409}, results
    assert (balance(fan), balance(star)) == (Decimal("90"), Decimal("10"))
    assert notices(star) == 2
    # Whatever a 409 meant at the time, the same key now replays the receipt.
    assert donate(fan, star.username, key).status_code == 200
    assert balance(fan) == Decimal("90")


@pytest.mark.django_db
def test_a_donation_that_fails_part_way_moves_nothing_and_frees_its_key(
    pair, monkeypatch,
):
    fan, star = pair
    key = new_key()
    real = Event.objects.create

    def fail_second_notice(*args, **kwargs):
        if kwargs["type"] == "DONATION_RECEIVED":
            raise RuntimeError("event write failed")
        return real(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(Event.objects, "create", fail_second_notice)
        with pytest.raises(RuntimeError):
            donate(fan, star.username, key)

    assert (balance(fan), balance(star)) == (Decimal("100"), Decimal("0"))
    assert notices(star) == 0
    assert not IdempotencyKey.objects.filter(user=fan, key=key).exists()

    assert donate(fan, star.username, key).status_code == 200
    assert (balance(fan), balance(star)) == (Decimal("90"), Decimal("10"))


@pytest.mark.django_db
def test_a_refusal_for_balance_does_not_spend_the_key(pair):
    fan, star = pair
    key = new_key()

    refused = donate(fan, star.username, key, amount=101)
    assert refused.status_code == 402
    assert refused.data["code"] == "insufficient_funds"

    Creator.objects.filter(pk=fan.pk).update(tuzis=Decimal("101"))
    assert donate(fan, star.username, key, amount=101).data == "0.000"
    assert balance(star) == Decimal("101")


@pytest.mark.django_db
def test_an_unfinished_request_is_undecided_until_its_claim_goes_stale(pair):
    fan, star = pair
    key = new_key()
    # The row a worker leaves when it stops between the claim and the money.
    IdempotencyKey.objects.create(scope=DONATION_SCOPE, user=fan, key=key)

    waiting = donate(fan, star.username, key)
    assert waiting.status_code == 409
    assert waiting.data["code"] == "request_in_progress"
    assert balance(fan) == Decimal("100")

    IdempotencyKey.objects.filter(user=fan, key=key).update(
        created_at=timezone.now() - STALE_CLAIM - timedelta(minutes=1))
    assert donate(fan, star.username, key).status_code == 200
    assert donate(fan, star.username, key).status_code == 200
    assert balance(fan) == Decimal("90")


@pytest.mark.django_db
@pytest.mark.parametrize("change", ["rename", "deactivate"])
def test_a_retry_replays_after_the_recipient_changes(pair, change):
    fan, star = pair
    username, key = star.username, new_key()
    assert donate(fan, username, key).status_code == 200
    if change == "rename":
        star.username = "a-later-name"
        star.save(update_fields=["username"])
    else:
        star.is_active = False
        star.save(update_fields=["is_active"])

    assert donate(fan, username, key).data == "90.000"
    assert balance(star) == Decimal("10")
    # A new donation to that address is still a 404.
    assert donate(fan, username, new_key()).status_code == 404
    assert balance(fan) == Decimal("90")


@pytest.mark.django_db
@pytest.mark.parametrize("key", ["", "   ", "not-a-uuid", str(uuid.uuid1())])
def test_a_header_that_is_not_a_uuid4_is_refused(pair, key):
    fan, star = pair
    response = donate(fan, star.username, key)
    assert response.status_code == 400
    assert response.data["code"] == "invalid_idempotency_key"
    assert (balance(fan), balance(star)) == (Decimal("100"), Decimal("0"))


@pytest.mark.django_db
@pytest.mark.parametrize("body, status", [
    ({"amount": "nope"}, 400), ({"amount": 0.5}, 400), ({"amount": -3}, 400),
])
def test_an_invalid_amount_claims_no_key(pair, body, status):
    fan, star = pair
    key = new_key()
    assert donate(fan, star.username, key, **body).status_code == status
    assert not IdempotencyKey.objects.filter(key=key).exists()


@pytest.mark.django_db
def test_a_keyed_donation_to_oneself_is_refused(pair):
    fan, _star = pair
    assert donate(fan, fan.username, new_key()).status_code == 400
    assert balance(fan) == Decimal("100")


@pytest.mark.django_db
def test_fractional_amounts_stay_accepted_on_this_route(pair):
    fan, star = pair
    assert donate(fan, star.username, new_key(), amount="2.5").data == "97.500"
    assert donate(fan, star.username, amount="2.5").data == "95.000"
    assert balance(star) == Decimal("5")


@pytest.mark.django_db
def test_two_donations_without_a_key_are_two_donations(pair):
    """Equal donations in a row are normal; only a key marks a retry."""
    fan, star = pair
    assert donate(fan, star.username).data == "90.000"
    assert donate(fan, star.username).data == "80.000"
    assert balance(star) == Decimal("20")
    assert not IdempotencyKey.objects.filter(user=fan).exists()
