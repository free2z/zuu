"""
Remove the embedded metadata of images that are already stored.

New uploads lose theirs before they are stored (``uploads.image_metadata``).
This command runs the same code over the images in the bucket, one at a time,
and changes nothing unless it is told to.

What it does with one image
---------------------------
1. Reads it and cleans it in a temporary file. An image that is clean already
   is left alone, and so is one that cannot be cleaned, which is listed.
2. Copies the original to ``metadata-backup/<date>/<name>``.
3. Stores the cleaned file as ``<name>.cleaned`` and compares its checksum with
   what was sent.
4. Copies that over the original, in one step on the server and only if the
   original is still the one that was read. Readers get the old image or the
   new one, never a missing one.
5. Deletes ``<name>.cleaned``.

A run that goes through every image ends by deleting any ``.cleaned`` file whose
upload was deleted between two runs.

It can be stopped anywhere and run again. Until step 4 the original is in its
place, and steps 2 and 3 accept what an earlier run left if it is the same
bytes. After step 4 the image is clean, and the next run only does step 5.

Step 4 holds the row's lock, which deleting an upload takes too, so an image
that is being deleted is not written back.

Backups
-------
Backups, and ``.cleaned`` files, are not served: every ``/uploadz/`` address is
authorized by the row that names it, and no row names these. Backups do
contain the original metadata, also of images whose owner deletes them later.
Delete a date's backups as soon as its result is accepted::

    gcloud storage rm --recursive gs://<bucket>/metadata-backup/<date>/

``--restore <date>`` copies them back instead. An image that was changed by
anything else since, or whose row is gone, is left as it is.

Usage
-----
::

    # report only: reads images, writes nothing
    manage.py rm_exif --limit 100

    # one image, for real
    manage.py rm_exif --name kevin/photo.jpg --write --bucket <bucket>

    # all of them, changing a few hundred at a time. Each run prints where the
    # next one starts, and names the images that failed.
    manage.py rm_exif --limit 500 --write --bucket <bucket>
    manage.py rm_exif --limit 500 --after 1234 --write --bucket <bucket>

    # undo a day, report first
    manage.py rm_exif --restore 2026-12-31
    manage.py rm_exif --restore 2026-12-31 --write --bucket <bucket>

``--write`` needs ``--bucket`` to name the configured bucket, and only runs in
production: the other environments use the same bucket, and their databases
cannot say which of its objects are still in use.
"""
import base64
import time
from collections import Counter
from datetime import date
from shlex import quote
from tempfile import SpooledTemporaryFile

import google_crc32c
from django.conf import settings
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from google.api_core.exceptions import NotFound, PreconditionFailed

from dj.apps.uploads.image_metadata import remove_metadata
from dj.apps.uploads.management.commands.backfill_upload_content_types import (
    CDN_INVALIDATION_COMMAND,
)
from dj.apps.uploads.models import IMAGE_MIME_TYPE_VALUES, GenericFile

BACKUP_PREFIX = 'metadata-backup'
TEMPORARY_SUFFIX = '.cleaned'
# On a cleaned object: the checksum of the original it replaced, so that a
# restore can tell this command's work from anyone else's.
REPLACED_METADATA_KEY = 'f2z-metadata-removed-from'
_ATTRIBUTES = (
    'content_type', 'cache_control', 'content_disposition',
    'content_language',
)


# Outcomes that count towards --limit.
CHANGES = frozenset({
    'cleaned', 'would be cleaned', 'restored', 'would be restored'})


class Conflict(Exception):
    """The object, its backup or its row is not as this command left it."""


class RowGone(Exception):
    """The upload was deleted, or renamed, while it was being processed."""


def checksum(fileobj) -> str:
    """CRC32C the way GCS reports it."""
    result = google_crc32c.Checksum()
    fileobj.seek(0)
    while block := fileobj.read(1024 * 1024):
        result.update(block)
    return base64.b64encode(result.digest()).decode()


