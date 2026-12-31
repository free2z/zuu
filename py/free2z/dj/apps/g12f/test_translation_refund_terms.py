"""Which refund terms a translation is sold and settled under.

The server records its own version on every charge and settles a failure under
that record. A purchase may name the version its screen displayed; naming any
other is refused before a debit. A charge from before the server recorded this
settles as it was sold.
"""
import uuid
from decimal import Decimal

import pytest

from dj.apps.g12f.models import zPage
from dj.apps.g12f.test_translation_parallel_bulk import (  # noqa: F401
    bulk_buy, dedicated_lane, jobs_url, quote as bulk_quote,
)
from dj.apps.g12f.test_translation_settlement import (  # noqa: F401 (fixtures)
    BODY, LEGACY_CLIENT, Provider, ai_model, balance, buy, client_for,
    deferred, keyed_provider, make_page, quote_url, record_for,
    roomy_ceilings, run_job, translate_url,
)
from dj.apps.g12f.translation import charges, service, settlement
from dj.apps.tuzis.models import IdempotencyKey

CURRENT = settlement.METERED_POLICY_VERSION


@pytest.fixture
def owner(creator_factory, settings):
    # The first change of the article is already billable, so one is enough.
    settings.ZPAGE_TRANSLATION_FORGIVEN_MUTATIONS = 0
    return creator_factory(tuzis=Decimal("500"))


@pytest.fixture
def page(owner, ai_model):  # noqa: F811
    return make_page(owner)


def owner_edits_while_it_runs(monkeypatch, owner, page):
    """The owner saves the article through the API after provider work ran."""
    def edit():
        saved = client_for(owner).patch(
            f"/api/zpage/{page.free2zaddr}/",
            {"content": BODY + "\n\nEdited while the job ran.\n"},
            format="json",
        )
        assert saved.status_code == 200, saved.data

    monkeypatch.setattr(service, "stream_chat", Provider(mutate=edit))


def set_recorded_terms(response, value):
    """The charge as a release that kept the client's own value recorded it."""
    row = IdempotencyKey.objects.get(
        scope=charges.SCOPE, response_body__job_id=response.data["job_id"])
    if value is LEGACY_CLIENT:
        row.response_body.pop("settlement_policy")
    else:
        row.response_body["settlement_policy"] = value
    row.save(update_fields=["response_body"])


@pytest.mark.django_db
def test_the_quotes_publish_the_terms_a_purchase_is_recorded_under(owner, page):
    client = client_for(owner)
    for quoted in (
        client.get(quote_url(page)).data,
        bulk_quote(client, page, ["es", "fr"]),
    ):
        assert quoted["settlement_policy"] == CURRENT
        assert quoted["refund_terms"] == settlement.refund_terms(CURRENT)


def test_the_summary_states_the_one_exception_only_where_it_applies():
    assert "exception" in settlement.refund_terms(CURRENT)
    assert "never more than the price" in settlement.refund_terms(CURRENT)
    for earlier in (None, 0):
        assert settlement.refund_terms(earlier) == (
            "Refunded in full if the translation fails.")


@pytest.mark.django_db
@pytest.mark.parametrize("sent", [LEGACY_CLIENT, CURRENT])
def test_the_server_records_its_terms_and_settles_under_them(
    owner, page, deferred, monkeypatch, sent,  # noqa: F811
):
    before = balance(owner)
    response = buy(client_for(owner), page, settlement_policy=sent)
    assert response.status_code == 202, response.data
    assert response.data["settlement_policy"] == CURRENT
    assert response.data["refund_terms"] == settlement.refund_terms(CURRENT)

    owner_edits_while_it_runs(monkeypatch, owner, page)
    run_job(response)

    body = record_for(response)
    assert body["status"] == charges.SETTLED
    billed, charged = Decimal(body["billed"]), Decimal(body["charged"])
    assert 0 < billed <= charged
    assert Decimal(body["refunded"]) == charged - billed
    assert balance(owner) == before - billed


@pytest.mark.django_db
def test_a_failure_that_is_not_the_buyers_is_still_refunded_in_full(
    owner, page, deferred, monkeypatch,  # noqa: F811
):
    before = balance(owner)
    response = buy(client_for(owner), page, settlement_policy=LEGACY_CLIENT)
    monkeypatch.setattr(service, "stream_chat", Provider(fail_after=0))
    run_job(response)

    body = record_for(response)
    assert body["status"] == charges.REFUNDED
    assert body["refunded"] == body["charged"]
    assert balance(owner) == before


