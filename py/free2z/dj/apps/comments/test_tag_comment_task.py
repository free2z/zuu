"""``comments.tag_comment``: the Procrastinate home of comment tagging (#1264).

Real Postgres throughout; only the paid provider (``tag_content``) is
stubbed. The claim table, the job table and the comment rows are real, so a
duplicate job, a retry and the legacy listener racing the task all exercise
the same uniqueness constraint they rely on in production.
"""
import json
import threading
import uuid

import pytest
from django.db import OperationalError, close_old_connections, transaction
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob

from dj.apps.comments import tasks as comment_tasks
from dj.apps.comments.management.commands import tag_comments
from dj.apps.comments.models import Comment, CommentConsumerClaim
from dj.apps.jobs.duplicate_run import (
    assert_duplicate_is_harmless,
    run_concurrently,
)
from dj.apps.jobs.priorities import BACKGROUND


class Message:
    def __init__(self, comment_uuid):
        self.data = json.dumps({"uuid": str(comment_uuid)}).encode("utf-8")
        self.acks = 0
        self.nacks = 0

    def ack(self):
        self.acks += 1

    def nack(self):
        self.nacks += 1


def _comment(creator_factory, **fields):
    author = creator_factory(username=f"tagger-{uuid.uuid4()}")
    return Comment.objects.create(
        author=author,
        content="A comment with enough substance to tag.",
        **fields,
    )


def _jobs(comment):
    return ProcrastinateJob.objects.filter(
        task_name=comment_tasks.TAG_COMMENT_TASK_NAME,
        args__comment_uuid=str(comment.uuid),
    )


def _claims(comment):
    return CommentConsumerClaim.objects.filter(
        comment=comment, consumer=comment_tasks.CONSUMER,
    )


@pytest.fixture
def paid(mocker):
    """The billed provider boundary, shared by both transports."""
    calls = []
    lock = threading.Lock()

    def tagger(_content):
        with lock:
            calls.append("tag")
        return ["one", "two"]

    mocker.patch.object(comment_tasks, "tag_content", side_effect=tagger)
    mocker.patch.object(tag_comments, "tag_content", side_effect=tagger)
    return calls


def test_task_is_registered_on_a_served_queue_below_interactive_work():
    task = app.tasks[comment_tasks.TAG_COMMENT_TASK_NAME]
    assert task.queue == "detect"
    assert task.priority == BACKGROUND


def test_only_a_preclaim_database_error_is_retried():
    class Job:
        attempts = 0

    retry = comment_tasks.TAG_COMMENT_RETRY
    assert retry.get_retry_decision(
        exception=OperationalError("db blip"), job=Job()) is not None
    assert retry.get_retry_decision(
        exception=RuntimeError("anything else"), job=Job()) is None
    Job.attempts = retry.max_attempts
    assert retry.get_retry_decision(
        exception=OperationalError("db blip"), job=Job()) is None


@pytest.mark.django_db(transaction=True)
def test_a_duplicate_tag_comment_job_buys_one_completion(creator_factory, paid):
    comment = _comment(creator_factory)

    run = assert_duplicate_is_harmless(
        comment_tasks.tag_comment,
        side_effects=lambda: {
            "paid": len(paid), "claims": _claims(comment).count(),
        },
        expect_first={"paid": 1, "claims": 1},
        comment_uuid=str(comment.uuid),
    )

    assert run.results == (True, False)
    assert set(Comment.objects.get(pk=comment.pk).tags.names()) == {"one", "two"}


