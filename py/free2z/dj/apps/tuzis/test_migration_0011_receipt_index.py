"""Concurrent receipt-index recovery and actual PostgreSQL lookup plans."""

from concurrent.futures import ThreadPoolExecutor
import importlib
import json
import threading
import time
from uuid import uuid4

import pytest
from django.db import OperationalError, close_old_connections, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from dj.apps.mcpserver.financial import PURCHASE, _receipts_for_intent
from dj.apps.tuzis.models import IdempotencyKey

migration = importlib.import_module(
    "dj.apps.tuzis.migrations.0011_idempotencykey_user_key_index",
)
pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="PostgreSQL concurrent DDL"),
]


def ensure_index():
    with connection.schema_editor(atomic=False) as editor:
        migration.ensure_index(None, editor)


def drop_index():
    with connection.schema_editor(atomic=False) as editor:
        migration.drop_index(None, editor)


@pytest.fixture(autouse=True)
def restore_index():
    ensure_index()
    yield
    ensure_index()


def test_migration_state_reverse_and_forward_preserve_receipts(creator_factory):
    payer = creator_factory(tuzis=0)
    receipt = IdempotencyKey.objects.create(user=payer, key=str(uuid4()), scope="fixture")
    before = ("tuzis", "0010_zecmemodisposition_unavailable")
    after = ("tuzis", "0011_idempotencykey_user_key_index")
    try:
        executor = MigrationExecutor(connection)
        executor.migrate([before])
        assert migration._index_state(connection) is None
        old_model = executor.loader.project_state([before]).apps.get_model("tuzis", "IdempotencyKey")
        assert migration.INDEX_NAME not in {index.name for index in old_model._meta.indexes}
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate([after])
    new_model = executor.loader.project_state([after]).apps.get_model("tuzis", "IdempotencyKey")
    index = next(index for index in new_model._meta.indexes if index.name == migration.INDEX_NAME)
    assert index.fields == ["user", "key"]
    assert migration._index_state(connection)[1:] == (True, True, True)
    assert IdempotencyKey.objects.filter(pk=receipt.pk).exists()


@pytest.mark.parametrize("interrupted", [False, True])
def test_concurrent_build_waits_safely_and_retries_interruption(
    creator_factory, monkeypatch, interrupted,
):
    payer = creator_factory(tuzis=0)
    drop_index()
    monkeypatch.setattr(
        migration, "CONCURRENT_INDEX_STATEMENT_TIMEOUT", "500ms" if interrupted else "5s",
    )
    ready, peer = threading.Event(), {}

    def build():
        close_old_connections()
        error = None
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '25ms'")
                cursor.execute("SET statement_timeout = '90s'")
                cursor.execute("SELECT pg_backend_pid()")
                peer["pid"] = cursor.fetchone()[0]
            ready.set()
            try:
                ensure_index()
            except OperationalError as exc:
                error = exc
            with connection.cursor() as cursor:
                cursor.execute("SHOW lock_timeout")
                restored_lock = cursor.fetchone()[0]
                cursor.execute("SHOW statement_timeout")
                restored_statement = cursor.fetchone()[0]
            return error, restored_lock, restored_statement
        finally:
            connection.close()

    def ordinary_write():
        close_old_connections()
        try:
            return IdempotencyKey.objects.create(
                user_id=payer.pk, key=str(uuid4()), scope="second-writer",
            ).pk
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        with transaction.atomic():
            # Concurrent CREATE waits for this older writer without blocking
            # ordinary receipt writes behind an ACCESS EXCLUSIVE table lock.
            IdempotencyKey.objects.create(user=payer, key=str(uuid4()), scope="fixture")
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                holder = cursor.fetchone()[0]
            future = pool.submit(build)
            assert ready.wait(5)
            deadline = time.monotonic() + 5
            while True:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT %s = ANY(pg_blocking_pids(%s))", [holder, peer["pid"]])
                    if cursor.fetchone()[0]:
                        break
                assert time.monotonic() < deadline, "concurrent index never waited on writer"
                time.sleep(0.01)
            if interrupted:
                error, old_lock, old_statement = future.result(timeout=5)
                assert error is not None
                sqlstate = getattr(error.__cause__, "sqlstate", None) or getattr(error.__cause__, "pgcode", None)
                assert sqlstate == "57014"
                state = migration._index_state(connection)
                assert state is not None and not state[1] and state[3]
            else:
                time.sleep(0.1)  # Longer than the inherited 25ms lock timeout.
                assert not future.done()
                # A new connection, not just the existing lock holder, can
                # commit an ordinary receipt during the concurrent-index wait.
                assert pool.submit(ordinary_write).result(timeout=3)
        error, old_lock, old_statement = future.result(timeout=10)
    assert (old_lock, old_statement) == ("25ms", "90s")
    if not interrupted:
        assert error is None
    ensure_index()
    completed = migration._index_state(connection)
    assert completed[1:] == (True, True, True)
    # A runner dying after CREATE commits but before migration recording does
    # not force a rebuild or create an indexless window on the next attempt.
    ensure_index()
    assert migration._index_state(connection)[0] == completed[0]


