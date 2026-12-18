"""Every background task declares and tests its effect class (#1278).

``reclaim_policy.TaskPolicy.reason`` says in prose why a duplicate run is
safe. These tests make that claim machine-checked:

* every registered task declares ``effect``, ``evidence`` and
  ``contract_test`` (``test_every_registered_task_declares_an_effect_contract``);
* every ``evidence`` anchor is still in its file, so a refactor that removes
  or rewrites the guard fails here until someone re-audits the entry;
* every ``contract_test`` resolves to a real test function;
* the negative controls below show each check turning red on exactly the
  breakage it exists for, and the duplicate-run harness failing on a task
  whose guard is gone.

The rest of the file holds contract tests for tasks with no better home,
written with ``dj.apps.jobs.duplicate_run``.
"""
from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone
from procrastinate.contrib.django import app

from dj.apps.jobs import reclaim_policy
from dj.apps.jobs.duplicate_run import (
    assert_duplicate_is_harmless, run_concurrently, run_twice,
)
from dj.apps.jobs.reclaim_policy import Evidence, TaskEffect, TaskPolicy

#``py/free2z``: every ``evidence.path`` and ``contract_test`` is relative to it.
ROOT = Path(reclaim_policy.__file__).resolve().parents[3]


def evidence_problem(evidence: Evidence | None) -> str | None:
    """``None`` when the anchor is on a line of its file, else why not."""
    if evidence is None:
        return 'no evidence declared'
    if not evidence.anchor.strip():
        return 'blank evidence anchor'
    if '\n' in evidence.anchor:
        return 'evidence anchor spans lines; it must match one line'
    path = (ROOT / evidence.path).resolve()
    if ROOT not in path.parents or not path.is_file():
        return f'evidence file {evidence.path} does not exist'
    if not any(evidence.anchor in line
               for line in path.read_text(encoding='utf-8').splitlines()):
        return (f'evidence anchor {evidence.anchor!r} is no longer in '
                f'{evidence.path}: the guard moved or was removed -- re-audit '
                'the task and update its TaskPolicy')
    return None


def contract_test_problem(node_id: str | None) -> str | None:
    """``None`` when ``path::test`` (or ``path::Class::test``) names a test
    function that exists. Resolved from the AST, so it is exactly what
    ``pytest --collect-only <node_id>`` would find for a plain function,
    without importing every module."""
    if not node_id:
        return 'no contract_test declared'
    file_part, _, rest = node_id.partition('::')
    names = rest.split('::') if rest else []
    if not names or '[' in node_id:
        return f'contract_test {node_id!r} is not a path::function node id'
    path = (ROOT / file_part).resolve()
    if ROOT not in path.parents or not path.is_file() or not path.name.startswith('test_'):
        return f'contract_test file {file_part} does not exist'
    scope = ast.parse(path.read_text(encoding='utf-8')).body
    for depth, name in enumerate(names):
        last = depth == len(names) - 1
        kinds = (ast.FunctionDef, ast.AsyncFunctionDef) if last else (ast.ClassDef,)
        found = next((node for node in scope
                      if isinstance(node, kinds) and node.name == name), None)
        if found is None:
            return f'contract_test {node_id!r} does not exist'
        scope = getattr(found, 'body', [])
    if not names[-1].startswith('test'):
        return f'contract_test {node_id!r} is not a test function'
    return None


def contract_problems(policy: TaskPolicy) -> list[str]:
    problems = []
    if not isinstance(policy.effect, TaskEffect):
        problems.append('no effect declared')
    for problem in (evidence_problem(policy.evidence),
                    contract_test_problem(policy.contract_test)):
        if problem:
            problems.append(problem)
    return problems


# -- the registry --------------------------------------------------------------

def test_every_registered_task_declares_an_effect_contract():
    registered = set(app.tasks)
    assert registered <= set(reclaim_policy.TASK_POLICIES)   # see test_reclaim_stalled
    found = {
        name: problems
        for name in sorted(registered)
        if (problems := contract_problems(reclaim_policy.TASK_POLICIES[name]))
    }
    assert not found, (
        'these tasks have an incomplete effect contract in '
        'dj/apps/jobs/reclaim_policy.TASK_POLICIES (effect, evidence, '
        f'contract_test -- see "EFFECT CONTRACTS" there): {found}')


