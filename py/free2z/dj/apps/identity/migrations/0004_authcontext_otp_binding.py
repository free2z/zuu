"""Additive only: legacy contexts cannot claim proof of the current factor.

No credential mutation during migrate or a mixed-fleet deployment. Deploy
all enforcement pods before the separately approved bounded token retirement.
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('identity', '0003_backfill_passwordless_identity_fallbacks')]
    operations = [
        # Atomic migrations restore this connection setting on commit or rollback.
        migrations.RunSQL("SET LOCAL lock_timeout = '3s'", reverse_sql=migrations.RunSQL.noop),
        migrations.AddField(
            model_name='authcontext', name='otp_binding',
            field=models.CharField(max_length=64, default='', db_default='', blank=True),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, reverse_sql="SET LOCAL lock_timeout = '3s'"),
    ]
