"""The lineup (official review 2026-12-14, #1291): official prices, caps, the mirror.

Three records must agree and this file is where they meet:

* ``seed_ai_models.LINEUP`` (what the seed command and the rate card derive
  from),
* migration ``0036_seed_lineup_v4`` (its frozen copy) with the prices of
  ``0038_price_review_2026_12_14`` applied (what prod gets), and
* the providers' OFFICIAL figures, written out HERE by hand from the pages
  named in ``seed_ai_models`` so the code is checked against the provider
  rather than against itself.

Plus the long-context guard: every model whose provider bills a higher tier
above an input threshold has its window capped so that the x1.15 tokenizer
safety factor still lands under the threshold.
"""
import importlib
from datetime import datetime, timezone as datetime_timezone
from decimal import Decimal

import pytest
from django.apps import apps
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.utils import timezone

from f2z.ai.providers import ANTHROPIC, KIMI, OPENAI, XAI, model_is_retired

from .management.commands import seed_ai_models as seed
from .models import AIModel

MIGRATION = importlib.import_module("dj.apps.openai.migrations.0036_seed_lineup_v4")
REVIEW = importlib.import_module("dj.apps.openai.migrations.0038_price_review_2026_12_14")
CAP_MIGRATION = importlib.import_module("dj.apps.openai.migrations.0030_cap_gpt41_window")

def _seed_historical_lineup():
    # Applied migrations use historical models, never the live save policy.
    state = MigrationLoader(connection).project_state([("openai", "0036_seed_lineup_v4")])
    MIGRATION.seed(state.apps, None)