def copy_object(bucket, source, name, *, over):
    """
    Copy the blob `source` to `name` in one step, attributes included, if what
    is at `name` still has generation `over` (0: nothing). A copy that is
    already there counts as done: a lost response is retried and refused.
    """
    try:
        bucket.copy_blob(
            source, bucket, name,
            if_generation_match=over,
            if_source_generation_match=source.generation,
        )
    except PreconditionFailed as exc:
        current = bucket.get_blob(name)
        if current is None or current.crc32c != source.crc32c:
            raise Conflict(f'{name} is not what it was') from exc


def store_cleaned(bucket, original, cleaned):
    """
    Store `cleaned` beside `original` under its temporary name, reusing what an
    earlier run left there if it is the same. Returns the blob, verified.
    """
    name = original.name + TEMPORARY_SUFFIX
    expected = checksum(cleaned)
    leftover = bucket.get_blob(name)
    if leftover is None or leftover.crc32c != expected:
        blob = bucket.blob(name)
        for attribute in _ATTRIBUTES:
            setattr(blob, attribute, getattr(original, attribute))
        blob.metadata = {
            **(original.metadata or {}),
            REPLACED_METADATA_KEY: original.crc32c,
        }
        cleaned.seek(0)
        try:
            blob.upload_from_file(
                cleaned,
                content_type=original.content_type,
                if_generation_match=leftover.generation if leftover else 0,
            )
        except PreconditionFailed:
            pass  # sent twice because an answer was lost, or not: see below
        leftover = bucket.get_blob(name)
    if leftover is None or leftover.crc32c != expected:
        raise Conflict(f'{name} was not stored as it was sent')
    return leftover


def replace_live(bucket, row_id, name, source, *, over):
    """Copy `source` over the live object of a row that still exists."""
    with transaction.atomic():
        if not GenericFile.objects.select_for_update().filter(
                pk=row_id, file=name).exists():
            raise RowGone(name)
        copy_object(bucket, source, name, over=over)


def discard(bucket, blob):
    if blob is None:
        return
    try:
        bucket.delete_blob(blob.name, if_generation_match=blob.generation)
    except (NotFound, PreconditionFailed):
        pass


