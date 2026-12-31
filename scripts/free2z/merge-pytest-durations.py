#!/usr/bin/env python3
"""Turn one CI run's shard measurements into the next committed .test_durations.

    gh run download RUN_ID --repo free2z/zuu --pattern 'backend-durations-*' --dir shards
    python scripts/free2z/merge-pytest-durations.py shards

Two things in a shard's file say nothing about its tests, and both are removed:

* The shard's first database test also paid for creating the test database.
  That test is recorded as an average one.
* Hosted runners differ in speed. Creating the database is the same work in
  every shard, so each shard's times are scaled by what it cost there.

The schema-rebuild tests named in check-pytest-durations.py cost a minute or a
few seconds depending on what ran before them. They never go below its floors.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
COMMITTED = ROOT / 'py/free2z/.test_durations'
# Creating the database takes 35 to 55 seconds on hosted runners. A first
# database test outside this range is something else.
CREATION_SECONDS = (20, 120)


class UnusableMeasurements(ValueError):
    """The shard files do not describe one whole run."""


def database_creation(shard, committed):
    """The first database test of ``shard`` and what creating the database cost.

    Tests run in path order, so it is the first one whose time grew by a
    database's worth over its record. A test without a record counts as average.
    Its own share of that time is a fraction of a second.
    """
    least, most = CREATION_SECONDS
    average = sum(committed.values()) / len(committed)
    grown = [test for test, seconds in shard.items() if seconds - committed.get(test, average) >= least]
    first = min(grown, default=None)
    if first is None or shard[first] > most:
        raise UnusableMeasurements(f'cannot tell what creating the database cost this shard (first test that grew: {first})')
    return first, shard[first]


def merge(shards, committed):
    """One duration per test, comparable across shards. ``shards`` maps number to file content."""
    if not shards or sorted(shards) != list(range(1, len(shards) + 1)):
        raise UnusableMeasurements(f'expected every shard of one run, found {sorted(shards)}')
    if sum(map(len, shards.values())) != len(set().union(*shards.values())):
        raise UnusableMeasurements('a test ran in more than one shard')
    creation = {number: database_creation(shard, committed) for number, shard in shards.items()}
    typical = sum(seconds for _test, seconds in creation.values()) / len(creation)
    merged = {}
    for number, shard in shards.items():
        first, seconds = creation[number]
        merged |= {test: max(0.001, round(measured * typical / seconds, 3))
                   for test, measured in shard.items() if test != first}
    average = round(sum(merged.values()) / max(1, len(merged)), 3)
    return merged | {first: average for first, _seconds in creation.values()}, creation


def require_whole_run(merged, committed):
    """A missing or stopped shard would leave its tests with no weight at all."""
    known = len(merged.keys() & committed.keys())
    if known < 0.95 * len(committed):
        raise UnusableMeasurements(f'only {known} of {len(committed)} recorded tests ran; every shard must have finished')


def read_shards(directory):
    shards = {}
    for path in directory.rglob('.test_durations'):
        name = re.fullmatch(r'backend-durations-(\d+)-\d+', path.parent.name)
        if not name or int(name[1]) in shards:
            raise UnusableMeasurements(f'expected one backend-durations-SHARD-ATTEMPT folder per shard, found {path.parent}')
        shards[int(name[1])] = json.loads(path.read_text())
    return shards


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--output', type=Path, default=COMMITTED)
    arguments = parser.parse_args()
    spec = importlib.util.spec_from_file_location('durations', Path(__file__).with_name('check-pytest-durations.py'))
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    try:
        committed = checker.load_duration_map(COMMITTED)
        merged, creation = merge(read_shards(arguments.directory), committed)
        require_whole_run(merged, committed)
    except UnusableMeasurements as error:
        raise SystemExit(f'ERROR: {error}') from None
    floors = {**dict.fromkeys(checker.MEASURED_MIGRATION_TESTS, checker.MEASURED_MIGRATION_FLOOR_SECONDS),
              checker.MEASURED_CORPUS_MIGRATION_TEST: checker.MEASURED_CORPUS_MIGRATION_FLOOR_SECONDS}
    for test in floors.keys() & merged.keys():
        merged[test] = max(merged[test], floors[test])
    arguments.output.write_text(json.dumps(merged, sort_keys=True, indent=4))
    checker.load_duration_map(arguments.output)
    for number, (first, seconds) in sorted(creation.items()):
        print(f'shard {number}: creating the database took {seconds:.1f}s, in {first}')
    print(f'{len(merged)} tests, {sum(merged.values()):.0f}s of work')


if __name__ == '__main__':
    sys.exit(main())
