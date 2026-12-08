from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('dyte', '0021_ppv_credit_receipts')]

    operations = [
        # Atomic migrations restore this connection setting on commit or rollback.
        migrations.RunSQL("SET LOCAL lock_timeout = '3s'", reverse_sql=migrations.RunSQL.noop),
        migrations.AddField(
            model_name='creatormeeting',
            name='title',
            field=models.CharField(blank=True, db_default='', default='', max_length=255),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, reverse_sql="SET LOCAL lock_timeout = '3s'"),
    ]
