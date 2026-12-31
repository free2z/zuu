"""Make ``zPage.body_image`` safe to fill while the previous release serves.

``migrate`` runs before the new pods roll, so the previous release keeps
editing pages and deleting uploads against this schema.

1. **The foreign key clears itself.** Django implements ``SET_NULL`` in Python
   and creates the constraint with no database action. A release that does not
   know the column cannot clear it, so its delete of an upload in use as a
   preview would be refused at commit. ``ON DELETE SET NULL`` lets PostgreSQL
   clear it for any release. This comes first, before any preview is stored.
2. **The backfill.** Each page commits on its own and only if it has not changed
   since it was read, so this can be stopped and run again.

A page the previous release edits after its turn keeps the preview of its old
body until ``manage.py reconcile_zpage_preview_images`` runs, once no pod of
that release is left. See
``docs/free2z/backend/zpage-preview-image-rollout.md``.
"""
import time

from django.db import OperationalError, migrations, transaction

# Replacing the constraint takes a brief ACCESS EXCLUSIVE lock on both tables,
# and waiting for one queues every new query behind it. Give up well before
# PostgreSQL's one-second deadlock timeout and try again, as ``0113`` does.
LOCK_TIMEOUT = "500ms"
LOCK_ATTEMPTS = 20
LOCK_BACKOFF_SECONDS = 1
LOCK_NOT_AVAILABLE = "55P03"
DEADLOCK_DETECTED = "40P01"

FOREIGN_KEYS_SQL = """
    SELECT con.conname, con.confdeltype
      FROM pg_constraint con
      JOIN pg_attribute att
        ON att.attrelid = con.conrelid AND con.conkey = ARRAY[att.attnum]
     WHERE con.contype = 'f'
       AND con.conrelid = 'g12f_zpage'::regclass
       AND att.attname = 'body_image_id'
"""


def clear_in_database(apps, schema_editor):
    connection = schema_editor.connection
    quote = connection.ops.quote_name
    with connection.cursor() as cursor:
        cursor.execute(FOREIGN_KEYS_SQL)
        [(name, on_delete)] = cursor.fetchall()
    if on_delete == "n":  # already ON DELETE SET NULL
        return
    # The name stays, so later schema changes find the constraint as usual.
    statement = f"""
        ALTER TABLE g12f_zpage
            DROP CONSTRAINT {quote(name)},
            ADD CONSTRAINT {quote(name)}
                FOREIGN KEY (body_image_id) REFERENCES uploads_genericfile (id)
                ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
    """
    for attempt in range(1, LOCK_ATTEMPTS + 1):
        try:
            with transaction.atomic(using=connection.alias):
                with connection.cursor() as cursor:
                    cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
                    cursor.execute(statement)
            return
        except OperationalError as exc:
            # psycopg 3 names it ``sqlstate``, psycopg2 ``pgcode``.
            cause = exc.__cause__
            state = getattr(cause, "sqlstate", None) or getattr(
                cause, "pgcode", None)
            if (
                state not in (LOCK_NOT_AVAILABLE, DEADLOCK_DETECTED)
                or attempt == LOCK_ATTEMPTS
            ):
                raise
            time.sleep(LOCK_BACKOFF_SECONDS)


def backfill(apps, schema_editor):
    # Imported here, not at module level, so loading the migration graph never
    # imports application code. The derivation is pure parsing plus one
    # GenericFile lookup, resolved against the HISTORICAL models below.
    from dj.apps.g12f.preview_image import backfill_body_images

    alias = schema_editor.connection.alias
    result = backfill_body_images(
        apps.get_model("g12f", "zPage"),
        apps.get_model("uploads", "GenericFile").objects.using(alias),
        alias,
    )
    if result.contended:
        print(
            f"g12f.0128: {result.contended} page(s) were busy; "
            "reconcile_zpage_preview_images will settle them after the rollout"
        )


class Migration(migrations.Migration):
    # The constraint change commits before the backfill starts, and the backfill
    # commits page by page, so neither holds locks across the table.
    atomic = False
    dependencies = [("g12f", "0127_backfill_zpage_body_image")]
    operations = [
        migrations.RunPython(clear_in_database, migrations.RunPython.noop),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
