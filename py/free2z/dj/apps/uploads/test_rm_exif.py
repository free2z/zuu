"""
`manage.py rm_exif` against an in-memory bucket.

The bucket keeps generations and honours the preconditions the command relies
on, and can stop the command before or after any change. What has to hold at
every one of those points: the image's address has the old picture or the new
one, the original is still somewhere, and running the command again finishes
the job.
"""
import base64
import io
from datetime import datetime, timezone
from types import SimpleNamespace

import google_crc32c
import pytest
from PIL import ExifTags, Image
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from google.api_core.exceptions import (
    NotFound,
    PreconditionFailed,
    ServiceUnavailable,
)

from dj.apps.uploads.image_metadata import remove_metadata
from dj.apps.uploads.management.commands import rm_exif
from dj.apps.uploads.models import GenericFile
from dj.apps.uploads.validation import ALLOWED_EXTENSIONS

COMMAND = 'dj.apps.uploads.management.commands.rm_exif'
BUCKET = 'synthetic-uploads'
NAME = 'kevin/photo.jpg'
TODAY = '2026-12-31'
BACKUP = f'metadata-backup/{TODAY}/{NAME}'
TEMPORARY = NAME + '.cleaned'
ATTRIBUTES = (
    'content_type', 'cache_control', 'content_disposition',
    'content_encoding', 'content_language',
)


class Killed(BaseException):
    """The process is gone: nothing after this line runs."""


def _crc32c(data):
    return base64.b64encode(google_crc32c.Checksum(data).digest()).decode()


class FakeBlob:
    def __init__(self, bucket, name, stored=None):
        self.bucket, self.name = bucket, name
        self.metadata = dict(stored.metadata) if stored else None
        self.generation = stored.generation if stored else None
        self.crc32c = _crc32c(stored.data) if stored else None
        for attribute in ATTRIBUTES:
            setattr(self, attribute, getattr(stored, attribute, None))

    def download_to_file(self, fileobj, if_generation_match):
        self.bucket.before(('download', self.name))
        stored = self.bucket.objects[self.name]
        if stored.generation != if_generation_match:
            raise PreconditionFailed('412')
        fileobj.write(stored.data)
        # As the client library does, from the headers of the response.
        for attribute in ATTRIBUTES:
            setattr(self, attribute, None)
        self.cache_control = 'no-cache, no-store'
        self.generation = None

    def upload_from_file(self, fileobj, content_type, if_generation_match):
        assert fileobj.tell() == 0
        self.content_type = content_type
        self.bucket.put(
            'upload', self.name, fileobj.read(), self, if_generation_match)


class FakeBucket:
    def __init__(self):
        self.objects = {}
        self.generation = 100
        self.changes = []
        self.before = self.after = lambda change: None

    def get_blob(self, name):
        stored = self.objects.get(name)
        return FakeBlob(self, name, stored) if stored else None

    def blob(self, name):
        return FakeBlob(self, name)

    def list_blobs(self, prefix='', match_glob='**'):
        # Without the glob, which narrows a listing and decides nothing.
        return [self.get_blob(name) for name in sorted(self.objects)
                if name.startswith(prefix)]

    def copy_blob(self, source, destination, name, *, if_generation_match,
                  if_source_generation_match):
        assert destination is self
        stored = self.objects[source.name]
        if stored.generation != if_source_generation_match:
            raise PreconditionFailed('412 source')
        self.put('copy', name, stored.data, stored, if_generation_match)

    def delete_blob(self, name, *, if_generation_match):
        if name not in self.objects:
            raise NotFound('404')
        self._change('delete', name, if_generation_match, None)

    def put(self, kind, name, data, attributes, if_generation_match):
        self.generation += 1
        self._change(kind, name, if_generation_match, SimpleNamespace(
            data=data, generation=self.generation,
            metadata=dict(attributes.metadata or {}),
            **{key: getattr(attributes, key) for key in ATTRIBUTES}))

    def _change(self, kind, name, if_generation_match, stored):
        change = (kind, name)
        self.before(change)
        current = self.objects.get(name)
        if (current.generation if current else 0) != if_generation_match:
            raise PreconditionFailed('412')
        if stored:
            self.objects[name] = stored
        else:
            del self.objects[name]
        self.changes.append(change)
        self.after(change)

    def add(self, name, data, content_type='image/jpeg', **attributes):
        self.generation += 1
        self.objects[name] = SimpleNamespace(
            data=data, generation=self.generation,
            metadata={'f2z-create-token': 'token'},
            **{**dict.fromkeys(ATTRIBUTES), 'content_type': content_type,
               **attributes})

    def contents(self):
        return {name: stored.data for name, stored in self.objects.items()}