# USD per 1M tokens: (input, cached read, cache write, output). Fetched
# 2026-12-14 from https://developers.openai.com/api/docs/pricing.md (Standard,
# "Short context" columns; cache write = the "30m write" column, the adapter's
# default retention). gpt-5.6-sol's $4/$20 promotion ended 2026-11-21; this is
# its standard price. Cache writes: 1.25x on GPT-5.6 and later; older rows
# publish no write price (= input here). gpt-5, gpt-5-mini, gpt-5-nano,
# gpt-4.1-nano, o3, o4-mini, o3-mini and o1 are retired and gone from the page:
# their 2026-11-07 figures are history, not re-verified.
OPENAI_OFFICIAL = {
    "gpt-6.1-terra": ("1", "0.05", "1.25", "5"),
    "gpt-6-astra": ("10", "1", "12.5", "50"),
    "gpt-6.1-sol": ("2", "0.10", "2.5", "10"),
    "gpt-6-sol": ("2", "0.20", "2.5", "10"),
    "gpt-6-luna": ("0.10", "0.01", "0.125", "0.50"),
    "gpt-5.6-sol": ("5", "0.50", "6.25", "30"),
    "gpt-5.6-terra": ("2", "0.20", "2.5", "12"),
    "gpt-5.6-luna": ("0.20", "0.02", "0.25", "1.20"),
    "gpt-5.5": ("5", "0.50", "5", "30"),
    "gpt-5.4": ("2.50", "0.25", "2.50", "15"),
    "gpt-5.4-mini": ("0.75", "0.075", "0.75", "4.50"),
    "gpt-5.4-nano": ("0.20", "0.02", "0.20", "1.25"),
    "gpt-5.2": ("1.75", "0.175", "1.75", "14"),
    "gpt-5.1": ("1.25", "0.125", "1.25", "10"),
    "gpt-5": ("1.25", "0.125", "1.25", "10"),
    "gpt-5-mini": ("0.25", "0.025", "0.25", "2"),
    "gpt-5-nano": ("0.05", "0.005", "0.05", "0.40"),
    "gpt-4.1": ("2", "0.50", "2", "8"),
    "gpt-4.1-mini": ("0.40", "0.10", "0.40", "1.60"),
    "gpt-4.1-nano": ("0.10", "0.025", "0.10", "0.40"),
    "gpt-4o": ("2.50", "1.25", "2.50", "10"),
    "gpt-4o-mini": ("0.15", "0.075", "0.15", "0.60"),
    "o3": ("2", "0.50", "2", "8"),
    "o4-mini": ("1.10", "0.275", "1.10", "4.40"),
    "o3-mini": ("1.10", "0.55", "1.10", "4.40"),
    "o1": ("15", "7.50", "15", "60"),
}
# https://platform.claude.com/docs/en/about-claude/pricing.md, 2026-12-14:
# (input, cache read, 5m write, 1h write, output). Haiku 5.5 is its
# <=100,000-token tier (its window is capped below that tier).
ANTHROPIC_OFFICIAL = {
    "claude-opus-4-7": ("5", "0.50", "6.25", "10", "25"),
    "claude-opus-4-6": ("5", "0.50", "6.25", "10", "25"),
    "claude-opus-4-5": ("5", "0.50", "6.25", "10", "25"),
    "claude-sonnet-4-6": ("3", "0.30", "3.75", "6", "15"),
    "claude-fable-5-1": ("10", "0.25", "12.5", "20", "50"),
    "claude-fable-5": ("10", "1", "12.5", "20", "50"),
    "claude-opus-5-5": ("4", "0.20", "5", "8", "20"),
    "claude-opus-5": ("5", "0.50", "6.25", "10", "25"),
    "claude-sonnet-5-5": ("2", "0.10", "2.50", "4", "10"),
    "claude-haiku-5-5": ("0.10", "0.01", "0.125", "0.20", "0.50"),
    "claude-opus-4-8": ("5", "0.50", "6.25", "10", "25"),
    "claude-sonnet-5": ("2", "0.20", "2.50", "4", "10"),
    "claude-haiku-4-5": ("1", "0.10", "1.25", "2", "5"),
}
# https://docs.grok.com/developers/pricing.md, 2026-12-14 (< 200k prompt
# tokens): (input, cached, output). grok-build-0.1 reached end of life
# 2026-11-19 and left the page: its 2026-11-07 figures are history.
XAI_OFFICIAL = {
    "grok-4.20-0309-reasoning": ("1.25", "0.20", "2.50"),
    "grok-4.20-0309-non-reasoning": ("1.25", "0.20", "2.50"),
    "grok-build-0.1": ("1", "0.20", "2"),
    "grok-4.7": ("2", "0.50", "6"),
    "grok-4.6": ("2", "0.50", "6"),
    "grok-4.5": ("2", "0.30", "6"),
    "grok-4.3": ("1.25", "0.20", "2.50"),
}
# https://platform.kimi.ai/docs/pricing/chat, 2026-12-14:
# (input, cache hit, 5m write, 1h write, output). K3 publishes both write
# tiers; K2 publishes no write price (= input).
KIMI_OFFICIAL = {
    "kimi-k3": ("3", "0.30", "3", "6", "15"),
    "kimi-k2.6": ("0.95", "0.16", "0.95", "0.95", "4"),
}

# Provider long-context thresholds (input tokens) and which rows they bind.
OPENAI_THRESHOLD = 272_000
OPENAI_TIERED = {"gpt-6.1-terra", "gpt-6-astra", "gpt-6.1-sol", "gpt-6-sol", "gpt-6-luna", "gpt-5.6-sol",
                 "gpt-5.6-terra", "gpt-5.6-luna", "gpt-5.5", "gpt-5.4"}
XAI_THRESHOLD = 200_000
SAFETY = Decimal("1.15")  # DEFAULT_SAFETY_FACTOR_BPS

NUSD = 1_000_000_000


def _usd_per_mtok(usd_per_token):
    return Decimal(usd_per_token) * 1_000_000


def _lineup():
    return {m: row for _, m, *_ in seed.LINEUP for row in [next(r for r in seed.LINEUP if r[1] == m)]}


def _card():
    return {r["model_id"]: r for r in seed.rate_card_rows()}


# ---------------------------------------------------------------- prices


