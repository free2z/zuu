"""Old application inserts remain valid at each committed schema boundary."""
import pytest
import psycopg
from django.db import connection, IntegrityError, OperationalError, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader


BEFORE = ('kyc', '0008_alter_userprofile_additional_document_and_more')
CLASSIFICATION = ('kyc', '0009_userprofile_tax_form_classification')
VERSION = ('kyc', '0010_userprofile_tax_form_version')
DEFAULTS = ('kyc', '0011_tax_form_database_defaults')


@pytest.mark.django_db(transaction=True)
def test_old_workers_insert_at_every_migration_boundary_and_after_repair(creator_factory):
    # Create accounts before walking history so current application signals do
    # not participate in the old worker simulation.
    users = [creator_factory().pk for _ in range(8)]
    try:
        executor = MigrationExecutor(connection)
        executor.migrate([BEFORE])
        OldProfile = executor.loader.project_state([BEFORE]).apps.get_model('kyc', 'UserProfile')
        first = OldProfile.objects.create(user_id=users[0])

        MigrationExecutor(connection).migrate([CLASSIFICATION])
        OldProfile.objects.create(user_id=users[1])
        with connection.cursor() as cursor:
            cursor.execute('SELECT tax_form_classification FROM kyc_userprofile WHERE id = %s', [first.pk])
            assert cursor.fetchone() == ('',)

        MigrationExecutor(connection).migrate([VERSION])
        during = OldProfile.objects.create(user_id=users[2])
        with connection.cursor() as cursor:
            cursor.execute('SELECT tax_form_classification, tax_form_version FROM kyc_userprofile WHERE id = %s', [during.pk])
            assert cursor.fetchone() == ('', 0)
            cursor.execute("UPDATE kyc_userprofile SET tax_form_classification = 'W-9', tax_form_version = 7 WHERE id = %s", [first.pk])
            # Model a database that has already applied the original 0009/0010.
            cursor.execute('ALTER TABLE kyc_userprofile ALTER COLUMN tax_form_classification DROP DEFAULT')
            cursor.execute('ALTER TABLE kyc_userprofile ALTER COLUMN tax_form_version DROP DEFAULT')
        with pytest.raises(IntegrityError), transaction.atomic():
            OldProfile.objects.create(user_id=users[3])

        MigrationExecutor(connection).migrate([DEFAULTS])
        repaired = OldProfile.objects.create(user_id=users[3])
        with connection.cursor() as cursor:
            cursor.execute('SELECT tax_form_classification, tax_form_version FROM kyc_userprofile WHERE id = %s', [repaired.pk])
            assert cursor.fetchone() == ('', 0)
            cursor.execute('SELECT tax_form_classification, tax_form_version FROM kyc_userprofile WHERE id = %s', [first.pk])
            assert cursor.fetchone() == ('W-9', 7)

        # An image rollback (old model, latest schema) and reversing the repair
        # both retain defaults; dropping the columns through 0008 remains valid.
        OldProfile.objects.create(user_id=users[4])
        MigrationExecutor(connection).migrate([VERSION])
        OldProfile.objects.create(user_id=users[5])
        MigrationExecutor(connection).migrate([BEFORE])
        OldProfile.objects.create(user_id=users[6])
        MigrationExecutor(connection).migrate([DEFAULTS])
        OldProfile.objects.create(user_id=users[7])
    finally:
        MigrationExecutor(connection).migrate(MigrationLoader(connection).graph.leaf_nodes())


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('before,target', [
    (BEFORE, CLASSIFICATION), (CLASSIFICATION, VERSION), (VERSION, DEFAULTS),
])
def test_each_tax_schema_step_bounds_lock_wait_and_can_be_retried(before, target):
    try:
        MigrationExecutor(connection).migrate([before])
        with connection.cursor() as cursor:
            cursor.execute('SHOW lock_timeout')
            original_lock_timeout = cursor.fetchone()[0]
            # A missing lock timeout must fail this test, not leave it hung.
            cursor.execute("SET statement_timeout = '8s'")
        with psycopg.connect(**connection.get_connection_params()) as blocker:
            # SELECT FOR UPDATE (the upload path) retains this table-lock mode
            # while saving the document to storage.
            blocker.execute('LOCK TABLE kyc_userprofile IN ROW SHARE MODE')
            with pytest.raises(OperationalError) as failure:
                MigrationExecutor(connection).migrate([target])
            assert failure.value.__cause__.sqlstate == '55P03'  # lock, not statement timeout
            assert target not in MigrationLoader(connection).applied_migrations
        with connection.cursor() as cursor:
            cursor.execute('SHOW lock_timeout')
            assert cursor.fetchone()[0] == original_lock_timeout
            cursor.execute('RESET statement_timeout')
        MigrationExecutor(connection).migrate([target])
        assert target in MigrationLoader(connection).applied_migrations
    finally:
        with connection.cursor() as cursor:
            cursor.execute('RESET statement_timeout')
        MigrationExecutor(connection).migrate(MigrationLoader(connection).graph.leaf_nodes())
