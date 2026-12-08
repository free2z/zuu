from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('events', '0017_alter_event_type'),
    ]

    operations = [
        # Atomic migrations restore this connection setting on commit or rollback.
        migrations.RunSQL("SET LOCAL lock_timeout = '3s'", reverse_sql=migrations.RunSQL.noop),
        migrations.AddField(
            model_name='event',
            name='provider_session_id',
            field=models.UUIDField(blank=True, editable=False, null=True),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, reverse_sql="SET LOCAL lock_timeout = '3s'"),
    ]