@pytest.mark.parametrize("model", sorted(OPENAI_OFFICIAL))
def test_openai_lineup_and_card_carry_the_official_price(model):
    inp, cached, write, out = (Decimal(x) for x in OPENAI_OFFICIAL[model])
    row = _lineup()[model]
    assert row[0] == OPENAI
    assert _usd_per_mtok(row[3]) == inp and _usd_per_mtok(row[4]) == out
    card = _card()[model]
    assert card["input_nusd_per_mtok"] == inp * NUSD
    assert card["cached_input_nusd_per_mtok"] == cached * NUSD
    assert card["cache_write_5m_nusd_per_mtok"] == write * NUSD
    assert card["cache_write_1h_nusd_per_mtok"] == write * NUSD
    assert card["output_nusd_per_mtok"] == out * NUSD
    assert card["image_nusd"] == 0 and card["tool_call_nusd"] == 0 and card["min_charge_2z"] == 1


@pytest.mark.parametrize("model", sorted(ANTHROPIC_OFFICIAL))
def test_anthropic_lineup_and_card_carry_the_official_price(model):
    inp, cached, w5, w1h, out = (Decimal(x) for x in ANTHROPIC_OFFICIAL[model])
    row = _lineup()[model]
    assert row[0] == ANTHROPIC
    assert _usd_per_mtok(row[3]) == inp and _usd_per_mtok(row[4]) == out
    card = _card()[model]
    assert (card["input_nusd_per_mtok"], card["cached_input_nusd_per_mtok"],
            card["cache_write_5m_nusd_per_mtok"], card["cache_write_1h_nusd_per_mtok"],
            card["output_nusd_per_mtok"]) == tuple(x * NUSD for x in (inp, cached, w5, w1h, out))


@pytest.mark.parametrize("model", sorted(XAI_OFFICIAL))
def test_xai_lineup_and_card_carry_the_official_price(model):
    inp, cached, out = (Decimal(x) for x in XAI_OFFICIAL[model])
    row = _lineup()[model]
    assert row[0] == XAI
    assert _usd_per_mtok(row[3]) == inp and _usd_per_mtok(row[4]) == out
    card = _card()[model]
    assert card["input_nusd_per_mtok"] == inp * NUSD
    assert card["cached_input_nusd_per_mtok"] == cached * NUSD
    # Verified 2026-12-14: xAI caches automatically and bills non-cached
    # prompt tokens at the full input price; it publishes no write surcharge
    # and no TTL tier (docs.grok.com prompt-caching "Usage & pricing").
    assert card["cache_write_5m_nusd_per_mtok"] == card["cache_write_1h_nusd_per_mtok"] == inp * NUSD
    assert card["output_nusd_per_mtok"] == out * NUSD


@pytest.mark.parametrize("model", sorted(KIMI_OFFICIAL))
def test_kimi_lineup_and_card_carry_the_official_price(model):
    inp, cached, w5, w1h, out = (Decimal(x) for x in KIMI_OFFICIAL[model])
    row = _lineup()[model]
    assert row[0] == KIMI
    assert _usd_per_mtok(row[3]) == inp and _usd_per_mtok(row[4]) == out
    card = _card()[model]
    assert (card["input_nusd_per_mtok"], card["cached_input_nusd_per_mtok"],
            card["cache_write_5m_nusd_per_mtok"], card["cache_write_1h_nusd_per_mtok"],
            card["output_nusd_per_mtok"]) == tuple(x * NUSD for x in (inp, cached, w5, w1h, out))


def test_the_lineup_is_exactly_the_audited_set():
    assert {m for _, m, *_ in seed.LINEUP} == (
        set(OPENAI_OFFICIAL) | set(ANTHROPIC_OFFICIAL) | set(XAI_OFFICIAL) | set(KIMI_OFFICIAL))
    assert len(seed.LINEUP) == len({m for _, m, *_ in seed.LINEUP})


def test_gpt_4o_is_untouched_and_still_the_default():
    """The ¡AHA! app is live on it; nothing about its row may move."""
    row = _lineup()["gpt-4o"]
    assert row == (OPENAI, "gpt-4o", "GPT-4o", "0.0000025", "0.00001", 128000, 8192, 16384, 200, True)
    assert row[8] == max(r[8] for r in seed.LINEUP)
    assert _card()["gpt-4o"] == {
        "model_id": "gpt-4o", "input_nusd_per_mtok": 2_500_000_000,
        "cached_input_nusd_per_mtok": 1_250_000_000, "cache_write_5m_nusd_per_mtok": 2_500_000_000,
        "cache_write_1h_nusd_per_mtok": 2_500_000_000, "output_nusd_per_mtok": 10_000_000_000,
        "image_nusd": 0, "tool_call_nusd": 0, "min_charge_2z": 1,
    }


