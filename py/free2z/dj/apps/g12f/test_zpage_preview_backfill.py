"""The stored preview image stays consistent through a rolling deploy (#1864).

``migrate`` runs while the previous release is still serving, so these tests
play that release with the SQL it issues: it does not know ``body_image``, so
its page save leaves the column alone and its upload delete does not clear it.
Everything runs against PostgreSQL with real commits, because the guarantees
are row locks, ``READ COMMITTED`` re-evaluation and foreign key actions.
"""
import importlib
import threading
import time
import uuid
from io import StringIO

import pytest

from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.utils import OperationalError

from dj.apps.g12f import preview_image
from dj.apps.g12f.models import zPage
from dj.apps.uploads.models import GenericFile

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATION = importlib.import_module(
    "dj.apps.g12f.migrations.0128_zpage_body_image_consistency")

FRESHNESS_FIELDS = (
    "created_at", "updated_at", "published_at",
    "searchable_content_updated_at",
)


@pytest.fixture(autouse=True)
def _local_media(settings, tmp_path):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        },
    }
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def previous_release():
    """A second session that issues the previous release's statements."""
    other = connection.copy()
    yield other
    other.close()


def _image(owner, stem="photo", access="public"):
    return GenericFile.objects.create(
        owner=owner,
        file=ContentFile(b"not-really-an-image", name=f"{stem}.png"),
        mime_type="image/png",
        access=access,
    )


def _body(*images):
    return "\n\n".join(
        f"![x](/uploadz/public/{image.file.name})" for image in images
    ) or "No pictures."


def _page(creator, content, preview=None):
    """A page as the previous release leaves it, or with ``preview`` stored."""
    page = zPage.objects.create(
        creator=creator, free2zaddr=str(uuid.uuid4()), title="A page",
        vanity=f"p-{uuid.uuid4().hex[:12]}", content=content,
        is_published=True,
    )
    zPage.objects.filter(pk=page.pk).update(body_image=preview)
    return page


def _preview(page):
    return zPage.objects.values_list("body_image_id", flat=True).get(
        pk=page.pk)


def _backfill(**kwargs):
    return preview_image.backfill_body_images(
        zPage, GenericFile.objects, "default", **kwargs)


def _old_save(session, page, content):
    with session.cursor() as cursor:
        cursor.execute(
            "UPDATE g12f_zpage SET content = %s, updated_at = now() "
            "WHERE id = %s", [content, page.pk])
        assert cursor.rowcount == 1


def _old_delete(session, upload):
    with session.cursor() as cursor:
        cursor.execute(
            "DELETE FROM uploads_genericfile WHERE id = %s", [upload.pk])
        assert cursor.rowcount == 1


def _between_read_and_write(monkeypatch, action):
    """Run ``action`` once, after the backfill derived a page's preview from
    what it read and before it writes."""
    derive = preview_image.derive_body_image_id
    pending = [action]

    def hooked(*args):
        derived = derive(*args)
        if pending:
            pending.pop()()
        return derived

    monkeypatch.setattr(preview_image, "derive_body_image_id", hooked)


