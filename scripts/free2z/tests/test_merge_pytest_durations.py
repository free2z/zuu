import importlib.util
from pathlib import Path
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'merge-pytest-durations.py'
spec = importlib.util.spec_from_file_location('merge_pytest_durations', SCRIPT)
durations = importlib.util.module_from_spec(spec)
spec.loader.exec_module(durations)


class MergeDurations(unittest.TestCase):
    committed = {'a.py::first': 0.1, 'a.py::slow': 9.0, 'b.py::first': 0.2, 'b.py::removed': 5.0}

    def test_runner_speed_and_database_creation_are_taken_out(self):
        # The second runner is half as fast: the same work, twice the seconds.
        merged, creation = durations.merge({
            1: {'a.py::first': 30.0, 'a.py::slow': 10.0, 'a.py::new': 1.0},
            2: {'b.py::first': 60.0, 'b.py::new': 2.0, 'b.py::instant': 0.0},
        }, self.committed)
        average = round((15.0 + 1.5 + 1.5 + 0.001) / 4, 3)
        self.assertEqual(merged, {
            'a.py::first': average, 'a.py::slow': 15.0, 'a.py::new': 1.5,
            'b.py::first': average, 'b.py::new': 1.5, 'b.py::instant': 0.001,
        })
        self.assertEqual({number: first for number, (first, _) in creation.items()},
                         {1: 'a.py::first', 2: 'b.py::first'})

    def test_a_new_first_test_is_told_from_a_new_slow_one(self):
        committed = {'a.py::known': 0.1, 'm.py::rebuild': 50.0}
        shard = {'a.py::known': 0.1, 'b.py::new_first': 45.0, 'c.py::new_rebuild': 55.0, 'm.py::rebuild': 52.0}
        # Records average 25 seconds here, so make them ordinary first.
        committed |= {f'z.py::{number}': 0.1 for number in range(1000)}
        self.assertEqual(durations.database_creation(shard, committed), ('b.py::new_first', 45.0))

    def test_anything_but_one_whole_run_is_refused(self):
        whole = {'a.py::first': 30.1}
        for shards, reason in (
            ({}, 'every shard'),
            ({1: whole, 3: {'b.py::first': 30.2}}, 'every shard'),
            ({1: whole, 2: {'b.py::first': 30.2, 'a.py::first': 0.1}}, 'more than one shard'),
            ({1: {'a.py::first': 0.1}}, 'creating the database'),
            ({1: {'a.py::first': 300.0}}, 'creating the database'),
        ):
            with self.subTest(shards=shards), self.assertRaisesRegex(durations.UnusableMeasurements, reason):
                durations.merge(shards, self.committed)
        with self.assertRaisesRegex(durations.UnusableMeasurements, 'every shard must have finished'):
            durations.require_whole_run(whole, self.committed)


if __name__ == '__main__':
    unittest.main()