# ------------------------------------------------------ long-context caps


@pytest.mark.parametrize("model", sorted(OPENAI_TIERED))
def test_openai_tiered_models_are_capped_under_the_threshold(model):
    window = _lineup()[model][5]
    assert window == seed.OPENAI_TIERED_CONTEXT_CAP
    assert window * SAFETY < OPENAI_THRESHOLD
    assert _lineup()[model][7] <= window, "ceiling fits the capped window"


def test_openai_flat_models_keep_their_documented_window():
    for model, row in _lineup().items():
        if row[0] == OPENAI and model not in OPENAI_TIERED:
            assert row[5] in (128000, 200000, 400000, 1047576), model


@pytest.mark.parametrize("model", sorted(XAI_OFFICIAL))
def test_xai_models_are_capped_under_the_threshold(model):
    window = _lineup()[model][5]
    assert window == seed.XAI_TIERED_CONTEXT_CAP
    assert window * SAFETY < XAI_THRESHOLD


def test_the_cap_is_a_real_control():
    """Negative control for the two tests above: the threshold minus one
    token would NOT survive the safety factor."""
    assert (OPENAI_THRESHOLD - 1) * SAFETY >= OPENAI_THRESHOLD
    assert (XAI_THRESHOLD - 1) * SAFETY >= XAI_THRESHOLD


# ------------------------------------------------------------ the mirror


def _reviewed_lineup():
    """0036's frozen LINEUP with 0038's reviewed prices applied."""
    prices = {(p, m): (i, o) for p, m, i, o in REVIEW.REVIEWED}
    return [(p, m, name, *prices.get((p, m), (i, o)), *rest)
            for p, m, name, i, o, *rest in MIGRATION.LINEUP]


def test_the_migration_mirrors_the_lineup_exactly():
    assert [tuple(r) for r in _reviewed_lineup()] == [tuple(r) for r in seed.LINEUP]
    assert set(MIGRATION.STRUCTURED_OUTPUT_MODELS) == set(seed.STRUCTURED_OUTPUT_MODELS)
    assert MIGRATION.DEFAULT_MARKUP == seed.DEFAULT_MARKUP
    assert MIGRATION.GENERIC_SYSTEM_MESSAGE == seed.GENERIC_SYSTEM_MESSAGE
    assert set(MIGRATION.POLICY_DISABLED_PROVIDERS) == set(seed.DISABLED_PROVIDERS)


def test_the_review_covers_every_row_except_the_unverifiable_retired_ones():
    reviewed = {(p, m) for p, m, *_ in REVIEW.REVIEWED}
    assert len(reviewed) == len(REVIEW.REVIEWED)
    assert reviewed == {(p, m) for p, m, *_ in seed.LINEUP if m not in seed.PRICE_NOT_REVERIFIED}
    assert REVIEW.REVIEWED_AT == seed.PRICE_CHECKED_AT
    for provider, model in REVIEW.RETIRED:
        assert model in seed.PRICE_NOT_REVERIFIED
        assert model_is_retired(provider, model)
    for model in seed.PRICE_NOT_REVERIFIED:
        provider = next(p for p, m, *_ in seed.LINEUP if m == model)
        assert model_is_retired(provider, model), (
            f"{model}: an unverified price is only acceptable on a retired row")
    assert seed.PRICE_VALID_UNTIL == {}, "no time-limited price on the reviewed card"


def test_structured_output_is_declared_for_every_openai_row_and_nothing_else():
    assert seed.STRUCTURED_OUTPUT_MODELS == frozenset((OPENAI, m) for m in OPENAI_OFFICIAL)


