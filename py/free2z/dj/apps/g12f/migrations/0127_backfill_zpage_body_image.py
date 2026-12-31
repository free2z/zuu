from django.db import migrations


class Migration(migrations.Migration):
    """Kept as a step in the graph; ``0128`` does the backfill.

    The backfill must follow the foreign key change in ``0128``, and running it
    there takes every database through the same path, including those that
    applied an earlier form of this migration.
    """

    dependencies = [("g12f", "0126_zpage_body_image")]
    operations = []