def _photo(orientation=6, text='CameraMaker'):
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = text
    exif[ExifTags.Base.Orientation] = orientation
    out = io.BytesIO()
    Image.linear_gradient('L').resize((64, 32)).save(
        out, 'JPEG', exif=exif, quality=95)
    return out.getvalue()


ORIGINAL = _photo()


@pytest.fixture(autouse=True)
def bucket(settings, mocker):
    settings.GS_BUCKET_NAME = BUCKET
    settings.NAMESPACE = 'prod'
    fake = FakeBucket()
    mocker.patch(f'{COMMAND}.default_storage', SimpleNamespace(bucket=fake))
    mocker.patch(f'{COMMAND}.time.sleep')
    mocker.patch(f'{COMMAND}.timezone.now', return_value=datetime(
        2026, 12, 31, 23, 59, tzinfo=timezone.utc))
    return fake


@pytest.fixture
def upload(bucket, creator_factory):
    owner = creator_factory(username='kevin')

    def add(name=NAME, data=ORIGINAL, mime_type='image/jpeg', **attributes):
        bucket.add(name, data, content_type=mime_type, **attributes)
        return GenericFile.objects.create(
            owner=owner, file=name, mime_type=mime_type)

    return add


def _clean(data=ORIGINAL):
    return remove_metadata(io.BytesIO(data)).read()


def _run(*args):
    out, err = io.StringIO(), io.StringIO()
    try:
        call_command('rm_exif', *args, stdout=out, stderr=err)
    finally:
        _run.output = out.getvalue() + err.getvalue()
    return _run.output


def _write(*args):
    return _run('--write', '--bucket', BUCKET, *args)


# ---------------------------------------------------------------------------
# What it takes to change anything
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_it_only_reports_unless_told_to_write(bucket, upload):
    upload()
    before = dict(bucket.objects)
    output = _run()
    assert 'Report only' in output
    assert '1 would be cleaned' in output
    assert bucket.objects == before
    assert not bucket.changes


@pytest.mark.parametrize('args,namespace,reason', [
    (['--write'], 'prod', 'requires --bucket'),
    (['--write', '--bucket', 'another'], 'prod', 'does not match'),
    (['--bucket', 'another'], 'prod', 'does not match'),
    (['--write', '--bucket', BUCKET], 'stage', 'only runs in production'),
    (['--restore', '2026-12-31', '--write'], 'prod', 'requires --bucket'),
    (['--limit', '-1'], 'prod', '--limit'),
    (['--per-second', '0'], 'prod', '--per-second'),
    (['--restore', 'yesterday'], 'prod', 'restore'),
])
def test_unclear_instructions_are_refused(settings, args, namespace, reason):
    settings.NAMESPACE = namespace
    with pytest.raises(CommandError, match=reason):
        _run(*args)


def test_a_storage_without_a_bucket_is_refused(mocker):
    mocker.patch(f'{COMMAND}.default_storage', SimpleNamespace())
    with pytest.raises(CommandError, match='no GCS bucket'):
        _run()


# ---------------------------------------------------------------------------
# One image
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_an_image_is_replaced_and_its_original_kept(bucket, upload):
    upload(cache_control='private')
    output = _write()
    assert '1 cleaned' in output
    assert 'invalidate-cdn-cache' in output
    assert bucket.contents() == {NAME: _clean(), BACKUP: ORIGINAL}
    live, backup = bucket.objects[NAME], bucket.objects[BACKUP]
    assert (live.content_type, live.cache_control) == ('image/jpeg', 'private')
    assert live.metadata == {
        'f2z-create-token': 'token',
        'f2z-metadata-removed-from': _crc32c(ORIGINAL),
    }
    assert backup.metadata == {'f2z-create-token': 'token'}
    # One change to the address, and nothing deleted from it.
    assert [change for change in bucket.changes if change[1] == NAME] == [
        ('copy', NAME)]


