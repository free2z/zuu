"""Reserve a renamed account's old username for it (``g12f.usernames``).

One new, empty table with no database foreign key, so no existing table is
changed or locked. The table is additive: a release that does not know it works
beside it, during the rollout or after a rollback, and nothing such a release
writes can conflict with a row here. The table stays in place through a
rollback.
"""
import django.db.models.deletion
import django.db.models.functions.text
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('g12f', '0128_zpage_body_image_consistency'),
    ]

    operations = [
        migrations.CreateModel(
            name='UsernameHold',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('username', models.CharField(max_length=150)),
                ('released_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('held_until', models.DateTimeField(db_index=True)),
                ('creator', models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.CASCADE, related_name='username_holds', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'constraints': [models.UniqueConstraint(django.db.models.functions.text.Lower('username'), name='g12f_username_hold_ci_unique')],
            },
        ),
    ]