def _wait_until_blocked(session):
    """Wait until another backend is waiting on a lock."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with session.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() "
                "AND wait_event_type = 'Lock'")
            if cursor.fetchone()[0]:
                return True
        time.sleep(0.01)
    return False


# ---------------------------------------------------------------------------
# malformed input
# ---------------------------------------------------------------------------

def test_malformed_references_are_skipped_and_the_other_pages_still_run(
    creator_factory,
):
    creator = creator_factory()
    image = _image(creator)
    expected = {}
    for reference in (
        "![x](/uploadz/public/u/cut%00short.png)",
        "::embed[/uploadz/public/u/%00.png]",
        "![x](https://[free2z.cash/uploadz/public/u/x.png)",
        "![x](/uploadz/public/u/%ff%fe.png)",
        "![x](/uploadz/public/u/%zz.png)",
        "![x](/uploadz/)",
        "![x](/uploadz/public/u/" + "a" * 5000 + ".png)",
        "![" * 20_000 + "/uploadz/",
    ):
        expected[_page(creator, reference)] = None
        expected[_page(creator, f"{reference}\n\n{_body(image)}")] = image.pk

    assert _backfill(batch_size=1) == (8, 0)

    assert {page: _preview(page) for page in expected} == expected


# ---------------------------------------------------------------------------
# concurrent edits
# ---------------------------------------------------------------------------

def test_an_edit_between_read_and_write_wins(
    creator_factory, previous_release, monkeypatch,
):
    creator = creator_factory()
    old, new = _image(creator, "old"), _image(creator, "new")
    page = _page(creator, _body(old))
    _between_read_and_write(
        monkeypatch, lambda: _old_save(previous_release, page, _body(new)))

    assert _backfill() == (1, 0)

    assert _preview(page) == new.pk


def test_a_page_saved_by_this_release_between_read_and_write_is_kept(
    creator_factory, monkeypatch,
):
    creator = creator_factory()
    old, new = _image(creator, "old"), _image(creator, "new")
    page = _page(creator, _body(old))

    def edit():
        edited = zPage.objects.get(pk=page.pk)
        edited.content = _body(new)
        edited.save(update_fields=["content"])

    _between_read_and_write(monkeypatch, edit)

    assert _backfill() == (0, 0)

    assert _preview(page) == new.pk


def test_a_change_of_creator_between_read_and_write_is_seen(
    creator_factory, previous_release, monkeypatch,
):
    creator, successor = creator_factory(), creator_factory()
    page = _page(creator, _body(_image(creator)))

    def hand_over():
        with previous_release.cursor() as cursor:
            cursor.execute(
                "UPDATE g12f_zpage SET creator_id = %s WHERE id = %s",
                [successor.pk, page.pk])

    _between_read_and_write(monkeypatch, hand_over)

    assert _backfill() == (0, 0)

    assert _preview(page) is None


def test_a_page_settled_by_another_run_is_not_written_again(
    creator_factory, monkeypatch,
):
    creator = creator_factory()
    image = _image(creator)
    page = _page(creator, _body(image))
    _between_read_and_write(
        monkeypatch,
        lambda: zPage.objects.filter(pk=page.pk).update(body_image=image))

    assert _backfill() == (0, 0)

    assert _preview(page) == image.pk


def test_the_write_waits_for_an_open_edit_and_then_rechecks(
    creator_factory, previous_release,
):
    creator = creator_factory()
    old, new = _image(creator, "old"), _image(creator, "new")
    page = _page(creator, _body(old))
    observer = connection.copy()
    previous_release.set_autocommit(False)
    _old_save(previous_release, page, _body(new))
    blocked = []

    def finish_edit():
        blocked.append(_wait_until_blocked(observer))
        previous_release.commit()

    editor = threading.Thread(target=finish_edit)
    # The sessions are handed to the thread for the length of the backfill.
    previous_release.inc_thread_sharing()
    observer.inc_thread_sharing()
    editor.start()
    try:
        assert _backfill() == (1, 0)
    finally:
        editor.join()
        observer.close()

    assert blocked == [True]
    assert _preview(page) == new.pk


def test_a_page_that_stays_locked_is_reported_and_settled_by_the_next_run(
    creator_factory, previous_release, monkeypatch,
):
    monkeypatch.setattr(preview_image, "BACKFILL_LOCK_TIMEOUT", "20ms")
    creator = creator_factory()
    image = _image(creator)
    busy, free = _page(creator, _body(image)), _page(creator, _body(image))
    previous_release.set_autocommit(False)
    _old_save(previous_release, busy, _body(image) + "\n\nMore.")

    out = StringIO()
    with pytest.raises(CommandError, match="1 page"):
        call_command("reconcile_zpage_preview_images", stdout=out)
    assert out.getvalue() == "changed=1 contended=1\n"
    assert (_preview(busy), _preview(free)) == (None, image.pk)

    previous_release.commit()
    out = StringIO()
    call_command("reconcile_zpage_preview_images", stdout=out)
    assert out.getvalue() == "changed=1 contended=0\n"
    assert _preview(busy) == image.pk


@pytest.mark.django_db
def test_an_unrelated_database_error_is_not_swallowed(
    creator_factory, monkeypatch,
):
    creator = creator_factory()
    _page(creator, _body(_image(creator)))

    def broken(*args):
        raise OperationalError("server closed the connection")

    monkeypatch.setattr(preview_image, "_store_if_unchanged", broken)
    with pytest.raises(OperationalError, match="server closed"):
        _backfill()


# ---------------------------------------------------------------------------
# upload removal
# ---------------------------------------------------------------------------

def test_the_previous_release_can_delete_an_upload_used_as_a_preview(
    creator_factory, previous_release,
):
    creator = creator_factory()
    first, second = _image(creator, "first"), _image(creator, "second")
    page = _page(creator, _body(first, second))
    assert _backfill() == (1, 0)
    assert _preview(page) == first.pk

    _old_delete(previous_release, first)

    assert _preview(page) is None
    # The body still shows its second picture, so the next run stores that.
    assert _backfill() == (1, 0)
    assert _preview(page) == second.pk


@pytest.mark.parametrize("removal", ["delete", "restrict"])
def test_an_upload_removed_between_read_and_write_is_never_stored(
    creator_factory, previous_release, monkeypatch, removal,
):
    creator = creator_factory()
    first, second = _image(creator, "first"), _image(creator, "second")
    page = _page(creator, _body(first, second))

    def remove():
        if removal == "delete":
            _old_delete(previous_release, first)
        else:
            with previous_release.cursor() as cursor:
                cursor.execute(
                    "UPDATE uploads_genericfile SET access = 'members' "
                    "WHERE id = %s", [first.pk])

    _between_read_and_write(monkeypatch, remove)

    assert _backfill() == (1, 0)

    assert _preview(page) == second.pk


def test_an_upload_cannot_be_deleted_while_its_page_is_being_written(
    creator_factory, previous_release,
):
    creator = creator_factory()
    image = _image(creator)
    page = _page(creator, _body(image))
    refused = []

    def delete_before_the_write(execute, sql, params, many, context):
        if sql.startswith('UPDATE "g12f_zpage"') and not refused:
            with previous_release.cursor() as cursor:
                cursor.execute("SET lock_timeout = '20ms'")
            with pytest.raises(OperationalError, match="lock timeout"):
                _old_delete(previous_release, image)
            refused.append(True)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(delete_before_the_write):
        assert _backfill() == (1, 0)

    assert refused == [True]
    assert _preview(page) == image.pk
    _old_delete(previous_release, image)
    assert _preview(page) is None


@pytest.mark.parametrize("existing", [True, False])
def test_saving_a_page_survives_a_delete_of_the_upload_it_chose(
    creator_factory, previous_release, monkeypatch, existing,
):
    creator = creator_factory()
    first, second = _image(creator, "first"), _image(creator, "second")
    if existing:
        page = _page(creator, "No pictures.")
        page.content = _body(first, second)
    else:
        page = zPage(
            creator=creator, free2zaddr=str(uuid.uuid4()), title="A page",
            content=_body(first, second))
    _between_read_and_write(
        monkeypatch, lambda: _old_delete(previous_release, first))

    page.save()

    assert page.body_image_id == second.pk
    assert _preview(page) == second.pk


@pytest.mark.parametrize("existing", [True, False])
def test_an_upload_cannot_be_deleted_until_the_save_that_chose_it_commits(
    creator_factory, previous_release, monkeypatch, existing,
):
    creator = creator_factory()
    image = _image(creator)
    if existing:
        page = _page(creator, "No pictures.")
        page.content = _body(image)
    else:
        page = zPage(
            creator=creator, free2zaddr=str(uuid.uuid4()), title="A page",
            content=_body(image))
    hold = preview_image.hold_body_image_id
    refused = []

    def delete_once_held(*args):
        held = hold(*args)
        with previous_release.cursor() as cursor:
            cursor.execute("SET lock_timeout = '20ms'")
        with pytest.raises(OperationalError, match="lock timeout"):
            _old_delete(previous_release, image)
        refused.append(True)
        return held

    monkeypatch.setattr(preview_image, "hold_body_image_id", delete_once_held)

    page.save()

    assert refused == [True]
    assert _preview(page) == image.pk
    _old_delete(previous_release, image)
    assert _preview(page) is None


def test_saving_a_page_does_not_deadlock_with_a_delete_of_its_preview(
    creator_factory, previous_release,
):
    creator = creator_factory()
    image = _image(creator)
    page = _page(creator, _body(image), preview=image)
    observer = connection.copy()
    failures = []

    def delete_as_django_does():
        try:
            previous_release.set_autocommit(False)
            with previous_release.cursor() as cursor:
                cursor.execute(
                    "SELECT 1 FROM uploads_genericfile WHERE id = %s "
                    "FOR UPDATE", [image.pk])
                cursor.execute(
                    "UPDATE g12f_zpage SET body_image_id = NULL "
                    "WHERE body_image_id = %s", [image.pk])
            _old_delete(previous_release, image)
            previous_release.commit()
        except Exception as exc:  # reported by the assertion below
            failures.append(exc)
            previous_release.rollback()

    deleter = threading.Thread(target=delete_as_django_does)
    previous_release.inc_thread_sharing()
    try:
        with transaction.atomic():
            edited = zPage.objects.select_for_update().get(pk=page.pk)
            deleter.start()
            assert _wait_until_blocked(observer)
            edited.content += "\n\nMore words."
            edited.save(update_fields=["content"])
    finally:
        deleter.join()
        observer.close()

    assert failures == []
    assert _preview(page) is None


# ---------------------------------------------------------------------------
# restart and second run
# ---------------------------------------------------------------------------

def _freshness():
    return list(
        zPage.objects.order_by("pk").values_list("pk", *FRESHNESS_FIELDS))


def _listed(api_client, creator):
    response = api_client.get(
        f"/api/zpage/?username={creator.username}&page_size=20")
    assert response.status_code == 200
    return [row["free2zaddr"] for row in response.json()["results"]]


def test_a_stopped_run_resumes_and_a_second_run_changes_nothing(
    api_client, creator_factory, monkeypatch,
):
    creator = creator_factory()
    images = [_image(creator, f"i{n}") for n in range(4)]
    pages = [_page(creator, _body(image)) for image in images]
    freshness, order = _freshness(), _listed(api_client, creator)
    store = preview_image._store_if_unchanged
    calls = []

    def stop_at_the_third(*args):
        calls.append(args)
        if len(calls) == 3:
            raise KeyboardInterrupt
        return store(*args)

    with monkeypatch.context() as patch:
        patch.setattr(preview_image, "_store_if_unchanged", stop_at_the_third)
        with pytest.raises(KeyboardInterrupt):
            _backfill(batch_size=2)
    assert [_preview(page) for page in pages] == [
        images[0].pk, images[1].pk, None, None]

    assert _backfill(batch_size=2) == (2, 0)
    assert [_preview(page) for page in pages] == [i.pk for i in images]

    monkeypatch.setattr(
        preview_image, "_store_if_unchanged",
        lambda *args: pytest.fail("a settled page was written again"))
    assert _backfill(batch_size=2) == (0, 0)
    assert _freshness() == freshness
    assert _listed(api_client, creator) == order


def test_the_second_run_repairs_what_the_previous_release_edited(
    creator_factory, previous_release,
):
    creator = creator_factory()
    old, new = _image(creator, "old"), _image(creator, "new")
    replaced = _page(creator, _body(old), preview=old)
    emptied = _page(creator, _body(old), preview=old)
    added = _page(creator, _body())
    _old_save(previous_release, replaced, _body(new))
    _old_save(previous_release, emptied, "No pictures any more.")
    _old_save(previous_release, added, _body(new))
    freshness = _freshness()

    out = StringIO()
    call_command("reconcile_zpage_preview_images", stdout=out)

    assert out.getvalue() == "changed=3 contended=0\n"
    assert [_preview(page) for page in (replaced, emptied, added)] == [
        new.pk, None, new.pk]
    assert _freshness() == freshness
    assert _backfill() == (0, 0)


# ---------------------------------------------------------------------------
# the migration, from both databases it will meet
# ---------------------------------------------------------------------------

def _foreign_key():
    with connection.cursor() as cursor:
        cursor.execute(MIGRATION.FOREIGN_KEYS_SQL)
        return cursor.fetchall()


def _migrate(name):
    MigrationExecutor(connection).migrate([("g12f", name)])


@pytest.fixture
def restore_schema():
    yield
    MigrationExecutor(connection).migrate(
        MigrationLoader(connection).graph.leaf_nodes())


def test_migrating_from_the_release_without_the_column(
    creator_factory, previous_release, restore_schema, monkeypatch,
):
    creator = creator_factory()
    image = _image(creator)
    page = _page(creator, f"![x](/uploadz/u/%00.png)\n\n{_body(image)}")
    freshness = _freshness()
    _migrate("0125_merge_low_balance_notice_and_language_detection_subscription")
    backfill = preview_image.backfill_body_images
    action_at_backfill = []

    def observed(*args):
        action_at_backfill.extend(action for _name, action in _foreign_key())
        return backfill(*args)

    monkeypatch.setattr(preview_image, "backfill_body_images", observed)

    _migrate("0128_zpage_body_image_consistency")

    assert action_at_backfill == ["n"]
    assert _preview(page) == image.pk
    assert _freshness() == freshness
    assert [action for _name, action in _foreign_key()] == ["n"]
    _old_delete(previous_release, image)
    assert _preview(page) is None


def test_migrating_where_the_earlier_backfill_already_ran(
    creator_factory, previous_release, restore_schema,
):
    creator = creator_factory()
    old, new = _image(creator, "old"), _image(creator, "new")
    _migrate("0125_merge_low_balance_notice_and_language_detection_subscription")
    _migrate("0127_backfill_zpage_body_image")
    [(name, action)] = _foreign_key()
    assert action == "a"  # as Django creates it
    stale = _page(creator, _body(new), preview=old)
    emptied = _page(creator, "No pictures any more.", preview=old)

    _migrate("0128_zpage_body_image_consistency")

    assert _foreign_key() == [(name, "n")]
    assert (_preview(stale), _preview(emptied)) == (new.pk, None)
    # Applying it again after an interruption is a no-op.
    with connection.schema_editor(atomic=False) as editor:
        MIGRATION.clear_in_database(None, editor)
    assert _foreign_key() == [(name, "n")]
    _old_delete(previous_release, new)
    assert _preview(stale) is None


def test_the_constraint_change_retries_while_the_table_is_in_use(
    previous_release, restore_schema, monkeypatch,
):
    _migrate("0125_merge_low_balance_notice_and_language_detection_subscription")
    _migrate("0127_backfill_zpage_body_image")
    monkeypatch.setattr(MIGRATION, "LOCK_TIMEOUTS", ("20ms",) * 3)
    previous_release.set_autocommit(False)
    with previous_release.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM g12f_zpage")
    waits = []

    def release(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            previous_release.rollback()

    monkeypatch.setattr(MIGRATION.time, "sleep", release)
    with connection.schema_editor(atomic=False) as editor:
        MIGRATION.clear_in_database(None, editor)

    assert len(waits) == 2
    assert [action for _name, action in _foreign_key()] == ["n"]
