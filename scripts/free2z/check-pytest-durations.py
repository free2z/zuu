#!/usr/bin/env python3
"""Fail closed when pytest-split's committed duration map is unusable."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any


class InvalidDurationFile(ValueError):
    """The duration file cannot provide trustworthy per-test weights."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise InvalidDurationFile(f"duplicate node ID: {key!r}")
        result[key] = value
    return result


def _reject_nonstandard_number(value: str) -> None:
    raise InvalidDurationFile(f"non-standard JSON number: {value}")


def load_duration_map(path: Path) -> dict[str, int | float]:
    try:
        with path.open(encoding="utf-8") as stream:
            data = json.load(
                stream,
                object_pairs_hook=_unique_object,
                parse_constant=_reject_nonstandard_number,
            )
    except (OSError, UnicodeError, json.JSONDecodeError, InvalidDurationFile) as exc:
        raise InvalidDurationFile(f"cannot read valid JSON: {exc}") from exc

    if not isinstance(data, dict) or not data:
        raise InvalidDurationFile("expected a nonempty JSON object of test node IDs to durations")

    for node_id, seconds in data.items():
        if not isinstance(node_id, str) or not node_id or "::" not in node_id:
            raise InvalidDurationFile(f"invalid pytest node ID: {node_id!r}")
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise InvalidDurationFile(f"duration for {node_id!r} must be a number")
        try:
            finite = math.isfinite(seconds)
        except (OverflowError, TypeError):
            finite = False
        if not finite or seconds <= 0:
            raise InvalidDurationFile(
                f"duration for {node_id!r} must be finite and greater than zero"
            )

    # Intentionally do not compare the whole map with pytest's current
    # collection: new tests are valid and pytest-split gives them the average
    # measured duration until the next successful refresh. The migration floor
    # below only rejects weights that CI has already shown are too small.
    _reject_underweighted_migrations(data)
    _reject_underweighted_corpus(data)
    return data


# These schema-rebuild tests measured about a minute on CI (setup, call, and
# teardown). least_duration stacks them on one 600s shard when the file still
# says they take under 15s. The floor is below every recorded measurement.
MEASURED_MIGRATION_FLOOR_SECONDS = 40.0
# Shard 7 ran this corpus for 158.89s of call time on 2026-11-30 while the
# duration file still said 55.86s. The 600s budget then stopped the shard
# during a later test. The floor stays under that call measurement.
MEASURED_CORPUS_FLOOR_SECONDS = 150.0
MEASURED_CORPUS_TESTS = (
    "dj/apps/g12f/test_zpage_variants.py::test_the_migration_series_runs_on_a_realistic_corpus",
)
MEASURED_MIGRATION_TESTS = (
    "dj/apps/dyte/test_migrations.py::test_lifecycle_schema_migrates_both_ways_and_old_inserts_get_db_defaults",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_a_duplicate_fails_the_index_build_and_leaves_no_invalid_index",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_a_held_table_lock_is_retried_then_fails_without_half_applying",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_a_non_owner_is_refused_before_any_ddl",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_a_row_an_old_pod_has_locked_makes_one_batch_retry",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_an_invalid_index_left_by_an_earlier_run_is_rebuilt",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_forward_backfills_every_existing_row_in_batches",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_forwards_is_idempotent",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_negative_control_without_the_db_default_an_old_pod_breaks_the_deploy",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_old_code_keeps_working_against_the_new_schema",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_reverse_drops_the_column_trigger_and_function",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_rows_an_old_pod_inserts_while_the_migration_runs_all_get_one",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_set_not_null_is_proven_by_the_validated_check_not_a_scan",
    "dj/apps/g12f/test_migration_0114_creator_public_id.py::test_the_same_interleaving_with_the_real_phase_one_succeeds",
    "dj/apps/handles/tests/test_migrations.py::test_a_plain_case_insensitive_index_cannot_be_built_over_this_fixture",
    "dj/apps/handles/tests/test_migrations.py::test_after_forward_the_database_refuses_new_case_duplicates",
    "dj/apps/handles/tests/test_migrations.py::test_an_emptied_table_rolls_back_and_forward_again_identically",
    "dj/apps/handles/tests/test_migrations.py::test_forward_resolves_collisions_without_touching_a_username",
    "dj/apps/handles/tests/test_migrations.py::test_rollback_refuses_to_drop_bindings",
    "dj/apps/handles/tests/test_migrations.py::test_rolling_back_the_reservation_keeps_every_row",
    "dj/apps/handles/tests/test_migrations.py::test_the_documented_residuals_of_the_username_index",
    "dj/apps/handles/tests/test_migrations.py::test_the_reservation_is_idempotent",
)


def _reject_underweighted_corpus(durations: dict[str, int | float]) -> None:
    low = [
        f"{node_id} is {durations[node_id]}s, below the {MEASURED_CORPUS_FLOOR_SECONDS}s floor"
        for node_id in MEASURED_CORPUS_TESTS
        if node_id in durations and durations[node_id] < MEASURED_CORPUS_FLOOR_SECONDS
    ]
    if low:
        raise InvalidDurationFile("corpus tests are under-weighted:\n" + "\n".join(low))


def _reject_underweighted_migrations(durations: dict[str, int | float]) -> None:
    low = [
        f"{node_id} is {durations[node_id]}s, below the {MEASURED_MIGRATION_FLOOR_SECONDS}s floor"
        for node_id in MEASURED_MIGRATION_TESTS
        if node_id in durations and durations[node_id] < MEASURED_MIGRATION_FLOOR_SECONDS
    ]
    if low:
        raise InvalidDurationFile("migration tests are under-weighted:\n" + "\n".join(low))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="pytest-split JSON duration file")
    args = parser.parse_args()

    try:
        durations = load_duration_map(args.path)
    except InvalidDurationFile as exc:
        print(f"ERROR: {args.path}: {exc}", file=sys.stderr)
        return 1

    print(f"OK: {args.path} contains {len(durations)} valid per-test durations")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
