"""Make every stored zPage preview image match the page's current body.

    python manage.py reconcile_zpage_preview_images

Run it once a rollout from a release without ``zPage.body_image`` has finished
and no pod or worker of that release is left. Safe to run at any time and to
repeat: a page that already matches is not written, and no freshness timestamp
moves. See ``docs/free2z/backend/zpage-preview-image-rollout.md``.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS

from dj.apps.g12f.models import zPage
from dj.apps.g12f.preview_image import backfill_body_images
from dj.apps.uploads.models import GenericFile


class Command(BaseCommand):
    help = "Make every stored zPage preview image match the current body."

    def handle(self, *args, **options):
        result = backfill_body_images(
            zPage,
            GenericFile.objects.using(DEFAULT_DB_ALIAS),
            DEFAULT_DB_ALIAS,
        )
        self.stdout.write(
            f"changed={result.changed} contended={result.contended}"
        )
        if result.contended:
            raise CommandError(
                f"{result.contended} page(s) were busy; run this again."
            )
