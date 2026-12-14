"""
Test support: run a registered task's body twice, or concurrently, and count
what it did each time (#1278).

A task's effect contract (``reclaim_policy.TaskPolicy.effect`` /
``evidence`` / ``contract_test``) claims that a duplicate run is safe. The
reclaimer, procrastinate retries and every "at least once" queue depend on
that claim, so a contract test should show it rather than restate it: run
the same job twice with the same arguments and count the side effects
around each run. The first run does the work; the second must add nothing.

``side_effects`` is a zero-argument callable returning a number or a
``dict`` of numbers -- rows written, provider calls made, messages sent.
Deltas are taken per key, so one call can watch several effects at once.

``run_concurrently`` starts the copies together on separate threads, and
therefore on separate database connections. Under pytest-django that needs
``@pytest.mark.django_db(transaction=True)``: in the default
transaction-wrapped test the other threads cannot see uncommitted rows.

Nothing here is imported by production code; like ``worker_harness`` it
lives under ``dj/`` so every app's tests share one implementation.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

Count = int | Mapping[str, int]


def _delta(before: Count, after: Count) -> Count:
    if isinstance(before, Mapping):
        return {key: after[key] - before[key] for key in before}
    return after - before


def _zero(count: Count) -> Count:
    if isinstance(count, Mapping):
        return {key: 0 for key in count}
    return 0


def _body(task) -> tuple[Callable[..., Any], bool]:
    """The callable behind a procrastinate task (or a plain function)."""
    return getattr(task, 'func', task), bool(getattr(task, 'pass_context', False))


def _call(task, context, kwargs):
    func, pass_context = _body(task)
    if pass_context:
        if context is None:
            raise TypeError(
                f'{func.__name__} is pass_context=True: give the harness a '
                'context (one stand-in shared by both runs, as a retry or a '
                'reclaim of the same job row would see)')
        return func(context, **kwargs)
    return func(**kwargs)


@dataclass(frozen=True)
class DuplicateRun:
    #Side effects of the first run, then of the second.
    first: Count
    second: Count
    results: tuple

    def assert_second_run_adds_nothing(self) -> DuplicateRun:
        assert self.second == _zero(self.second), (
            f'the duplicate run repeated side effects: first={self.first} '
            f'second={self.second}')
        return self


def run_twice(task, /, *, side_effects: Callable[[], Count], context=None,
              **kwargs) -> DuplicateRun:
    """Run ``task``'s body twice, in sequence, with the same arguments."""
    before = side_effects()
    first = _call(task, context, kwargs)
    middle = side_effects()
    second = _call(task, context, kwargs)
    after = side_effects()
    return DuplicateRun(_delta(before, middle), _delta(middle, after),
                        (first, second))


def assert_duplicate_is_harmless(task, /, *, side_effects: Callable[[], Count],
                                 expect_first: Count, context=None,
                                 **kwargs) -> DuplicateRun:
    """The contract for a guarded task: the first run does ``expect_first``
    (proving the test exercised the real work, not a no-op), the second run
    does nothing."""
    run = run_twice(task, side_effects=side_effects, context=context, **kwargs)
    assert run.first == expect_first, (
        f'the first run did {run.first}, expected {expect_first}: the '
        'contract test is not exercising the work it claims to guard')
    return run.assert_second_run_adds_nothing()


@dataclass(frozen=True)
class ConcurrentRun:
    #Side effects of all copies together.
    total: Count
    results: tuple
    errors: tuple


def run_concurrently(task, /, *, side_effects: Callable[[], Count],
                     copies: int = 2, context=None, timeout: float = 30.0,
                     **kwargs) -> ConcurrentRun:
    """Start ``copies`` runs of ``task``'s body at once, each on its own
    thread and database connection, and count their combined effects.

    A copy that raises is reported in ``errors`` rather than re-raised, so
    a test can assert that the loser backed off cleanly (or failed the way
    it should). A copy still running after ``timeout`` seconds -- a deadlock
    -- fails the harness."""
    from django.db import connection

    barrier = threading.Barrier(copies)
    results: list = [None] * copies
    errors: list = [None] * copies

    def worker(index: int) -> None:
        try:
            barrier.wait(timeout)
            results[index] = _call(task, context, kwargs)
        except BaseException as exc:  # noqa: BLE001 -- reported, not lost
            errors[index] = exc
        finally:
            connection.close()

    before = side_effects()
    threads = [threading.Thread(target=worker, args=(i,), daemon=True)
               for i in range(copies)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout)
    stuck = [i for i, thread in enumerate(threads) if thread.is_alive()]
    assert not stuck, f'copies {stuck} did not finish in {timeout}s (deadlock?)'
    return ConcurrentRun(_delta(before, side_effects()), tuple(results),
                         tuple(e for e in errors if e is not None))
