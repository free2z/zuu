from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("g12f", "0122_canonicalize_yue_languages")]

    operations = [
        # Atomic migrations restore this connection setting on commit or rollback.
        migrations.RunSQL("SET LOCAL lock_timeout = '3s'", reverse_sql=migrations.RunSQL.noop),
        migrations.AddField(
            model_name="zpage",
            name="language_detection_path",
            field=models.CharField(
                blank=True,
                choices=[("live", "Live"), ("batch", "Batch")],
                editable=False,
                max_length=8,
                null=True,
                help_text=(
                    "Detection entry point for the current detected label; "
                    "NULL means unknown or not detected."
                ),
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, reverse_sql="SET LOCAL lock_timeout = '3s'"),
    ]
