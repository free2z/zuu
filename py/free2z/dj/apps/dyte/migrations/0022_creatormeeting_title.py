from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('dyte', '0021_ppv_credit_receipts')]

    operations = [
        migrations.AddField(
            model_name='creatormeeting',
            name='title',
            field=models.CharField(blank=True, db_default='', default='', max_length=255),
        ),
    ]