def test_every_registered_task_declares_its_effect_with_the_enum():
    for name in app.tasks:
        assert type(reclaim_policy.TASK_POLICIES[name].effect) is TaskEffect, name


def test_every_contract_test_collects_under_pytest():
    """The AST check above, confirmed by pytest itself: ``--collect-only``
    exits non-zero ("ERROR: not found") for any node id that does not
    resolve, including one an import error would hide."""
    import subprocess
    import sys

    node_ids = sorted({policy.contract_test
                       for policy in reclaim_policy.TASK_POLICIES.values()})
    done = subprocess.run(
        [sys.executable, '-m', 'pytest', '--collect-only', '-q',
         '-p', 'no:cacheprovider', *node_ids],
        cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stdout[-4000:] + done.stderr[-4000:]


def test_no_evidence_points_at_the_registry_itself():
    """The evidence for a dangerous effect is the guard in the task's own
    code, never the registry describing it."""
    for name, policy in reclaim_policy.TASK_POLICIES.items():
        assert policy.evidence.path != 'dj/apps/jobs/reclaim_policy.py', name


# -- negative controls: each check fails on the breakage it exists for --------

GOOD = reclaim_policy.TASK_POLICIES['g12f.renew_subscription']


@pytest.mark.parametrize('broken, expected', [
    (TaskPolicy(120, 'x' * 50), 'no effect declared'),
    (TaskPolicy(120, 'x' * 50, effect=GOOD.effect,
                contract_test=GOOD.contract_test), 'no evidence declared'),
    (TaskPolicy(120, 'x' * 50, effect=GOOD.effect, evidence=GOOD.evidence),
     'no contract_test declared'),
])
def test_a_missing_declaration_is_reported(broken, expected):
    assert expected in contract_problems(broken)
    assert contract_problems(GOOD) == []


def test_an_evidence_anchor_that_left_its_file_is_reported():
    """Removing (or rewording) the guard is exactly this case: the anchor's
    text is no longer anywhere in the file."""
    moved = Evidence(GOOD.evidence.path, GOOD.evidence.anchor + '  # gone')
    assert 'is no longer in' in evidence_problem(moved)
    assert 'does not exist' in evidence_problem(Evidence('dj/apps/nope.py', 'x'))
    assert 'blank' in evidence_problem(Evidence(GOOD.evidence.path, '   '))
    assert 'does not exist' in evidence_problem(Evidence('../../etc/passwd', 'root'))


def test_an_unresolvable_contract_test_is_reported():
    path = GOOD.contract_test.split('::')[0]
    assert 'does not exist' in contract_test_problem(f'{path}::test_no_such_thing')
    assert 'does not exist' in contract_test_problem('dj/apps/nope/test_x.py::test_y')
    assert 'not a path::function' in contract_test_problem(path)
    assert contract_test_problem(
        'dj/apps/jobs/test_task_effect_contracts.py::'
        'test_an_unresolvable_contract_test_is_reported') is None


def _unguarded_counter():
    calls = []

    def unguarded_task(*, key):
        calls.append(key)            # no claim, no compare-and-set
    return unguarded_task, calls


def test_the_harness_fails_a_task_whose_guard_is_gone():
    """A task with its claim removed repeats its effect on the second run,
    and the harness says so."""
    task, calls = _unguarded_counter()
    with pytest.raises(AssertionError, match='repeated side effects'):
        assert_duplicate_is_harmless(task, side_effects=lambda: len(calls),
                                     expect_first=1, key='k')


def test_the_harness_refuses_a_first_run_that_did_nothing():
    """A contract test that never exercised the work proves nothing."""
    with pytest.raises(AssertionError, match='not exercising'):
        assert_duplicate_is_harmless(lambda: None, side_effects=lambda: 0,
                                     expect_first=1)


def test_the_harness_counts_several_effects_per_key():
    task, calls = _unguarded_counter()
    run = run_twice(task, side_effects=lambda: {'calls': len(calls), 'fixed': 7},
                    key='k')
    assert run.first == {'calls': 1, 'fixed': 0}
    assert run.second == {'calls': 1, 'fixed': 0}


def test_a_pass_context_task_needs_its_shared_context():
    task = app.tasks['g12f.notify_published_zpage']
    with pytest.raises(TypeError, match='pass_context'):
        run_twice(task, side_effects=lambda: 0, zpage_id=1)


# -- contract tests for tasks with no better home -------------------------------

def test_the_create_reconciler_placeholder_is_a_no_op_twice():
    """``dyte.reconcile_create_unknowns`` is registered ahead of its
    lifecycle; until then every run, duplicate or not, does nothing."""
    run = run_twice(app.tasks['dyte.reconcile_create_unknowns'],
                    side_effects=lambda: 0, timestamp=0)
    assert run.results == (None, None)


def test_nothing_schedules_procrastinates_remove_old_jobs():
    """``procrastinate.builtin_tasks.remove_old_jobs`` is an unbounded
    DELETE whose re-run converges (old rows stay deleted). It is safe to
    leave NEVER-reclaimed only while nothing in this repo schedules it --
    which ``sweep_video_posters`` also relies on (finished jobs are its
    "already attempted" marker)."""
    scheduled = {periodic.task.name
                 for periodic in app.periodic_registry.periodic_tasks.values()}
    assert not {name for name in scheduled if name.endswith('remove_old_jobs')}


@pytest.mark.django_db
def test_a_duplicate_username_release_releases_nothing_more(creator_factory):
    from dj.apps.g12f.account_deletion import USERNAME_RESERVATION
    from dj.apps.g12f.models import Creator

    gone = creator_factory(username='released_twice')
    Creator.objects.filter(pk=gone.pk).update(
        is_active=False,
        deleted_at=timezone.now() - USERNAME_RESERVATION - timedelta(days=1))
    run = assert_duplicate_is_harmless(
        app.tasks['g12f.release_deleted_usernames'],
        side_effects=lambda: Creator.objects.filter(
            username_released_at__isnull=False).count(),
        expect_first=1, timestamp=0)
    assert run.results == (1, 0)


def _due_page(creator_factory):
    import uuid

    from dj.apps.g12f.models import zPage

    return zPage.objects.create(
        creator=creator_factory(), free2zaddr=str(uuid.uuid4()),
        title='Scheduled page', content='Content about a topic.',
        is_published=False, publish_at=timezone.now() - timedelta(minutes=1))


def _publication_effects(page):
    from procrastinate.contrib.django.models import ProcrastinateJob

    from dj.apps.g12f.models import zPage

    return lambda: {
        'published': zPage.objects.filter(pk=page.pk, is_published=True).count(),
        'notify_jobs': ProcrastinateJob.objects.filter(
            task_name='g12f.notify_published_zpage',
            args={'zpage_id': page.pk}).count(),
    }


@pytest.mark.django_db
def test_a_duplicate_publish_job_publishes_once(creator_factory):
    page = _due_page(creator_factory)
    assert_duplicate_is_harmless(
        app.tasks['g12f.publish_zpage'], side_effects=_publication_effects(page),
        expect_first={'published': 1, 'notify_jobs': 1}, zpage_id=page.pk)


@pytest.mark.django_db(transaction=True)
def test_concurrent_publish_jobs_publish_once_on_real_postgres(creator_factory):
    """Two copies on two connections: the filtered UPDATE's row lock makes
    the loser re-evaluate after the winner commits and match nothing."""
    page = _due_page(creator_factory)
    run = run_concurrently(
        app.tasks['g12f.publish_zpage'], side_effects=_publication_effects(page),
        zpage_id=page.pk)
    assert run.errors == ()
    assert run.total == {'published': 1, 'notify_jobs': 1}


def test_a_duplicate_smoke_probe_reports_the_same_thing_twice(monkeypatch):
    monkeypatch.setenv('BUILD_SHA', 'a' * 40)
    run = run_twice(app.tasks['jobs.smoke_probe'], side_effects=lambda: 0,
                    commit='a' * 40, queue='default')
    assert run.results[0] == run.results[1]