@pytest.mark.django_db
@pytest.mark.parametrize("sent", [0, CURRENT + 1])
def test_a_purchase_naming_other_terms_is_refused_before_any_charge(
    owner, page, deferred, sent,  # noqa: F811
):
    before = balance(owner)

    single = buy(client_for(owner), page, settlement_policy=sent)
    batch = bulk_buy(client_for(owner), page, ["es", "fr"], policy=sent)

    for refused in (single, batch):
        assert refused.status_code == 409, refused.data
        assert refused.data["code"] == "settlement_policy_changed"
        assert refused.data["settlement_policy"] == CURRENT
    assert balance(owner) == before
    assert deferred == []
    # Neither key is spent: nothing happened under it.
    assert not IdempotencyKey.objects.filter(user=owner).exists()


@pytest.mark.django_db
def test_a_batch_records_the_servers_terms_on_every_job(
    owner, page, deferred,  # noqa: F811
):
    response = bulk_buy(client_for(owner), page, ["es", "fr"])
    assert response.status_code == 202, response.data
    assert [
        (job["settlement_policy"], job["refund_terms"])
        for job in response.data["jobs"]
    ] == [(CURRENT, settlement.refund_terms(CURRENT))] * 2


@pytest.mark.django_db
def test_a_retry_replays_its_purchase_after_the_terms_move(
    owner, page, deferred, monkeypatch,  # noqa: F811
):
    """The check comes after the claim, so a paid purchase stays replayable."""
    client = client_for(owner)
    quote = client.get(quote_url(page)).data
    body = {
        "expected_price": quote["price"],
        "source_digest": quote["source_digest"],
        "settlement_policy": CURRENT,
    }
    headers = {"HTTP_IDEMPOTENCY_KEY": str(uuid.uuid4())}
    batch = bulk_buy(client, page, ["fr"], policy=CURRENT)
    first = client.post(translate_url(page), body, format="json", **headers)
    assert (first.status_code, batch.status_code) == (202, 202)
    after = balance(owner)

    monkeypatch.setattr(settlement, "METERED_POLICY_VERSION", CURRENT + 1)
    again = client.post(translate_url(page), body, format="json", **headers)
    batch_again = client.post(
        jobs_url(page),
        {
            "items": [{
                "language": "fr", "expected_price": batch.prices["fr"]}],
            "source_digest": quote["source_digest"],
            "settlement_policy": CURRENT,
        },
        format="json", HTTP_IDEMPOTENCY_KEY=batch.idempotency_key,
    )

    assert again.status_code == 202, again.data
    assert again.data["replayed"] is True
    assert again.data["job_id"] == first.data["job_id"]
    assert batch_again.status_code == 202, batch_again.data
    assert batch_again.data["replayed"] is True
    assert balance(owner) == after


@pytest.mark.django_db
@pytest.mark.parametrize("recorded", [None, LEGACY_CLIENT, 0])
def test_a_charge_from_before_the_server_recorded_terms_keeps_its_full_refund(
    owner, page, deferred, monkeypatch, recorded,  # noqa: F811
):
    before = balance(owner)
    response = buy(client_for(owner), page)
    set_recorded_terms(response, recorded)
    status = client_for(owner).get(translate_url(page))
    assert status.data["refund_terms"] == settlement.refund_terms(None)

    owner_edits_while_it_runs(monkeypatch, owner, page)
    run_job(response)

    body = record_for(response)
    assert body["fault"] == settlement.REQUEST
    assert body["metered_cost"] > 0
    assert body["status"] == charges.REFUNDED
    assert body["billed"] == "0.000"
    assert balance(owner) == before


@pytest.mark.django_db
def test_an_earlier_charge_that_named_the_current_terms_settles_under_them(
    owner, page, deferred, monkeypatch,  # noqa: F811
):
    before = balance(owner)
    response = buy(client_for(owner), page)
    set_recorded_terms(response, CURRENT)

    owner_edits_while_it_runs(monkeypatch, owner, page)
    run_job(response)

    body = record_for(response)
    assert body["status"] == charges.SETTLED
    assert balance(owner) == before - Decimal(body["billed"])


@pytest.mark.django_db
def test_settling_twice_moves_the_refund_once(
    owner, page, deferred, monkeypatch,  # noqa: F811
):
    response = buy(client_for(owner), page, settlement_policy=LEGACY_CLIENT)
    owner_edits_while_it_runs(monkeypatch, owner, page)
    run_job(response)
    settled = balance(owner)
    record = IdempotencyKey.objects.get(
        scope=charges.SCOPE, response_body__job_id=response.data["job_id"])

    assert charges.refund(record.pk, code="abandoned") is False
    run_job(response)
    assert balance(owner) == settled
    assert zPage.objects.filter(pk=page.pk).exists()
