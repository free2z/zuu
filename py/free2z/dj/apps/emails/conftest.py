"""Delivery helpers for endpoint tests using their transaction's queued jobs."""

import pytest
from django.db import connection
from procrastinate.contrib.django.models import ProcrastinateJob


@pytest.fixture
def deliver_queued_resets():
    # Django's outer test transaction is invisible to a separate worker
    # connection. Execute the persisted arguments here; worker dispatch and
    # terminal/no-retry semantics have a separate real-worker test.
    def deliver(*, raise_errors=False):
        from .tasks import RESET_TASK_NAME, send_password_reset

        rows = list(
            ProcrastinateJob.objects.filter(
                task_name=RESET_TASK_NAME, status="todo"
            ).order_by("id")
        )
        for row in rows:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE procrastinate_jobs SET status='doing' WHERE id=%s", [row.pk]
                )
            status = "failed"
            try:
                send_password_reset(**row.args)
                status = "succeeded"
            except Exception:
                if raise_errors:
                    raise
            finally:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE procrastinate_jobs SET status=%s WHERE id=%s",
                        [status, row.pk],
                    )

    return deliver


@pytest.fixture(autouse=True)
def _reset_job_isolation(request):
    if request.node.get_closest_marker("django_db") is None:
        yield
        return
    request.getfixturevalue("db")

    # Procrastinate tables are unmanaged, so Django's transaction-test flush
    # does not empty them. Scope cleanup to the tasks this module owns.
    def clear():
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM procrastinate_jobs WHERE task_name IN (%s, %s)",
                ["emails.send_password_reset", "test.reset.rollback_probe"],
            )

    clear()
    yield
    clear()