@pytest.mark.parametrize("valid", [True, False])
def test_different_same_name_index_is_never_dropped(valid):
    drop_index()
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE INDEX {migration.INDEX_NAME} ON {migration.TABLE} (key, user_id)")
            if not valid:
                cursor.execute(
                    "UPDATE pg_index SET indisvalid = false WHERE indexrelid = %s::regclass",
                    [migration.INDEX_NAME],
                )
        collision = migration._index_state(connection)
        assert collision[1] is valid and not collision[3]
        for action in (ensure_index, drop_index):
            with pytest.raises(RuntimeError, match="Index name collision"):
                action()
            assert migration._index_state(connection) == collision
    finally:
        # This test owns the deliberately colliding fixture, not the migration.
        with connection.cursor() as cursor:
            cursor.execute(f"DROP INDEX IF EXISTS {migration.INDEX_NAME}")
        ensure_index()


def test_payer_key_plan_bounds_large_receipt_history(creator_factory):
    payer = creator_factory(tuzis=0)
    other = creator_factory(tuzis=0)
    target_key = str(uuid4())
    # Repeated recipient scopes and distinct retry keys represent accumulated
    # native receipt history, rather than relying on altered planner switches.
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO tuzis_idempotencykey
                (scope, user_id, key, created_at, owner, response_status, response_body)
            SELECT CASE WHEN n %% 2 = 0 THEN 'subscribe:42' ELSE 'subscribe-intent:42' END,
                   CASE WHEN n <= 100000 THEN %s ELSE %s END,
                   gen_random_uuid()::text, now(), gen_random_uuid(), 200, '{}'::jsonb
            FROM generate_series(1, 200000) AS n
            """,
            [payer.pk, other.pk],
        )
        cursor.execute("ANALYZE tuzis_idempotencykey")
    IdempotencyKey.objects.bulk_create([
        IdempotencyKey(user=payer, key=target_key, scope=scope)
        for scope in ("subscribe-confirmed", "subscribe-intent:42")
    ])
    # Execute the production query, including its native namespaces and
    # linked-payer IN lookup; no copied predicate or force-index settings.
    lookup = _receipts_for_intent([payer.pk], target_key, PURCHASE)
    drop_index()
    try:
        without = json.loads(lookup.explain(analyze=True, buffers=True, format="json"))[0]
    finally:
        ensure_index()
    with_index = json.loads(lookup.explain(analyze=True, buffers=True, format="json"))[0]

    def nodes(node):
        yield node
        for child in node.get("Plans", []):
            yield from nodes(child)

    assert sum(node.get("Rows Removed by Filter", 0) for node in nodes(without["Plan"])) >= 100000
    scans = [node for node in nodes(with_index["Plan"]) if node.get("Index Name") == migration.INDEX_NAME]
    assert scans and all("user_id" in node["Index Cond"] and "key" in node["Index Cond"] for node in scans)
    assert with_index["Plan"]["Actual Rows"] == 2
    assert sum(node.get("Rows Removed by Filter", 0) for node in nodes(with_index["Plan"])) == 0
    print(json.dumps({"without_support_index": without, "with_support_index": with_index}, indent=2))