@pytest.mark.django_db
def test_the_migration_seeds_new_rows_reprices_old_ones_and_keeps_narrower_windows():
    AIModel.objects.all().delete()
    # A pre-existing gpt-5.6-luna at v2's price, with an operator kill switch
    # and an operator-narrowed window; a pinned snapshot row too.
    luna = AIModel.objects.create(
        provider=OPENAI, model="gpt-5.6-luna", display_name="old", system_message="s",
        input_price=Decimal("0.000001"), output_price=Decimal("0.000006"),
        max_tokens=100_000, max_output_tokens=16384, max_response_tokens=128000,
        is_ga=True, is_enabled=False, order=1,
    )
    pinned = AIModel.objects.create(
        provider=OPENAI, model="gpt-5.5", display_name="pinned", system_message="s",
        provider_model_id="gpt-5.5-2026-04-23",
        max_tokens=400_000, max_output_tokens=16384, max_response_tokens=128000,
    )
    stamp = timezone.now() - timezone.timedelta(days=1)
    AIModel.objects.update(updated_at=stamp)
    _seed_historical_lineup()
    rows = {r.model: r for r in AIModel.objects.all()}
    assert set(rows) == {m for _, m, *_ in seed.LINEUP}
    luna.refresh_from_db()
    assert (luna.input_price, luna.output_price) == (Decimal("0.0000002"), Decimal("0.0000012"))
    assert luna.max_tokens == 100_000, "an operator-narrowed window is kept"
    assert luna.max_response_tokens == 100_000 and luna.max_output_tokens == 16384, (
        "the ceiling is clamped to the kept window so the catalogue still accepts the row")
    assert luna.catalogue_max_output_tokens <= luna.context_window
    assert luna.is_enabled is False, "an operator kill switch survives"
    assert luna.supports_structured_output is True and luna.updated_at > stamp
    pinned.refresh_from_db()
    assert pinned.supports_structured_output is False, "0024's alias-only rule"
    assert pinned.max_tokens == 236_000, "a window ABOVE the cap is lowered to it"
    # A pinned snapshot keeps the cost the operator recorded for it (the
    # model default here), not the alias price -- and is therefore excluded
    # by the cost floor until a card prices the snapshot.
    assert (pinned.input_price, pinned.output_price) == (Decimal("0.0000015"), Decimal("0.000002"))
    astra = rows["gpt-6-astra"]
    assert astra.is_enabled and astra.is_ga and astra.supports_structured_output
    assert astra.max_tokens == 236_000 and astra.markup == Decimal("1.5")
    assert (astra.supports_tools, astra.supports_vision, astra.supports_reasoning) == (False, False, False)
    kimi = rows["kimi-k3"]
    assert kimi.is_enabled is False and kimi.is_ga is False, "policy-disabled provider lands off"
    assert rows["claude-sonnet-5"].input_price == Decimal("0.000002")
    # Idempotent: a second run changes nothing.
    snapshot = list(AIModel.objects.order_by("model").values_list(
        "model", "input_price", "output_price", "max_tokens", "is_enabled", "is_ga",
        "supports_structured_output"))
    _seed_historical_lineup()
    assert list(AIModel.objects.order_by("model").values_list(
        "model", "input_price", "output_price", "max_tokens", "is_enabled", "is_ga",
        "supports_structured_output")) == snapshot


@pytest.mark.django_db
def test_the_seed_command_agrees_with_the_migration(monkeypatch):
    from io import StringIO

    from django.core.management import call_command
    from f2z.ai import retirements

    class ReviewedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            # The seed applies cutoffs that have since passed. This check is
            # that the command still reproduces the frozen migrations, so the
            # clock sits after the cohorts they retire (October 23 in 0031,
            # grok-build-0.1 on November 19 in 0038) and before the next one
            # (December 11), which only the runtime guard enforces.
            return datetime(2026, 11, 20, tzinfo=datetime_timezone.utc)

    monkeypatch.setattr(retirements, "datetime", ReviewedClock)
    AIModel.objects.all().delete()
    _seed_historical_lineup()
    CAP_MIGRATION.cap(apps, None)
    retirement = importlib.import_module("dj.apps.openai.migrations.0031_retire_october_2026_models")
    from types import SimpleNamespace
    retirement.retire(apps, SimpleNamespace(connection=connection))
    REVIEW.review(apps, SimpleNamespace(connection=connection))
    before = list(AIModel.objects.order_by("model").values_list(
        "model", "input_price", "output_price", "max_tokens", "max_output_tokens",
        "max_response_tokens", "order", "is_ga", "is_enabled", "supports_structured_output"))
    call_command("seed_ai_models", stdout=StringIO())
    after = list(AIModel.objects.order_by("model").values_list(
        "model", "input_price", "output_price", "max_tokens", "max_output_tokens",
        "max_response_tokens", "order", "is_ga", "is_enabled", "supports_structured_output"))
    assert after == before


