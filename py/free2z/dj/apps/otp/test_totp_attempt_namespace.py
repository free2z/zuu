"""The shared TOTP attempt budget is scoped to one deployment environment.

Environments can share one cache database. Before this namespace, the
attempt key was ``totp-attempts:<scope>:<id>`` alone, so the same account id
and scope in two environments shared one budget: failures in one could lock
the other out, and a success in one cleared the other's counter.

Every test below runs two "environments" against the SAME cache (the test
cache is process-wide) and switches only ``TOTP_ATTEMPT_NAMESPACE``, which is
exactly the shape of the deployment hazard.
"""
from types import SimpleNamespace

import pyotp
import pytest
from django.core.cache import cache
from django.utils import timezone

from dj.apps.otp import utils as otp_utils
from dj.apps.otp.models import OTPSecret
from dj.apps.otp.utils import (
    TOTP_ATTEMPT_LIMIT,
    TotpGate,
    check_user_totp,
    claim_totp_attempt,
    clear_totp_attempt,
)

SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def frozen_now(mocker):
    now = timezone.now().replace(microsecond=0)
    mocker.patch.object(otp_utils, "timezone", SimpleNamespace(now=lambda: now))
    return now


def test_same_scope_and_id_are_isolated_between_environments(settings):
    settings.TOTP_ATTEMPT_NAMESPACE = "env-a"
    for expected in range(1, TOTP_ATTEMPT_LIMIT + 2):
        assert claim_totp_attempt("account", 42, 300) == expected

    settings.TOTP_ATTEMPT_NAMESPACE = "env-b"
    # env-a's exhausted budget is invisible here.
    assert claim_totp_attempt("account", 42, 300) == 1
    # A success in env-b clears env-b only.
    clear_totp_attempt("account", 42)

    settings.TOTP_ATTEMPT_NAMESPACE = "env-a"
    assert claim_totp_attempt("account", 42, 300) == TOTP_ATTEMPT_LIMIT + 2


def test_within_one_environment_reservation_and_reset_are_unchanged(settings):
    settings.TOTP_ATTEMPT_NAMESPACE = "env-a"
    assert [claim_totp_attempt("social", 7, 300) for _ in range(3)] == [1, 2, 3]
    # Scopes and identifiers still do not share a counter.
    assert claim_totp_attempt("zcash", 7, 300) == 1
    assert claim_totp_attempt("social", 8, 300) == 1
    clear_totp_attempt("social", 7)
    assert claim_totp_attempt("social", 7, 300) == 1


@pytest.mark.parametrize("namespace", [None, ""])
def test_missing_namespace_fails_closed(settings, namespace):
    settings.TOTP_ATTEMPT_NAMESPACE = namespace
    assert claim_totp_attempt("account", 42, 300) is None
    # Best-effort cleanup never raises into a successful login.
    clear_totp_attempt("account", 42)


def test_missing_namespace_setting_fails_closed(settings):
    del settings.TOTP_ATTEMPT_NAMESPACE
    assert claim_totp_attempt("account", 42, 300) is None


def test_namespace_is_hashed_into_a_bounded_key(settings):
    settings.TOTP_ATTEMPT_NAMESPACE = "x" * 100_000
    key = otp_utils._totp_attempt_key("account", 42)
    assert "x" * 10 not in key
    assert len(key) < 128
    assert key.startswith("totp-attempts:v2:")
    assert key.endswith(":account:42")
    assert claim_totp_attempt("account", 42, 300) == 1


def test_counter_store_failure_still_fails_closed(settings, mocker):
    settings.TOTP_ATTEMPT_NAMESPACE = "env-a"
    mocker.patch.object(otp_utils.cache, "add", side_effect=RuntimeError("down"))
    assert claim_totp_attempt("account", 42, 300) is None


@pytest.mark.django_db
def test_exhausted_gate_in_one_environment_does_not_lock_another(
    settings, creator_factory, frozen_now,
):
    """End to end through the shared gate every credential issuer uses."""
    user = creator_factory()
    OTPSecret.objects.create(user=user, secret=SECRET, is_active=True)
    code = pyotp.TOTP(SECRET).at(frozen_now)

    settings.TOTP_ATTEMPT_NAMESPACE = "env-a"
    for _ in range(TOTP_ATTEMPT_LIMIT):
        assert check_user_totp(user, "000000") is TotpGate.REFUSED
    # env-a is now out of budget: even the right code is refused there.
    assert check_user_totp(user, code) is TotpGate.EXHAUSTED

    settings.TOTP_ATTEMPT_NAMESPACE = "env-b"
    assert check_user_totp(user, code) is TotpGate.VERIFIED

    # env-b's success did not reset env-a's counter.
    settings.TOTP_ATTEMPT_NAMESPACE = "env-a"
    OTPSecret.objects.filter(user=user).update(last_used_at=None)
    assert check_user_totp(user, code) is TotpGate.EXHAUSTED
