from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dyte', '0023_merge_produceractorclaim_ppv_credit_receipts'),
    ]

    operations = [
        migrations.CreateModel(
            name='SweepCursor',
            fields=[
                ('name', models.CharField(max_length=64, primary_key=True, serialize=False)),
                ('position', models.BigIntegerField(default=0)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
        ),
    ]