@pytest.mark.django_db
def test_the_public_model_list_fits_on_one_page(settings, api_client):
    """ZUULI's picker reads page one of ``GET /api/ai/models/``; every keyed,
    discovered row must be on it (the default page size was 12)."""
    settings.OPENAI_API_KEY = "sk-test"
    AIModel.objects.all().delete()
    _seed_historical_lineup()
    response = api_client.get("/api/ai/models/")
    assert response.status_code == 200
    openai_rows = [m for p, m, *_ in seed.LINEUP
                   if p == OPENAI and not model_is_retired(p, m) and m != "gpt-5.6-sol"]
    assert response.data["count"] == len(openai_rows)
    assert len(response.data["results"]) == len(openai_rows)
    assert response.data["next"] is None
    assert response.data["results"][0]["model"] == "gpt-4o", "the safe default stays first"


# gpt-4.1 goes through the fence only at gpt-4o's class: a sellable window of
# at most 128000 (a refunded sent-but-no-head call is then ~$0.26, not ~$1.80)
# and an output ceiling of at most 16384 (a reply that fits the 300 s deadline).
GPT41_FENCE_WINDOW = 128_000
GPT41_FENCE_OUTPUT = 16_384




def _fence_violations(allowed, rows):
    """Why ``allowed`` must not ship, given ``rows`` (model -> django_lineup
    tuple, i.e. what the ``AIModel`` row and so the signed catalogue hold).
    Empty means the fence is sound."""
    found = []
    openai_rows = {m for p, m, *_ in seed.LINEUP if p == OPENAI}
    found += [f"{m}: not an OpenAI lineup row" for m in sorted(allowed - openai_rows)]
    found += [f"{m}: not on the card" for m in sorted(allowed - set(_card()))]
    if allowed and "gpt-4o" not in allowed:
        found.append("gpt-4o: missing (a live app depends on it)")
    for model in sorted(allowed & openai_rows):
        # Not a reasoning row ('s signed set, and 0029's timeout rule),
        # and a non-reasoning ceiling (reasoning rows carry 128000/100000).
        if (OPENAI, model) in seed.REASONING_EFFORT_LEVELS or seed.is_silent_reasoning(OPENAI, model):
            found.append(f"{model}: a reasoning row")
        if rows[model][7] > 32768:
            found.append(f"{model}: a reasoning-class output ceiling")
    if "gpt-4.1" in allowed:
        window, output = rows["gpt-4.1"][5], rows["gpt-4.1"][7]
        if window > GPT41_FENCE_WINDOW or output > GPT41_FENCE_OUTPUT:
            found.append(f"gpt-4.1: admitted at {window}/{output}, over "
                         f"{GPT41_FENCE_WINDOW}/{GPT41_FENCE_OUTPUT}")
    return found


def _django_rows():
    return {r[1]: tuple(r) for r in seed.django_lineup()}




def test_the_fence_check_refuses_an_uncapped_gpt_4_1():
    """Negative control: the documented 1M / 32K gpt-4.1 row (LINEUP's own
    figures, what 0026 seeded) must NOT pass the fence, nor must a row
    capped on only one of the two axes."""
    documented = _lineup()
    assert documented["gpt-4.1"][5:8] == (1047576, 8192, 32768)
    fence = {"gpt-4o", "gpt-4.1"}
    assert _fence_violations(fence, documented) == [
        "gpt-4.1: admitted at 1047576/32768, over 128000/16384"]
    capped = _django_rows()
    assert _fence_violations(fence, capped) == []
    for index, value in ((5, 128_001), (7, 16_385)):
        row = list(capped["gpt-4.1"])
        row[index] = value
        assert _fence_violations(fence, {**capped, "gpt-4.1": tuple(row)}), index
    #...and a fence without gpt-4.1 never consults its row.
    assert _fence_violations({"gpt-4o"}, documented) == []


