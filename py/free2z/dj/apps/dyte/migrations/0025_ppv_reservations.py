import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models


from ._ppv_hold_sql import SQL, REVERSE


class Migration(migrations.Migration):

    dependencies = [
        ('dyte', '0024_sweepcursor'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='LivestreamChargeReview',
            fields=[
                ('webhook', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, primary_key=True, serialize=False, to='dyte.webhookdelivery')),
                ('reason', models.CharField(max_length=32)),
                ('meeting_id', models.CharField(max_length=64)),
                ('provider_session_id', models.UUIDField()),
                ('joined_at', models.DateTimeField()),
                ('left_at', models.DateTimeField()),
                ('historical_admission_id', models.UUIDField(null=True)),
                ('requested_m2z', models.PositiveBigIntegerField(null=True)),
                ('collected_m2z', models.PositiveBigIntegerField(default=0)),
                ('created_at', models.DateTimeField(db_default=django.db.models.functions.datetime.Now())),
            ],
        ),
        migrations.CreateModel(
            name='PpvParticipantRetirement',
            fields=[
                ('admission', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, primary_key=True, serialize=False, to='dyte.ppvcreditadmission')),
                ('reserved_minutes', models.PositiveSmallIntegerField(default=30)),
                ('joined_at', models.DateTimeField(null=True)),
                ('next_attempt_at', models.DateTimeField(db_index=True)),
                ('attempts', models.PositiveIntegerField(default=0)),
                ('retired_at', models.DateTimeField(null=True)),
                ('review_required_at', models.DateTimeField(null=True)),
            ],
        ),
        migrations.RemoveConstraint(
            model_name='ppvcreditadmission',
            name='dyte_ppv_credit_offer',
        ),
        migrations.AddField(
            model_name='ppvcreditadmission',
            name='hold_id',
            field=models.UUIDField(null=True, unique=True),
        ),
        migrations.AddField(
            model_name='ppvcreditdelivery',
            name='collection_reason',
            field=models.CharField(default='historical', max_length=24),
        ),
        migrations.AddField(
            model_name='ppvcreditdelivery',
            name='uncollected_m2z',
            field=models.PositiveBigIntegerField(default=0),
        ),
        migrations.AlterField(
            model_name='ppvcreditadmission',
            name='pricing_version',
            field=models.PositiveSmallIntegerField(default=2),
        ),
        migrations.AddConstraint(
            model_name='ppvcreditadmission',
            constraint=models.CheckConstraint(condition=models.Q(('price_per_minute__gt', 0), models.Q(models.Q(('hold_id__isnull', True), ('pricing_version', 1)), models.Q(('hold_id__isnull', False), ('pricing_version', 2)), _connector='OR'), models.Q(('host', models.F('viewer')), _negated=True)), name='dyte_ppv_credit_offer'),
        ),
        migrations.AddField(
            model_name='livestreamchargereview',
            name='binding',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, to='dyte.providerparticipantbinding'),
        ),
        migrations.AddField(
            model_name='livestreamchargereview',
            name='host',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='ppvparticipantretirement',
            name='binding',
            field=models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, to='dyte.providerparticipantbinding'),
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
