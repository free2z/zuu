from django.core.files.base import File
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand

from dj.apps.uploads.image_metadata import remove_metadata
from dj.apps.uploads.models import IMAGE_MIME_TYPE_VALUES, GenericFile


def replace_stored_file(name, content):
    """
    Put `content` where `name` is stored, under the same name.

    The storage does not overwrite, so the old file has to go first. The new
    one is stored beside it before that, and stays there if the last step
    fails.
    """
    beside = default_storage.save(f'{name}.cleaned', content)
    try:
        default_storage.delete(name)
        saved = default_storage.save(name, content)
        if saved != name:
            raise RuntimeError(f'it was stored as {saved}')
    except Exception as exc:
        raise RuntimeError(
            f'could not replace it; the new file is at {beside}') from exc
    default_storage.delete(beside)


class Command(BaseCommand):
    help = 'Removes embedded metadata from all image files'

    def handle(self, *args, **options):
        self.stdout.write('Starting metadata removal process...')
        image_files = GenericFile.objects.filter(
            mime_type__in=IMAGE_MIME_TYPE_VALUES,
        )
        count = image_files.count()
        for processed, file_obj in enumerate(image_files, 1):
            name = file_obj.file.name
            self.stdout.write(f'Processing file {processed} / {count}: {name}')
            try:
                with file_obj.file.open('rb') as original:
                    altered_image = remove_metadata(original)
                if altered_image:
                    replace_stored_file(name, File(altered_image, name=name))
                    self.stdout.write(f'Successfully updated file: {name}')
            except Exception as e:
                self.stderr.write(f'Error processing file {name}: {e}')
        self.stdout.write('Metadata removal process completed.')
