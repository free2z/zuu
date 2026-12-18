"""Comment background tasks (#1264).

``comments.tag_comment`` is the Procrastinate home of the work the resident
``tag_comments`` Pub/Sub listener does: one paid tagging completion per new
comment, then ``comment.tags.add``. It is selected by
``settings.COMMENT_TAGGING_TRANSPORT``; under the default (``pubsub``) nothing
enqueues it, so this release only REGISTERS the task (register first, produce
second).

DUPLICATE SAFETY is the listener's, unchanged: the task takes the same durable
``CommentConsumerClaim(consumer="tag_comments")`` before the provider call, in
its own committed transaction. A retry, a duplicate enqueue, a reclaim, or the
legacy listener racing it during a rollout all find the claim and return
without paying. Once claimed, a provider or tag-write failure is logged as
ambiguous and NOT retried, because the provider may already have billed.
"""
from __future__ import annotations

import logging

from django.db import DatabaseError
from procrastinate import RetryStrategy
from procrastinate.contrib.django import app

from f2z.openai.util import tag_content

from dj.apps.comments.models import Comment, claim_comment_consumer
from dj.apps.jobs.priorities import BACKGROUND
from dj.apps.jobs.transactional import defer_in_transaction

logger = logging.getLogger(__name__)

TAG_COMMENT_TASK_NAME = "comments.tag_comment"
#AI enrichment shares the latency-tolerant provider lane with language
#detection. It is already served by the catch-all worker, so no manifest
#change is needed (a task on a queue nobody consumes never runs).
TAG_COMMENT_QUEUE = "detect"
#The claim key the legacy listener has always used. Sharing it is what makes
#the two paths mutually exclusive per comment; do not rename it.
CONSUMER = "tag_comments"
#Only a database failure BEFORE the claim commits escapes the task body, and
#at that point no provider call has begun, so retrying is safe. Bounded so a
#persistent fault reaches ``failed`` and the job-health sweep sees it.
TAG_COMMENT_RETRY = RetryStrategy(
    max_attempts=3, linear_wait=30, retry_exceptions={DatabaseError},
)


def tag_comment_queueing_lock(comment_uuid) -> str:
    return f"tag-comment-{comment_uuid}"


def defer_tag_comment(comment_uuid, *, using: str = "default"):
    """Enqueue tagging for one comment on the caller's transaction.

    ``AlreadyEnqueued`` (a pending job for the same comment) is swallowed by
    ``defer_in_transaction``; any other failure propagates.
    """
    return defer_in_transaction(
        tag_comment.configure(
            queueing_lock=tag_comment_queueing_lock(comment_uuid),
        ),
        using=using,
        comment_uuid=str(comment_uuid),
    )


@app.task(
    name=TAG_COMMENT_TASK_NAME,
    queue=TAG_COMMENT_QUEUE,
    retry=TAG_COMMENT_RETRY,
    priority=BACKGROUND,
)
def tag_comment(comment_uuid: str) -> bool:
    """AI-tag one comment at most once. Returns True only if this run tagged.

    The claim commits before the provider call (``claim_comment_consumer``
    refuses to run inside an outer transaction), so a crash after it leaves a
    claimed, untagged comment rather than a second paid completion.
    """
    comment = Comment.objects.filter(uuid=comment_uuid).first()
    if comment is None:
        logger.info("tag_comment: comment %s gone; nothing to tag", comment_uuid)
        return False

    if not claim_comment_consumer(comment, CONSUMER):
        # A duplicate job, a retry after the claim, or the legacy listener
        # got here first.
        return False

    try:
        tags = tag_content(comment.get_content_for_ai_tagging())
        comment.tags.add(*tags)
    except Exception:
        # The provider call and the tag write are both outside the claim
        # transaction. Keep the permanent claim because either may have
        # succeeded, and make the ambiguous outcome searchable for repair.
        logger.exception(
            "comment consumer external effect ambiguous comment_uuid=%s "
            "consumer=%s",
            comment.uuid,
            CONSUMER,
            extra={"comment_uuid": str(comment.uuid), "consumer": CONSUMER},
        )
        return False
    return True
