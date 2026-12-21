"""Test-only clock pin for pyotp 2.12.

Production verification passes an aware datetime into ``TOTP.timecode`` and
does not replace ``pyotp.totp.datetime``. These tests do both: they freeze
``TOTP.now()`` and they install a ``datetime`` subclass so ``isinstance``
checks inside pyotp accept the frozen instant. pyotp 2.12 reads ``time.time()``
from ``now()``, and its ``timecode()`` rejects any datetime that is not an
instance of the replaced class. A value Django reloads from Postgres is a
plain datetime, so the second consume in a test would TypeError and fail
closed. Coerce those reloaded values to a Unix timestamp first.
"""
import calendar
from datetime import datetime

import pyotp


def pin_pyotp_212_clock(monkeypatch, frozen_datetime_cls, unix_time):
    if not callable(unix_time):
        stamp = unix_time

        def unix_time():
            return stamp

    monkeypatch.setattr(pyotp.totp.time, "time", unix_time)
    original = pyotp.TOTP.timecode

    def timecode(self, for_time):
        if isinstance(for_time, datetime) and not isinstance(for_time, frozen_datetime_cls):
            if for_time.tzinfo is not None:
                for_time = calendar.timegm(for_time.utctimetuple())
            else:
                for_time = for_time.replace(microsecond=0).timestamp()
        return original(self, for_time)

    monkeypatch.setattr(pyotp.TOTP, "timecode", timecode)
