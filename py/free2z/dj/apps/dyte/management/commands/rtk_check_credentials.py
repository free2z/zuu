"""Verify the RealtimeKit control-plane credential with one read-only call.

    python manage.py rtk_check_credentials

Performs exactly one ``GET meetings?page_no=1&per_page=1`` (list meetings) --
no meeting, participant, recording or preset is created or changed -- and
prints one JSON line with the auth mode (always ``v4``) and the provider's
HTTP status. It
prints no credential, header, URL or provider body. Exit status 0 when the
provider accepted the credential, 1 otherwise, so a detached Kubernetes Job
reports the verdict in its own completion state.

The legacy v2 Basic mode was retired (zuu#1275). ``--mode`` still accepts
``auto`` and ``v4`` so existing runbooks and Jobs keep working; both probe the
v4 credential.
"""
import json
import sys

from django.core.management.base import BaseCommand

from dj.apps.dyte.client import (
    CONFIGURED_MODES, DyteClient, ProviderError, mode_report,
)


class Command(BaseCommand):
    help = (
        "One read-only RealtimeKit list-meetings call; prints the auth mode "
        "and HTTP status (never a secret). Exit 1 unless the provider "
        "accepted the credential."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--mode', choices=CONFIGURED_MODES, default=None,
            help="Accepted for compatibility; v4 is the only mode.",
        )

    def handle(self, *args, mode=None, **options):
        client = DyteClient()
        report = {
            'event': 'rtk_credentials_check',
            **mode_report(),
            'requested_mode': mode or 'configured',
            'auth_mode': client.auth_mode,
            'operation': 'list_meetings',
        }
        try:
            response = client.list_meetings(per_page=1)
        except ProviderError as exc:
            report.update(ok=False, status=exc.status or 0,
                          error=type(exc).__name__)
            if exc.provider_code is not None:
                report['provider_code'] = exc.provider_code
        else:
            report.update(ok=True, status=response.status_code)
        self.stdout.write(json.dumps(report, separators=(',', ':')))
        if not report['ok']:
            sys.exit(1)
