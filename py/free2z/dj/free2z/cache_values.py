"""How the shared Redis caches store a value: as JSON, and nothing else.

``prod_settings.CACHES`` names both classes here. django-redis keeps a plain
``int`` as a Redis integer, so counters stay atomic; every other value goes
through :class:`JSONValueSerializer`. A value therefore has to be a string, a
number, a bool, ``None``, or a list or string-keyed dict of those. Anything
else raises ``TypeError`` when it is written. A tuple is stored as a list.
Bytes need a text encoding first (``dj.apps.search.drf_filters`` uses base64).

Development and tests use ``LocMemCache``, which accepts any Python object, so
the backend suite checks each value written there against the same rules
(``conftest.py``).
"""

import json
import logging

from django_redis.client import DefaultClient
from django_redis.serializers.base import BaseSerializer

logger = logging.getLogger(__name__)

#: The ``VERSION`` of every shared alias: part of each Redis key, and changed
#: whenever the stored format changes. Pods of two releases then never read
#: each other's values during a rolling deploy. Version 1 was the format before
#: JSON. A change starts every alias empty, and an OAuth sign-in cannot span the
#: two releases. The mobile callback runs in its own Deployment, which rolls
#: before the web pods that store the state. While mobile social sign-in is
#: enabled, a change therefore interrupts it until the web pods have rolled.
CACHE_FORMAT_VERSION = 2

#: Cloud Logging ``jsonPayload.event`` for a stored value that is not JSON.
CACHE_VALUE_REJECTED_EVENT = "cache_value_rejected"


class CacheValueRejected(ValueError):
    """A stored value is not in this module's format. Never quotes the value."""


class JSONValueSerializer(BaseSerializer):
    """Strict JSON text. No encoder hook, so an unsupported type is an error."""

    def dumps(self, value):
        return json.dumps(value, separators=(",", ":")).encode("ascii")

    def loads(self, value):
        try:
            return json.loads(bytes(value).decode("utf-8"))
        except (TypeError, ValueError, RecursionError):
            # ``from None``: the parser's own error carries the document.
            raise CacheValueRejected(
                "a cached value is not in the expected format"
            ) from None


def _log_rejected():
    logger.warning(json.dumps(
        {
            "severity": "WARNING",
            "message": "A cached value could not be read and counts as a miss.",
            "event": CACHE_VALUE_REJECTED_EVENT,
        },
        separators=(",", ":"),
    ))


class JSONCacheClient(DefaultClient):
    """django-redis's client, for which an unreadable value is a miss."""

    def get(self, key, default=None, version=None, client=None):
        try:
            return super().get(
                key, default=default, version=version, client=client,
            )
        except CacheValueRejected:
            _log_rejected()
            return default

    def get_many(self, keys, version=None, client=None):
        keys = list(keys)
        try:
            return super().get_many(keys, version=version, client=client)
        except CacheValueRejected:
            # One unreadable value must not hide the readable ones.
            missing = object()
            values = {
                key: self.get(key, missing, version=version, client=client)
                for key in keys
            }
            return {k: v for k, v in values.items() if v is not missing}

    def _incr(self, key, delta=1, version=None, client=None, ignore_key_check=False):
        try:
            return super()._incr(
                key, delta=delta, version=version, client=client,
                ignore_key_check=ignore_key_check,
            )
        except TypeError:
            # Redis refused to increment a value that is not an integer, and
            # reading it found nothing to add to. Django's answer for "there is
            # no counter here" is ValueError, which every caller handles.
            raise ValueError("the cached value is not a counter") from None
