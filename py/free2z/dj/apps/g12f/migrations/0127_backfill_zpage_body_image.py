from django.db import migrations


def backfill(apps, schema_editor):
    # Imported here, not at module level, so loading the migration graph never
    # imports application code. The derivation is pure parsing plus one
    # GenericFile lookup, resolved against the HISTORICAL models below.
    from dj.apps.g12f.preview_image import backfill_body_images

    backfill_body_images(
        apps.get_model("g12f", "zPage"),
        apps.get_model("uploads", "GenericFile").objects.using(
            schema_editor.connection.alias,
        ),
        schema_editor.connection.alias,
    )


class Migration(migrations.Migration):
    # Batched single-row UPDATEs of a new, unread column: no long transaction
    # holding row locks across the whole zPage table.
    atomic = False
    dependencies = [("g12f", "0126_zpage_body_image")]
    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