def test_only_gpt_4_1_is_capped_and_the_migration_mirrors_the_seed():
    assert seed.GATEWAY_FENCE_CAPS == {(OPENAI, "gpt-4.1"): {
        "max_tokens": CAP_MIGRATION.CAP_WINDOW, "max_response_tokens": CAP_MIGRATION.CAP_RESPONSE}}
    assert (CAP_MIGRATION.CAP_WINDOW, CAP_MIGRATION.CAP_RESPONSE) == (
        GPT41_FENCE_WINDOW, GPT41_FENCE_OUTPUT)
    assert (CAP_MIGRATION.DOCUMENTED_WINDOW, CAP_MIGRATION.DOCUMENTED_RESPONSE) == (
        _lineup()["gpt-4.1"][5], _lineup()["gpt-4.1"][7])
    django_rows = _django_rows()
    assert django_rows["gpt-4.1"][5:8] == (128000, 8192, 16384)
    for model, row in _lineup().items():
        if model != "gpt-4.1":
            assert django_rows[model] == row, model
    # Worst refunded input at the cap, USD: the same order as gpt-4o's.
    usd = lambda m, w: Decimal(_lineup()[m][3]) * w  # noqa: E731
    assert usd("gpt-4.1", CAP_MIGRATION.CAP_WINDOW) <= usd("gpt-4o", 128000)


@pytest.mark.django_db
def test_0030_caps_gpt_4_1_keeps_a_narrower_row_and_reverses():
    AIModel.objects.all().delete()
    _seed_historical_lineup()
    other = AIModel.objects.get(model="gpt-4.1-mini")
    before_other = (other.max_tokens, other.max_output_tokens, other.max_response_tokens)
    narrowed = AIModel.objects.create(
        provider=OPENAI, model="gpt-4.1", display_name="n", system_message="s",
        provider_model_id="gpt-4.1-2025-04-14",
        max_tokens=50_000, max_output_tokens=8192, max_response_tokens=32768,
    )
    CAP_MIGRATION.cap(apps, None)
    row = AIModel.objects.get(model="gpt-4.1", provider_model_id="")
    assert (row.max_tokens, row.max_output_tokens, row.max_response_tokens) == (128000, 8192, 16384)
    assert (row.context_window, row.catalogue_max_output_tokens) == (128000, 16384)
    narrowed.refresh_from_db()
    assert (narrowed.max_tokens, narrowed.max_response_tokens) == (50_000, 16384)
    other.refresh_from_db()
    assert (other.max_tokens, other.max_output_tokens, other.max_response_tokens) == before_other
    CAP_MIGRATION.uncap(apps, None)
    row.refresh_from_db()
    assert (row.max_tokens, row.max_response_tokens) == (1047576, 32768)
    narrowed.refresh_from_db()
    assert narrowed.max_tokens == 50_000, "reverse leaves an operator-narrowed row alone"


@pytest.mark.django_db
def test_the_seed_command_keeps_pinned_costs_and_narrow_windows_like_0026():
    """`seed_ai_models` is what an operator runs by hand; it must not undo
    what 0026 protects."""
    from io import StringIO

    from django.core.management import call_command

    AIModel.objects.all().delete()
    pinned = AIModel.objects.create(
        provider=OPENAI, model="gpt-4.1", display_name="ft", system_message="s",
        provider_model_id="ft:gpt-4.1:acme::abc123",
        input_price=Decimal("0.000004"), output_price=Decimal("0.000016"),
        max_tokens=1_047_576, max_output_tokens=8192, max_response_tokens=32768,
    )
    narrowed = AIModel.objects.create(
        provider=OPENAI, model="gpt-5.5", display_name="n", system_message="s",
        max_tokens=50_000, max_output_tokens=16384, max_response_tokens=128000,
    )
    call_command("seed_ai_models", stdout=StringIO())
    pinned.refresh_from_db()
    assert (pinned.input_price, pinned.output_price) == (Decimal("0.000004"), Decimal("0.000016"))
    narrowed.refresh_from_db()
    assert narrowed.max_tokens == 50_000
    assert narrowed.max_response_tokens == 50_000 and narrowed.max_output_tokens == 16384
    assert narrowed.input_price == Decimal("0.000005"), "an unpinned row takes the lineup price"