@pytest.mark.django_db(transaction=True)
def test_concurrent_tag_comment_jobs_have_one_database_winner(
    creator_factory, paid
):
    comment = _comment(creator_factory)

    run = run_concurrently(
        comment_tasks.tag_comment,
        side_effects=lambda: len(paid),
        comment_uuid=str(comment.uuid),
    )

    assert run.errors == ()
    assert run.total == 1
    assert sorted(run.results) == [False, True]
    assert _claims(comment).count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_task_and_listener_buy_one_completion(creator_factory, paid):
    """The rollout overlap: the legacy listener (still on ``pubsub``) and the
    new task tag the same comment at once. One claim, one paid call."""
    comment = _comment(creator_factory)
    start = threading.Barrier(2)
    message = Message(comment.uuid)
    errors = []

    def run(body):
        close_old_connections()
        try:
            start.wait(timeout=10)
            body()
        except BaseException as exc:  # noqa: BLE001 -- asserted below
            errors.append(exc)
        finally:
            close_old_connections()

    threads = [
        threading.Thread(target=run, args=(
            lambda: comment_tasks.tag_comment(comment_uuid=str(comment.uuid)),)),
        threading.Thread(target=run, args=(lambda: tag_comments.callback(message),)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive(), "deadlock between the two transports"

    assert errors == []
    assert paid == ["tag"]
    assert message.acks == 1
    assert _claims(comment).count() == 1


@pytest.mark.django_db(transaction=True)
def test_preclaim_database_failure_raises_for_retry_without_paying(
    creator_factory, paid, monkeypatch
):
    comment = _comment(creator_factory)

    def fail_claim(*_args, **_kwargs):
        raise OperationalError("database unavailable")

    monkeypatch.setattr(comment_tasks, "claim_comment_consumer", fail_claim)
    with pytest.raises(OperationalError):
        comment_tasks.tag_comment(comment_uuid=str(comment.uuid))
    monkeypatch.undo()

    assert paid == []
    assert not _claims(comment).exists()
    # The retry Procrastinate then runs pays exactly once.
    assert comment_tasks.tag_comment(comment_uuid=str(comment.uuid)) is True
    assert paid == ["tag"]


@pytest.mark.django_db(transaction=True)
def test_ambiguous_provider_failure_keeps_claim_and_is_never_repaid(
    creator_factory, mocker, caplog
):
    comment = _comment(creator_factory)
    tagger = mocker.patch.object(
        comment_tasks, "tag_content",
        side_effect=RuntimeError("provider timed out after accepting request"),
    )

    assert comment_tasks.tag_comment(comment_uuid=str(comment.uuid)) is False
    assert comment_tasks.tag_comment(comment_uuid=str(comment.uuid)) is False

    assert tagger.call_count == 1
    assert _claims(comment).count() == 1
    assert "external effect ambiguous" in caplog.text
    assert str(comment.uuid) in caplog.text


@pytest.mark.django_db(transaction=True)
def test_a_missing_comment_is_a_noop(paid):
    assert comment_tasks.tag_comment(comment_uuid=str(uuid.uuid4())) is False
    assert paid == []


@pytest.mark.django_db(transaction=True)
def test_negative_control_without_the_claim_a_duplicate_pays_twice(
    creator_factory, paid, monkeypatch
):
    comment = _comment(creator_factory)
    monkeypatch.setattr(
        comment_tasks, "claim_comment_consumer", lambda *_a, **_k: True)

    comment_tasks.tag_comment(comment_uuid=str(comment.uuid))
    comment_tasks.tag_comment(comment_uuid=str(comment.uuid))

    assert paid == ["tag", "tag"]


# -- the transport switch ----------------------------------------------------

@pytest.mark.django_db(transaction=True)
def test_default_transport_enqueues_nothing_and_the_listener_still_tags(
    creator_factory, paid, settings
):
    """Register first, produce second: the default changes no behaviour."""
    assert settings.COMMENT_TAGGING_TRANSPORT == "pubsub"
    comment = _comment(creator_factory)
    assert not _jobs(comment).exists()

    message = Message(comment.uuid)
    tag_comments.callback(message)

    assert paid == ["tag"]
    assert message.acks == 1


@pytest.mark.django_db(transaction=True)
def test_task_transport_enqueues_in_the_creating_transaction(
    creator_factory, settings
):
    settings.COMMENT_TAGGING_TRANSPORT = "task"
    author = creator_factory(username=f"tagger-{uuid.uuid4()}")

    with transaction.atomic():
        comment = Comment.objects.create(author=author, content="tag me")
        # The job row is part of the comment's transaction, not on_commit.
        assert _jobs(comment).count() == 1

    job = _jobs(comment).get()
    assert job.queue_name == "detect"
    assert job.queueing_lock == f"tag-comment-{comment.uuid}"

    with pytest.raises(RuntimeError, match="roll back"):
        with transaction.atomic():
            rolled_back = Comment.objects.create(author=author, content="gone")
            raise RuntimeError("roll back")
    assert not _jobs(rolled_back).exists()


@pytest.mark.django_db(transaction=True)
def test_task_transport_disables_listener_tagging_and_forwards_once(
    creator_factory, paid, settings
):
    settings.COMMENT_TAGGING_TRANSPORT = "task"
    comment = _comment(creator_factory)
    assert _jobs(comment).count() == 1

    # A delivery (and a redelivery) of the comment's Pub/Sub event.
    first, replay = Message(comment.uuid), Message(comment.uuid)
    tag_comments.callback(first)
    tag_comments.callback(replay)

    assert paid == [], "the legacy path must not tag under the task transport"
    assert not _claims(comment).exists()
    assert (first.acks, replay.acks) == (1, 1)
    # Coalesced by the queueing lock onto the job the producer already made.
    assert _jobs(comment).count() == 1


@pytest.mark.django_db(transaction=True)
def test_listener_forwards_a_comment_that_has_no_job_yet(
    creator_factory, paid, settings
):
    """A comment created by a web pod still on ``pubsub`` during the switch
    has only its Pub/Sub event; the switched listener hands it to the task."""
    comment = _comment(creator_factory)
    assert not _jobs(comment).exists()

    settings.COMMENT_TAGGING_TRANSPORT = "task"
    message = Message(comment.uuid)
    tag_comments.callback(message)

    assert message.acks == 1
    assert _jobs(comment).count() == 1
    assert paid == []


@pytest.mark.django_db(transaction=True)
def test_listener_nacks_when_forwarding_fails(
    creator_factory, paid, settings, monkeypatch
):
    comment = _comment(creator_factory)
    settings.COMMENT_TAGGING_TRANSPORT = "task"

    def fail_defer(*_args, **_kwargs):
        raise OperationalError("database unavailable")

    monkeypatch.setattr(tag_comments, "defer_tag_comment", fail_defer)
    message = Message(comment.uuid)
    tag_comments.callback(message)

    assert (message.acks, message.nacks) == (0, 1)
    assert paid == []
