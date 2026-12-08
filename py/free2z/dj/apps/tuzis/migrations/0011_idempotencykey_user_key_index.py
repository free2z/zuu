"""Bound receipt lookup by payer and key across native scope aliases.

Concurrent DDL permits ordinary receipt writes. A runner's outer deadline may
interrupt the build before the statement timeout or migration recording. Retry
migrate after the previous runner exits: retain a valid matching index, rebuild
a matching invalid leftover, and refuse any different same-name definition.
Do not fake the migration or delete a colliding index to make it pass.
Run migrations on a direct PostgreSQL connection, not a transaction-mode pooler:
concurrent DDL and its temporary session timeouts must use the same backend.
"""

from django.db import migrations, models


TABLE = "tuzis_idempotencykey"
INDEX_NAME = "tuzis_idem_user_key_idx"
CONCURRENT_INDEX_STATEMENT_TIMEOUT = "15min"


def _index_state(connection):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT index_class.oid, index_meta.indisvalid, index_meta.indisready,
                   index_class.relkind = 'i'
                   AND index_meta.indrelid = %s::regclass
                   AND access_method.amname = 'btree'
                   AND NOT index_meta.indisunique
                   AND index_meta.indnkeyatts = 2 AND index_meta.indnatts = 2
                   AND index_meta.indpred IS NULL AND index_meta.indexprs IS NULL
                   AND pg_get_indexdef(index_class.oid, 1, true) = 'user_id'
                   AND pg_get_indexdef(index_class.oid, 2, true) = 'key'
                   AS matches_definition
            FROM pg_class index_class
            LEFT JOIN pg_index index_meta ON index_meta.indexrelid = index_class.oid
            LEFT JOIN pg_am access_method ON access_method.oid = index_class.relam
            WHERE index_class.oid = to_regclass(%s)
            """,
            [TABLE, INDEX_NAME],
        )
        return cursor.fetchone()


def _require_owned(state):
    if state is not None and not state[3]:
        raise RuntimeError(
            f"Index name collision: {INDEX_NAME} is not this migration's "
            f"non-unique btree on {TABLE} (user_id, key); refusing to change it."
        )


def _run_concurrent_sql(connection, statement):
    # Match the bounded concurrent-build pattern used for publication indexes.
    # Old snapshots may delay DDL without blocking ordinary readers/writers.
    with connection.cursor() as cursor:
        cursor.execute("SHOW lock_timeout")
        old_lock_timeout = cursor.fetchone()[0]
        cursor.execute("SHOW statement_timeout")
        old_statement_timeout = cursor.fetchone()[0]
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('lock_timeout', %s, false)", ["0"])
            cursor.execute(
                "SELECT set_config('statement_timeout', %s, false)",
                [CONCURRENT_INDEX_STATEMENT_TIMEOUT],
            )
            cursor.execute(statement)
    finally:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT set_config('statement_timeout', %s, false)",
                [old_statement_timeout],
            )
            cursor.execute(
                "SELECT set_config('lock_timeout', %s, false)", [old_lock_timeout],
            )


def _require_concurrent_connection(connection):
    if connection.vendor != "postgresql" or connection.in_atomic_block:
        raise RuntimeError("Receipt index migration requires PostgreSQL outside a transaction")


def ensure_index(apps, schema_editor):
    connection = schema_editor.connection
    _require_concurrent_connection(connection)
    state = _index_state(connection)
    _require_owned(state)
    if state is not None:
        if state[1] and state[2]:
            return  # DDL committed before migration recording; preserve its OID.
        _run_concurrent_sql(connection, f"DROP INDEX CONCURRENTLY {INDEX_NAME}")
    _run_concurrent_sql(
        connection,
        f"CREATE INDEX CONCURRENTLY {INDEX_NAME} ON {TABLE} (user_id, key)",
    )


def drop_index(apps, schema_editor):
    connection = schema_editor.connection
    _require_concurrent_connection(connection)
    state = _index_state(connection)
    _require_owned(state)
    if state is not None:
        _run_concurrent_sql(connection, f"DROP INDEX CONCURRENTLY {INDEX_NAME}")


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("tuzis", "0010_zecmemodisposition_unavailable")]
    operations = [migrations.SeparateDatabaseAndState(
        database_operations=[migrations.RunPython(ensure_index, drop_index)],
        state_operations=[migrations.AddIndex(
            model_name="idempotencykey",
            index=models.Index(fields=["user", "key"], name=INDEX_NAME),
        )],
    )]
