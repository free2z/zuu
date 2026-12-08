from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('kyc', '0009_userprofile_tax_form_classification')]
    operations = [
        migrations.RunSQL("SET LOCAL lock_timeout = '3s'", migrations.RunSQL.noop),
        migrations.AddField(model_name='userprofile', name='tax_form_version', field=models.PositiveBigIntegerField(default=0, db_default=0)),
        migrations.RunSQL(migrations.RunSQL.noop, "SET LOCAL lock_timeout = '3s'"),
    ]
