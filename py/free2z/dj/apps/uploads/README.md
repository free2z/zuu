# dj.apps.uploads

Upload to GCS with private, members, public access permissions.

## Reading material

https://docs.djangoproject.com/en/4.1/topics/http/file-uploads/


## Embedded metadata

Images are stored without their EXIF, XMP, IPTC and comments, or not at all.
`image_metadata.py` says how, for each format.

`manage.py rm_exif` does the same for images that are already stored. It only
reports unless it is given `--write`, keeps the originals under a dated backup
prefix, and `--restore <date>` puts them back. Its docstring has the steps, the
usage, and when to delete the backups.