@pytest.mark.django_db
def test_a_clean_image_is_not_written_again(bucket, upload):
    upload()
    _write()
    before, bucket.changes[:] = dict(bucket.objects), []
    assert '1 clean already' in _write()
    assert bucket.objects == before
    assert not bucket.changes


@pytest.mark.django_db
def test_what_cannot_be_cleaned_or_found_is_listed_and_left(bucket, upload):
    upload('kevin/cut.jpg', ORIGINAL[:200])
    upload('kevin/zipped.jpg', content_encoding='gzip')
    upload('kevin/gone.jpg')
    del bucket.objects['kevin/gone.jpg']
    before = dict(bucket.objects)
    output = _write()
    assert 'kevin/cut.jpg: cannot be cleaned' in output
    assert 'kevin/zipped.jpg: cannot be cleaned (gzip)' in output
    assert 'kevin/gone.jpg: missing' in output
    assert bucket.objects == before


@pytest.mark.django_db
def test_other_kinds_of_upload_are_not_read(bucket, upload):
    upload('kevin/clip.mp4', b'video', 'video/mp4')
    assert 'clip' not in _write()
    assert not bucket.changes


# ---------------------------------------------------------------------------
# Every point it can stop at
# ---------------------------------------------------------------------------

STEPS = [
    ('copy', BACKUP), ('upload', TEMPORARY), ('copy', NAME),
    ('delete', TEMPORARY),
]


@pytest.mark.django_db
def test_the_steps(bucket, upload):
    upload()
    _write()
    assert bucket.changes == STEPS


def _raise(error):
    raise error


@pytest.mark.django_db
@pytest.mark.parametrize('when', ['before', 'after'])
@pytest.mark.parametrize('step', STEPS, ids=str)
@pytest.mark.parametrize('error', [Killed(), ServiceUnavailable('503')], ids=[
    'killed', 'failed'])
def test_it_can_stop_anywhere_and_be_run_again(
        bucket, upload, step, when, error):
    upload()
    setattr(bucket, when, lambda change: (
        _raise(error) if change == step else None))
    with pytest.raises(
            Killed if isinstance(error, Killed) else CommandError):
        _write()

    replaced = STEPS.index(step) + (when == 'after') > STEPS.index(
        ('copy', NAME))
    contents = bucket.contents()
    assert contents[NAME] == (_clean() if replaced else ORIGINAL)
    assert ORIGINAL in contents.values()
    assert not replaced or contents[BACKUP] == ORIGINAL

    setattr(bucket, when, lambda change: None)
    _write()
    assert bucket.contents() == {NAME: _clean(), BACKUP: ORIGINAL}


@pytest.mark.django_db
@pytest.mark.parametrize('step', STEPS, ids=str)
def test_a_change_whose_answer_was_lost_counts(bucket, upload, step):
    """The client sends it again and is told the generation is another."""
    upload()
    bucket.after = lambda change: (
        _raise(PreconditionFailed('412')) if change == step else None)
    assert '1 cleaned' in _write()
    assert bucket.contents() == {NAME: _clean(), BACKUP: ORIGINAL}


@pytest.mark.django_db
def test_a_leftover_that_is_something_else_is_replaced(bucket, upload):
    upload()
    bucket.add(TEMPORARY, b'half of a file')
    _write()
    assert bucket.contents() == {NAME: _clean(), BACKUP: ORIGINAL}


@pytest.mark.django_db
def test_a_file_that_does_not_arrive_intact_is_not_used(bucket, upload):
    upload()

    def damage(change):
        if change == ('upload', TEMPORARY):
            bucket.objects[TEMPORARY].data = b'damaged'

    bucket.after = damage
    assert '1 skipped, changed meanwhile' in _write()
    assert bucket.contents()[NAME] == ORIGINAL


@pytest.mark.django_db
def test_an_image_that_changes_meanwhile_is_left_alone(bucket, upload):
    upload()
    other = _photo(text='AnotherMaker')
    bucket.after = lambda change: (
        bucket.add(NAME, other) if change == ('upload', TEMPORARY) else None)
    assert '1 skipped, changed meanwhile' in _write()
    assert bucket.contents() == {NAME: other, BACKUP: ORIGINAL}