def test_the_budget_count_never_undercounts_the_models_tokenizer():
    """`count_prompt_tokens` is the max over the shipped encodings: a string
    o200k_base splits finer than cl100k_base must count at o200k's number,
    whatever model name is passed."""
    import tiktoken

    from dj.apps.openai.models import BUDGET_ENCODINGS, count_prompt_tokens, num_tokens_from_messages

    assert set(BUDGET_ENCODINGS) == {"cl100k_base", "o200k_base"}
    messages = [{"role": "user", "content": " className " * 1000}]
    o200k = len(tiktoken.get_encoding("o200k_base").encode(messages[0]["content"]))
    cl100k = len(tiktoken.get_encoding("cl100k_base").encode(messages[0]["content"]))
    assert o200k > cl100k * 1.15, "the premise: the margin alone does not cover it"
    for model in ("gpt-5.4", "gpt-6-astra", "gpt-3.5-turbo", "claude-sonnet-5", "grok-4.5"):
        assert count_prompt_tokens(messages, model) >= o200k + 6, model
    #...and the legacy single-encoding count (unchanged callers) is the
    # smaller cl100k number the budget used to be checked against.
    assert num_tokens_from_messages(messages) < count_prompt_tokens(messages, "gpt-5.4")
    assert num_tokens_from_messages(messages) <= cl100k + 8


@pytest.mark.django_db
def test_the_price_review_reprices_aliases_and_keeps_switches_and_pins():
    """0038: the reviewed price and date land on alias rows; a pinned
    snapshot keeps its recorded cost; no kill switch is turned on; a retired
    row keeps its old review date and grok-build-0.1 is switched off."""
    from types import SimpleNamespace

    AIModel.objects.all().delete()
    _seed_historical_lineup()
    sol = AIModel.objects.get(provider=OPENAI, model="gpt-5.6-sol")
    assert (sol.input_price, sol.output_price) == (Decimal("0.000004"), Decimal("0.00002"))
    assert sol.price_valid_until is not None and not sol.is_enabled
    AIModel.objects.filter(model="gpt-5.4").update(provider_model_id="gpt-5.4-2026-03-05")
    AIModel.objects.filter(model="gpt-4o").update(is_enabled=False)
    build = AIModel.objects.get(model="grok-build-0.1")
    assert build.is_enabled and build.is_ga
    REVIEW.review(apps, SimpleNamespace(connection=connection))
    REVIEW.review(apps, SimpleNamespace(connection=connection))  # idempotent
    rows = {r.model: r for r in AIModel.objects.all()}
    sol = rows["gpt-5.6-sol"]
    assert (sol.input_price, sol.output_price) == (Decimal("0.000005"), Decimal("0.00003"))
    assert sol.price_valid_until is None and sol.price_checked_at == REVIEW.REVIEWED_AT
    assert sol.is_enabled is False, "activation stays an operator decision"
    assert rows["gpt-4o"].is_enabled is False and rows["gpt-4o"].price_checked_at == REVIEW.REVIEWED_AT
    pinned = rows["gpt-5.4"]
    assert pinned.price_checked_at != REVIEW.REVIEWED_AT, "a pinned snapshot is not the reviewed alias"
    for model in seed.PRICE_NOT_REVERIFIED:
        assert rows[model].price_checked_at == seed.PRICE_NOT_REVERIFIED[model], model
    assert rows["grok-build-0.1"].is_enabled is False and rows["grok-build-0.1"].is_ga is False
    for provider, model, input_price, output_price in REVIEW.REVIEWED:
        if model == "gpt-5.4":
            continue
        row = rows[model]
        assert (row.input_price, row.output_price) == (Decimal(input_price), Decimal(output_price))
        assert row.price_checked_at == REVIEW.REVIEWED_AT
