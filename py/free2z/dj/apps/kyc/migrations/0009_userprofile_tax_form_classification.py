from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('kyc', '0008_alter_userprofile_additional_document_and_more')]
    operations = [
        migrations.RunSQL("SET LOCAL lock_timeout = '3s'", migrations.RunSQL.noop),
        migrations.AddField(
            model_name='userprofile', name='tax_form_classification',
            field=models.CharField(blank=True, default='', db_default='', max_length=16),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, "SET LOCAL lock_timeout = '3s'"),
    ]