@pytest.mark.django_db
def test_an_upload_that_is_deleted_meanwhile_is_not_written_back(
        bucket, upload):
    row = upload()
    bucket.after = lambda change: (
        GenericFile.objects.filter(pk=row.pk).delete()
        if change == ('upload', TEMPORARY) else None)
    assert '1 skipped, changed meanwhile' in _write()
    # Its own deletion takes care of the object, and nothing else is kept.
    assert bucket.contents() == {NAME: ORIGINAL}


@pytest.mark.django_db(transaction=True)
def test_the_row_is_locked_while_its_object_is_replaced(bucket, upload):
    upload()
    locked = {}
    bucket.before = lambda change: locked.update(
        {change: connection.in_atomic_block})
    _write()
    assert locked == {
        step: step == ('copy', NAME)
        for step in [('download', NAME), *STEPS]}


@pytest.mark.django_db
def test_another_backup_of_the_same_day_is_not_overwritten(bucket, upload):
    upload()
    bucket.add(BACKUP, b'something else')
    assert '1 skipped, changed meanwhile' in _write()
    assert bucket.contents() == {NAME: ORIGINAL, BACKUP: b'something else'}


# ---------------------------------------------------------------------------
# Many images
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_a_limited_run_says_where_to_continue(bucket, upload):
    rows = [upload(f'kevin/{index}.jpg') for index in range(3)]
    output = _write('--limit', '2')
    assert f'--after {rows[1].pk}' in output
    assert f'metadata-backup/{TODAY}/kevin/2.jpg' not in bucket.objects

    output = _write('--limit', '2', '--after', str(rows[1].pk))
    assert '1 cleaned' in output
    assert 'To continue' not in output
    for index in range(3):
        assert bucket.contents()[f'kevin/{index}.jpg'] == _clean()


@pytest.mark.django_db
def test_images_can_be_named(bucket, upload):
    for index in range(3):
        upload(f'kevin/{index}.jpg')
    _write('--name', 'kevin/1.jpg', '--name', 'kevin/2.jpg')
    assert bucket.contents()['kevin/0.jpg'] == ORIGINAL
    for index in (1, 2):
        assert bucket.contents()[f'kevin/{index}.jpg'] == _clean()


@pytest.mark.django_db
def test_limited_runs_get_past_images_that_always_fail(bucket, upload):
    rows = [upload(f'kevin/{index}.jpg') for index in range(8)]
    bucket.before = lambda change: (
        _raise(ServiceUnavailable('503'))
        if change == ('download', 'kevin/0.jpg') else None)
    with pytest.raises(CommandError, match='--name kevin/0.jpg$'):
        _write('--limit', '3')
    assert '3 cleaned' in _run.output
    assert f'--after {rows[3].pk}' in _run.output
    assert '3 cleaned' in _write('--limit', '3', '--after', str(rows[3].pk))
    assert '1 cleaned' in _write('--limit', '3', '--after', str(rows[6].pk))
    assert bucket.contents()['kevin/7.jpg'] == _clean()

    # And with nothing to remember, because what is done does not count.
    bucket.before = lambda change: None
    assert '1 cleaned' in _write('--limit', '3')
    for expected in ('3 restored', '3 restored', '2 restored'):
        assert expected in _write('--restore', TODAY, '--limit', '3')


@pytest.mark.django_db
def test_images_of_another_type_are_counted(bucket, upload):
    upload('kevin/old.svg', b'<svg/>', 'image/svg+xml')
    upload('kevin/clip.mp4', b'video', 'video/mp4')
    assert '1 not looked at' in _run()


@pytest.mark.django_db
def test_a_finished_run_deletes_leftovers_of_deleted_uploads(bucket, upload):
    row = upload()
    bucket.after = lambda change: (
        _raise(Killed()) if change == ('upload', TEMPORARY) else None)
    with pytest.raises(Killed):
        _write()
    bucket.after = lambda change: None
    row.delete()
    del bucket.objects[NAME]
    # Someone else's, and one whose upload is there.
    bucket.add('kevin/other.cleaned', b'other')
    upload('kevin/still.jpg', _clean())
    bucket.objects['kevin/still.jpg.cleaned'] = bucket.objects[TEMPORARY]

    _run()
    assert TEMPORARY in bucket.objects
    assert '1 orphaned' in _write()
    assert TEMPORARY not in bucket.objects
    assert 'kevin/still.jpg.cleaned' not in bucket.objects
    assert 'kevin/other.cleaned' in bucket.objects


