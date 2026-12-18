from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('kyc', '0010_userprofile_tax_form_version')]

    # 0009/0010 declare defaults for fresh installs. These statements also
    # repair databases that applied those migrations before the defaults were
    # persistent. AlterField would see the corrected historical state and skip
    # the database change. Keep the defaults on reversal for older workers.
    operations = [
        migrations.RunSQL(
            "SET LOCAL lock_timeout = '3s';"
            "ALTER TABLE kyc_userprofile ALTER COLUMN tax_form_classification SET DEFAULT '';"
            "ALTER TABLE kyc_userprofile ALTER COLUMN tax_form_version SET DEFAULT 0;",
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
