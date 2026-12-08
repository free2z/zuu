"""Forward and rollback DDL must fail promptly when live readers hold a table."""

import time

import psycopg
from psycopg import sql
import pytest
from django.db import connection, OperationalError
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader


CASES = [
    ("g12f", "0122_canonicalize_yue_languages", "0123_zpage_language_detection_path", "g12f_zpage", "language_detection_path"),
    ("dyte", "0021_ppv_credit_receipts", "0022_creatormeeting_title", "dyte_creatormeeting", "title"),
    ("events", "0017_alter_event_type", "0018_event_provider_session_id", "events_event", "provider_session_id"),
    ("identity", "0003_backfill_passwordless_identity_fallbacks", "0004_authcontext_otp_binding", "identity_authcontext", "otp_binding"),
    ("kyc", "0008_alter_userprofile_additional_document_and_more", "0009_userprofile_tax_form_classification", "kyc_userprofile", "tax_form_classification"),
    ("kyc", "0009_userprofile_tax_form_classification", "0010_userprofile_tax_form_version", "kyc_userprofile", "tax_form_version"),
]


def columns(table):
    with connection.cursor() as cursor:
        return {field.name for field in connection.introspection.get_table_description(cursor, table)}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("app,before,after,table,column", CASES, ids=[f"kyc-{case[2][:4]}" if case[0] == "kyc" else case[0] for case in CASES])
@pytest.mark.parametrize("direction", ["forward", "reverse"])
def test_release_schema_lock_wait_rolls_back_and_retries(app, before, after, table, column, direction):
    old, new = (app, before), (app, after)
    initial, target = (old, new) if direction == "forward" else (new, old)
    try:
        # Drop descendants and sibling branches before installing this migration.
        # Django only rolls back descendants of an explicit target; migrating
        # directly to a branch tip can leave its already-applied siblings intact.
        MigrationExecutor(connection).migrate([old])
        if initial != old:
            MigrationExecutor(connection).migrate([initial])
        before_columns = columns(table)
        before_applied = set(MigrationLoader(connection).applied_migrations)
        with connection.cursor() as cursor:
            cursor.execute("SHOW lock_timeout")
            original_lock_timeout = cursor.fetchone()[0]
            # A missing guard fails with a different SQLSTATE, never hangs CI.
            cursor.execute("SET statement_timeout = '8s'")
        with psycopg.connect(**connection.get_connection_params()) as blocker:
            blocker.execute(sql.SQL("LOCK TABLE {} IN ROW SHARE MODE").format(sql.Identifier(table)))
            ddl_seconds = []

            def measure_ddl(execute, statement, params, many, context):
                started = time.monotonic()
                try:
                    return execute(statement, params, many, context)
                finally:
                    if statement.startswith("ALTER TABLE") and table in statement:
                        ddl_seconds.append(time.monotonic() - started)

            with connection.execute_wrapper(measure_ddl), pytest.raises(OperationalError) as failure:
                MigrationExecutor(connection).migrate([target])
            assert failure.value.__cause__.sqlstate == "55P03"
            # Measure the lock wait, excluding Django's migration graph rendering.
            assert len(ddl_seconds) == 1
            assert 2.5 <= ddl_seconds[0] < 6
            assert set(MigrationLoader(connection).applied_migrations) == before_applied
            assert columns(table) == before_columns
        with connection.cursor() as cursor:
            cursor.execute("SHOW lock_timeout")
            assert cursor.fetchone()[0] == original_lock_timeout
            cursor.execute("RESET statement_timeout")
        MigrationExecutor(connection).migrate([target])
        assert (column in columns(table)) == (direction == "forward")
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET statement_timeout")
        MigrationExecutor(connection).migrate(MigrationLoader(connection).graph.leaf_nodes())