@pytest.mark.django_db
def test_the_report_does_not_depend_on_the_leftovers(bucket, upload, mocker):
    upload()
    mocker.patch.object(
        bucket, 'list_blobs', side_effect=ServiceUnavailable('503'))
    with pytest.raises(CommandError, match='not the leftover files'):
        _write()
    assert '1 cleaned' in _run.output
    assert f'metadata-backup/{TODAY}/' in _run.output
    assert 'not all looked for: ServiceUnavailable' in _run.output


@pytest.mark.django_db
def test_it_keeps_to_its_pace(bucket, upload, mocker):
    for index in range(3):
        upload(f'kevin/{index}.jpg')
    clock = mocker.patch(f'{COMMAND}.time')
    # Started and done: 0.1 s, 0.7 s and 0 s of work.
    clock.monotonic.side_effect = [0, 0.1, 10, 10.7, 20, 20]
    _run('--per-second', '2')
    assert [call.args[0] for call in clock.sleep.call_args_list] == (
        pytest.approx([0.4, 0, 0.5]))


@pytest.mark.django_db
def test_it_stops_after_too_many_failures(bucket, upload):
    first = upload('kevin/ok.jpg')
    for index in range(5):
        upload(f'kevin/{index}.jpg')
    bucket.before = lambda change: (
        None if 'ok.jpg' in change[1] else _raise(ServiceUnavailable('503')))
    with pytest.raises(CommandError, match='2 image'):
        _write('--max-errors', '2')
    assert 'Too many failures' in _run.output
    assert f'--after {first.pk}' in _run.output


# ---------------------------------------------------------------------------
# Putting the originals back
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_a_day_can_be_restored(bucket, upload):
    upload()
    upload('kevin/later.jpg')
    _write()
    before = dict(bucket.objects)

    output = _run('--restore', TODAY)
    assert '2 would be restored' in output
    assert bucket.objects == before

    assert '2 restored' in _write('--restore', TODAY)
    assert bucket.contents()[NAME] == ORIGINAL
    assert bucket.objects[NAME].metadata == {'f2z-create-token': 'token'}
    assert bucket.contents()['kevin/later.jpg'] == ORIGINAL
    assert bucket.contents()[BACKUP] == ORIGINAL

    assert '2 original already' in _write('--restore', TODAY)
    assert '2 cleaned' in _write()


@pytest.mark.django_db
def test_a_restore_leaves_what_this_command_did_not_write(bucket, upload):
    upload()
    gone = upload('kevin/gone.jpg')
    _write()
    bucket.add(NAME, b'uploaded since')
    gone.delete()
    before = dict(bucket.objects)
    assert '2 skipped, changed meanwhile' in _write('--restore', TODAY)
    assert bucket.objects == before


@pytest.mark.django_db
@pytest.mark.parametrize('when', ['before', 'after'])
def test_a_restore_can_stop_and_be_run_again(bucket, upload, when):
    upload()
    _write()
    setattr(bucket, when, lambda change: _raise(Killed()))
    with pytest.raises(Killed):
        _write('--restore', TODAY)
    assert bucket.contents()[NAME] == (
        ORIGINAL if when == 'after' else _clean())
    setattr(bucket, when, lambda change: None)
    _write('--restore', TODAY)
    assert bucket.contents() == {NAME: ORIGINAL, BACKUP: ORIGINAL}


@pytest.mark.django_db
def test_a_restore_of_another_day_finds_nothing(bucket, upload):
    upload()
    _write()
    before = dict(bucket.objects)
    _write('--restore', '2020-01-01')
    assert bucket.objects == before


def test_backups_are_not_where_an_upload_can_be():
    """An upload's name is `<username>/<file>`, so it has one slash."""
    assert BACKUP.count('/') == 3
    assert rm_exif.TEMPORARY_SUFFIX.lstrip('.') not in ALLOWED_EXTENSIONS
