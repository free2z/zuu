"""Management-command contracts for the pricing observability surface."""
from pathlib import Path
from types import SimpleNamespace




_REPO_ROOT = Path(__file__).resolve().parents[6]




def _snapshot(**overrides):
    payload = {
        "zec_usd": "1000.000000",
        "median_usd": "1000.000000",
        "num_sources": 3,
        "tuzis_per_zec": "90000.0000",
        "rejected": {"glitch": "1250.000000"},
    }
    payload.update(overrides)
    return SimpleNamespace(**payload)




def test_refresh_zec_price_skips_system_checks(monkeypatch):
    """tuzi#3008: the once-a-minute CronJob must not pay for system checks.

    The checks import the whole urlconf; at the CronJob's CPU limit that was
    the bulk of a run and pushed it past activeDeadlineSeconds. Drive the
    command the way ``manage.py`` does (``run_from_argv`` honours
    ``requires_system_checks``; ``call_command`` skips checks regardless), so
    this fails if the opt-out is removed.
    """
    from django.core.management.base import BaseCommand

    from dj.apps.pricing.management.commands import refresh_zec_price

    def _no_checks(*args, **kwargs):
        raise AssertionError("refresh_zec_price ran Django system checks")

    monkeypatch.setattr(BaseCommand, "check", _no_checks)
    monkeypatch.setattr(refresh_zec_price, "refresh_snapshot", lambda: _snapshot())

    command = refresh_zec_price.Command()
    assert command.requires_system_checks == []
    command.run_from_argv(["manage.py", "refresh_zec_price"])


def test_refresh_zec_price_prints_the_stored_snapshot(monkeypatch, capsys):
    from dj.apps.pricing.management.commands import refresh_zec_price

    monkeypatch.setattr(refresh_zec_price, "refresh_snapshot", lambda: _snapshot())
    refresh_zec_price.Command().run_from_argv(["manage.py", "refresh_zec_price"])

    out = capsys.readouterr().out
    assert "ZEC=$1000.000000" in out
    assert "from 3 sources" in out
    assert "rejected outliers" in out
