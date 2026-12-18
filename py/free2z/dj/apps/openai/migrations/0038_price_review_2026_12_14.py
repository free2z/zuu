"""Record the 2026-12-14 official price review (#1291); reprice gpt-5.6-sol.

Every price class of every row below was re-checked against the providers'
official pages on 2026-12-14 (sources, per-class table and the repeatable
procedure: docs/free2z/ai-provider-catalog.md). One price changed:
gpt-5.6-sol's $4 / $20 promotion ended 2026-11-21, so the row carries the
standard $5 / $30 with no expiry. Rate card v5 (pricing 0008) prices the same.

* Alias rows only: a row pinned to another upstream snapshot keeps the cost
  the operator recorded for it, exactly as 0036 did.
* ``is_enabled`` is never touched. gpt-5.6-sol stays off (0036 staged it off)
  until an operator activates it; reviewed kill switches survive.
* Retired rows the review could not re-verify (gone from the current pricing
  pages) keep their 2026-11-07 review date. grok-build-0.1 reached end of life
  on 2026-11-19 (xAI release notes): its flags go off here too, so rollback
  images that predate its retirement entry do not offer it. Rollback never
  reactivates.

``REVIEWED`` is a frozen copy of ``seed_ai_models.LINEUP``'s prices minus
``PRICE_NOT_REVERIFIED`` at this commit; ``test_lineup_v3_migration`` pins it.
"""
from datetime import date
from decimal import Decimal

from django.db import migrations
from django.db.models import Q
from django.utils import timezone


REVIEWED_AT = date(2026, 12, 14)

# (provider, model, input, output) in USD per token.
REVIEWED = (('openai', 'gpt-4o', '0.0000025', '0.00001'),
 ('openai', 'gpt-6.1-sol', '0.000002', '0.00001'),
 ('openai', 'gpt-6.1-terra', '0.000001', '0.000005'),
 ('openai', 'gpt-6-astra', '0.00001', '0.00005'),
 ('openai', 'gpt-6-sol', '0.000002', '0.00001'),
 ('openai', 'gpt-6-luna', '0.0000001', '0.0000005'),
 ('openai', 'gpt-5.5', '0.000005', '0.00003'),
 ('openai', 'gpt-5.4', '0.0000025', '0.000015'),
 ('openai', 'gpt-5.6-sol', '0.000005', '0.00003'),
 ('openai', 'gpt-5.6-terra', '0.000002', '0.000012'),
 ('openai', 'gpt-5.6-luna', '0.0000002', '0.0000012'),
 ('openai', 'gpt-5.4-mini', '0.00000075', '0.0000045'),
 ('openai', 'gpt-5.4-nano', '0.0000002', '0.00000125'),
 ('openai', 'gpt-5.2', '0.00000175', '0.000014'),
 ('openai', 'gpt-5.1', '0.00000125', '0.00001'),
 ('openai', 'gpt-4.1', '0.000002', '0.000008'),
 ('openai', 'gpt-4.1-mini', '0.0000004', '0.0000016'),
 ('openai', 'gpt-4o-mini', '0.00000015', '0.0000006'),
 ('anthropic', 'claude-opus-4-7', '0.000005', '0.000025'),
 ('anthropic', 'claude-opus-4-6', '0.000005', '0.000025'),
 ('anthropic', 'claude-opus-4-5', '0.000005', '0.000025'),
 ('anthropic', 'claude-sonnet-4-6', '0.000003', '0.000015'),
 ('anthropic', 'claude-fable-5-1', '0.00001', '0.00005'),
 ('anthropic', 'claude-opus-5-5', '0.000004', '0.00002'),
 ('anthropic', 'claude-sonnet-5-5', '0.000002', '0.00001'),
 ('anthropic', 'claude-haiku-5-5', '0.0000001', '0.0000005'),
 ('anthropic', 'claude-fable-5', '0.00001', '0.00005'),
 ('anthropic', 'claude-opus-5', '0.000005', '0.000025'),
 ('anthropic', 'claude-opus-4-8', '0.000005', '0.000025'),
 ('anthropic', 'claude-sonnet-5', '0.000002', '0.00001'),
 ('anthropic', 'claude-haiku-4-5', '0.000001', '0.000005'),
 ('xai', 'grok-4.20-0309-reasoning', '0.00000125', '0.0000025'),
 ('xai', 'grok-4.20-0309-non-reasoning', '0.00000125', '0.0000025'),
 ('xai', 'grok-4.7', '0.000002', '0.000006'),
 ('xai', 'grok-4.6', '0.000002', '0.000006'),
 ('xai', 'grok-4.5', '0.000002', '0.000006'),
 ('xai', 'grok-4.3', '0.00000125', '0.0000025'),
 ('kimi', 'kimi-k3', '0.000003', '0.000015'),
 ('kimi', 'kimi-k2.6', '0.00000095', '0.000004'))


# End of life 2026-11-19: https://docs.grok.com/developers/release-notes
RETIRED = (("xai", "grok-build-0.1"),)


def review(apps, schema_editor):
    rows = apps.get_model("openai", "AIModel").objects.using(schema_editor.connection.alias)
    now = timezone.now()
    for provider, model, input_price, output_price in REVIEWED:
        rows.filter(provider=provider, model=model).filter(
            Q(provider_model_id="") | Q(provider_model_id=model)
        ).update(
            input_price=Decimal(input_price), output_price=Decimal(output_price),
            price_checked_at=REVIEWED_AT, price_valid_until=None, updated_at=now,
        )
    for provider, model in RETIRED:
        rows.filter(provider=provider).filter(
            Q(model=model) | Q(provider_model_id=model)
        ).update(is_enabled=False, is_ga=False, updated_at=now)


class Migration(migrations.Migration):
    dependencies = [("openai", "0037_retirement_inventory")]
    operations = [
        migrations.RunSQL("SET LOCAL lock_timeout = '5s'; SET LOCAL statement_timeout = '60s';",
                          migrations.RunSQL.noop),
        migrations.RunPython(review, migrations.RunPython.noop),
    ]