class Command(BaseCommand):
    help = (
        'Report (and with --write, remove) the embedded metadata of stored '
        'images. Originals are kept under a dated backup prefix; --restore '
        'puts them back.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--write', action='store_true',
            help='Actually change objects. Without it, report only.')
        parser.add_argument(
            '--bucket', default='',
            help='Required with --write: the name of the bucket you mean to '
                 'change. It must be the configured one.')
        parser.add_argument(
            '--restore', type=date.fromisoformat, metavar='YYYY-MM-DD',
            help='Put back the originals that were backed up on this date.')
        parser.add_argument(
            '--name', action='append', default=[], dest='names',
            help='Only the image stored under this name. Can be repeated.')
        parser.add_argument(
            '--limit', type=int, default=0,
            help='Change at most this many images, or report that many that '
                 'would be (0: no limit). Others do not count.')
        parser.add_argument(
            '--after', type=int, default=0, metavar='ID',
            help='Start after this upload, as printed by the last run.')
        parser.add_argument(
            '--per-second', type=float, default=2.0, dest='per_second',
            help='At most this many images a second (default 2).')
        parser.add_argument(
            '--max-errors', type=int, default=10, dest='max_errors',
            help='Stop once this many images have failed (default 10).')

    def handle(self, *args, **options):
        if options['limit'] < 0 or options['per_second'] <= 0:
            raise CommandError(
                '--limit must be >= 0 and --per-second more than 0.')
        self.write_changes = options['write']
        self.bucket = self._bucket(options['bucket'])
        self.totals = Counter()
        self.today = timezone.now().date()
        self.last_id = options['after']
        self.failed = []

        if options['restore']:
            work, process = self._backups(options), self._restore
        else:
            work, process = self._uploads(options), self._clean
        if not self.write_changes:
            self.stdout.write('Report only: nothing is changed.')
        finished = self._run(work, process, options)
        sweep_error = None
        if finished and self.write_changes and not (
                options['restore'] or options['names']):
            try:
                self._discard_orphans()
            except Exception as exc:
                # Not before the report, which says what has been changed.
                sweep_error = exc
                self.stderr.write(
                    f'Leftover {TEMPORARY_SUFFIX} files were not all looked '
                    f'for: {type(exc).__name__}: {exc}')
        self._summarize(finished, options)
        if sweep_error:
            raise CommandError(
                'every image was done, but not the leftover files. Run it '
                'again.') from sweep_error

    # -- setup ------------------------------------------------------------
    def _bucket(self, named):
        bucket = getattr(default_storage, 'bucket', None)
        if bucket is None:
            raise CommandError(
                'the default storage has no GCS bucket; run this where one '
                'is configured.')
        configured = settings.GS_BUCKET_NAME
        if self.write_changes and not named:
            raise CommandError(
                '--write also requires --bucket <name>. The configured '
                f'bucket is {configured!r}.')
        if named and named != configured:
            raise CommandError(
                f'--bucket {named!r} does not match the configured bucket '
                f'{configured!r}. Refusing to run.')
        if self.write_changes and settings.NAMESPACE != 'prod':
            raise CommandError(
                '--write only runs in production. Namespace '
                f'{settings.NAMESPACE!r} uses the same bucket, and its '
                'database cannot say which objects are still in use.')
        return bucket

    def _uploads(self, options):
        rows = GenericFile.objects.filter(
            pk__gt=options['after']).exclude(file='')
        if options['names']:
            rows = rows.filter(file__in=options['names'])
        # From before uploads were limited to the types this knows.
        self.other_images = rows.filter(
            mime_type__startswith='image',
        ).exclude(mime_type__in=IMAGE_MIME_TYPE_VALUES).count()
        rows = rows.filter(mime_type__in=IMAGE_MIME_TYPE_VALUES)
        return rows.order_by('pk').values_list('pk', 'file').iterator()

    def _backups(self, options):
        prefix = f'{BACKUP_PREFIX}/{options["restore"].isoformat()}/'
        for backup in self.bucket.list_blobs(prefix=prefix):
            name = backup.name.removeprefix(prefix)
            if not options['names'] or name in options['names']:
                yield backup, name

    def _discard_orphans(self):
        """Delete this command's temporary files that no upload is left for."""
        for blob in self.bucket.list_blobs(
                match_glob=f'**{TEMPORARY_SUFFIX}'):
            if (not blob.name.endswith(TEMPORARY_SUFFIX)
                    or REPLACED_METADATA_KEY not in (blob.metadata or {})):
                continue  # not one of ours
            name = blob.name.removesuffix(TEMPORARY_SUFFIX)
            if not GenericFile.objects.filter(file=name).exists():
                discard(self.bucket, blob)
                self.totals['orphaned .cleaned files deleted'] += 1

    # -- the loop ---------------------------------------------------------
    def _run(self, work, process, options) -> bool:
        """Returns whether there was nothing left to do."""
        interval = 1 / options['per_second']
        changes = 0
        before_failures = self.last_id
        for key, name in work:
            if options['limit'] and changes >= options['limit']:
                return False
            started = time.monotonic()
            self.totals['images'] += 1
            try:
                outcome = process(key, name)
            except (Conflict, RowGone) as exc:
                outcome = 'skipped, changed meanwhile'
                self._note(name, outcome, exc)
            except Exception as exc:
                outcome = 'failed'
                self._note(name, outcome, f'{type(exc).__name__}: {exc}')
            self.totals[outcome] += 1
            changes += outcome in CHANGES
            if outcome == 'failed':
                self.failed.append(name)
                if len(self.failed) >= options['max_errors'] > 0:
                    # Something is wrong with more than these images, so the
                    # next run is to try them again.
                    self.stderr.write('Too many failures, stopping.')
                    self.last_id = before_failures
                    return False
            if not options['restore']:
                self.last_id = key
                if not self.failed:
                    before_failures = key
            time.sleep(max(0, interval - (time.monotonic() - started)))
        return True

    def _note(self, name, outcome, detail=''):
        self.stderr.write(f'{name}: {outcome}' + (
            f' ({detail})' if detail else ''))

    # -- one image --------------------------------------------------------
    def _clean(self, row_id, name) -> str:
        original = self.bucket.get_blob(name)
        if original is None:
            self._note(name, 'missing from the bucket')
            return 'missing'
        if original.content_encoding:
            # Reading it would undo the encoding its attributes promise.
            self._note(name, 'cannot be cleaned', original.content_encoding)
            return 'cannot be cleaned'
        with SpooledTemporaryFile(
                max_size=settings.FILE_UPLOAD_MAX_MEMORY_SIZE,
                dir=settings.FILE_UPLOAD_TEMP_DIR) as content:
            # Not with `original`: a download replaces its attributes and
            # generation with those of the response.
            self.bucket.blob(name).download_to_file(
                content, if_generation_match=original.generation)
            try:
                cleaned = remove_metadata(content)
            except Exception as exc:
                self._note(name, 'cannot be cleaned', exc)
                return 'cannot be cleaned'
        if cleaned is None:
            if self.write_changes:
                discard(
                    self.bucket,
                    self.bucket.get_blob(name + TEMPORARY_SUFFIX))
            return 'clean already'
        with cleaned:
            if not self.write_changes:
                self.stdout.write(f'{name}: has metadata')
                return 'would be cleaned'
            backup = f'{BACKUP_PREFIX}/{self.today.isoformat()}/{name}'
            copy_object(self.bucket, original, backup, over=0)
            temporary = store_cleaned(self.bucket, original, cleaned)
        try:
            replace_live(
                self.bucket, row_id, name, temporary,
                over=original.generation)
        except Conflict:
            discard(self.bucket, temporary)
            raise
        except RowGone:
            # Nobody will ask for this one back.
            for leftover in (temporary, self.bucket.get_blob(backup)):
                discard(self.bucket, leftover)
            raise
        self.stdout.write(f'{name}: cleaned')
        discard(self.bucket, temporary)
        return 'cleaned'

    def _restore(self, backup, name) -> str:
        row_id = GenericFile.objects.filter(
            file=name).values_list('pk', flat=True).first()
        if row_id is None:
            raise RowGone(name)
        current = self.bucket.get_blob(name)
        if current is not None:
            if current.crc32c == backup.crc32c:
                return 'original already'
            if (current.metadata or {}).get(
                    REPLACED_METADATA_KEY) != backup.crc32c:
                raise Conflict('it is not the cleaned copy of this backup')
        if not self.write_changes:
            self.stdout.write(f'{name}: has a backup')
            return 'would be restored'
        replace_live(
            self.bucket, row_id, name, backup,
            over=current.generation if current else 0)
        self.stdout.write(f'{name}: restored')
        return 'restored'

    # -- the end ----------------------------------------------------------
    def _summarize(self, finished, options):
        self.stdout.write('')
        for label, count in self.totals.items():
            self.stdout.write(f'{count:8} {label}')
        if not options['restore'] and self.other_images:
            self.stdout.write(
                f'{self.other_images:8} not looked at: images of another type')
        if self.totals['cleaned']:
            self.stdout.write(
                f'Originals are under {BACKUP_PREFIX}/{self.today}/. They '
                'contain the metadata: delete them once this is accepted.')
        if self.totals['cleaned'] or self.totals['restored']:
            self.stdout.write(
                'Cloud CDN can serve the previous files for up to an hour. '
                f'To drop them now:\n{CDN_INVALIDATION_COMMAND}')
        if not finished:
            self.stdout.write(
                'To continue: run it again' + (
                    '' if options['restore'] else
                    f' with --after {self.last_id}'))
        if self.failed:
            raise CommandError(
                f'{len(self.failed)} image(s) failed. To try them again:'
                + ''.join(f' --name {quote(name)}' for name in self.failed))
