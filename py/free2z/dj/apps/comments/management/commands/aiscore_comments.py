"""
Subscribes to new comments and scores them
"""
import sys
import json
import os
import traceback
from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.contrib.contenttypes.models import ContentType
from django.conf import settings
from django.utils import timezone

from gcp.pubsub.client import PubSubClient
from f2z.openai.util import score_content

from dj.apps.g12f.models import Creator
from dj.apps.comments.models import Comment
from dj.apps.events.models import Event
from dj.apps.ledger import api as ledger_api
from dj.apps.ledger.models import TransferKey
from dj.apps.tuzis import ledger
from dj.apps.tuzis import models as idempotency

import openai

from django.db import DatabaseError, close_old_connections, transaction
from django.db.models import F


REWARD_SOURCE = "sys:promo"
REWARD_REF_KIND = "comment_score"
REWARD_WINDOW = timedelta(hours=24)


class RetryableScoringFailure(Exception):
    """Database scoring failed without committing its idempotency marker."""


def reward_key(comment):
    return f"comment_score:{comment.uuid}"


def comment_cost(comment):
    """The 2Z the author paid to post this comment.

    ``Comment.tuzis`` starts at the price but moves with every vote and score,
    so it cannot answer this later. The ``MADE_COMMENT`` event is written once,
    in the transaction that debits the author, and is never changed, so it can
    be read before any lock is taken. A comment without one (older than the
    event) has no known price and counts as 0.
    """
    amount = (
        Event.objects.filter(
            type="MADE_COMMENT",
            receiving_user_id=comment.author_id,
            content_type=ContentType.objects.get_for_model(Comment),
            object_id=str(comment.pk),
        )
        .order_by("created_at")
        .values_list("amount", flat=True)
        .first()
    )
    return max(amount or Decimal("0"), Decimal("0"))


def reward_amount(comment, author, score, cost):
    """How much of a positive ``score`` is paid to the author, in 2Z.

    Never more than the comment cost (:func:`comment_cost`), never more than
    what is left of the author's rolling 24-hour allowance, and nothing for a
    comment that has already been paid for.

    The caller holds the author's Creator row lock. Every credit to that
    account takes the same lock first, so two workers scoring two comments by
    one author cannot both spend the same remaining allowance. The allowance is
    read from the ledger, so rewards posted by a worker on another release
    count against it too.
    """
    if TransferKey.objects.filter(idem=reward_key(comment)).exists():
        return Decimal("0")
    paid = ledger_api.from_m2z(ledger_api.credited_since(
        author.pk, REWARD_SOURCE, REWARD_REF_KIND,
        timezone.now() - REWARD_WINDOW,
    ))
    remaining = Decimal(settings.COMMENT_REWARD_DAILY_LIMIT_2Z) - paid
    return max(min(Decimal(score), cost, remaining), Decimal("0"))


def catch_errors(callback):
    def wrapper(message):
        try:
            close_old_connections()
            callback(message)
        except (RetryableScoringFailure, openai.OpenAIError, DatabaseError):
            # Unlike malformed poison messages, provider and database failures
            # are safe and necessary to retry. If nack() itself fails, let that
            # exception escape so Pub/Sub still sees an unacknowledged message.
            traceback.print_exc()
            message.nack()
        except Exception:
            # log the traceback
            traceback.print_exc()
            # acknowledge the message
            message.ack()
    return wrapper


def finish_duplicate_delivery(message, duplicate):
    if duplicate.in_flight:
        # Do not acknowledge work whose original delivery has not committed.
        # Pub/Sub will redeliver it; once the claim is either finished or old
        # enough to take over, that delivery can settle.
        raise RetryableScoringFailure()
    else:
        # The score, money move and moderation effects already committed.
        message.ack()


@catch_errors
def callback(message):
    # print(message)
    sys.stdout.flush()
    # Convert the message data to a dictionary
    data = json.loads(message.data.decode('utf-8'))
    content = data['content']

    # The database relationship is authoritative. Besides avoiding trust in a
    # stale username copied into the Pub/Sub payload, loading the Comment first
    # gives us the stable provider-independent idempotency key.
    comment = Comment.objects.select_related('author').get(uuid=data['uuid'])
    user = comment.author
    print("saving user", user)

    claim_kwargs = {
        'scope': 'aiscore_comment',
        'user': user,
        'key': str(comment.uuid),
    }

    # A completed or actively-running duplicate must never buy another OpenAI
    # call. Do not claim brand-new work yet, though: the provider call is
    # unbounded while claims become eligible for takeover after 15 minutes.
    # Holding a claim across that call could let a slow-but-live scorer overlap
    # its takeover. The authoritative claim after scoring resolves every race.
    existing = idempotency.IdempotencyKey.objects.filter(
        **claim_kwargs).first()
    if existing is not None:
        if existing.response_status is not None:
            message.ack()
            return
        if timezone.now() - existing.created_at <= idempotency.STALE_CLAIM:
            raise RetryableScoringFailure()
        # An unfinished stale claim is eligible for takeover. Score first, then
        # let claim() rotate ownership atomically before any database effect.

    # Concurrent first deliveries may both reach the provider, but only one
    # can win the claim below and apply database effects.
    try:
        score = score_content(content)
    except Exception as exc:
        # The scorer is an external boundary. Besides OpenAI's typed failures,
        # client initialization and response-shape failures may surface as
        # ordinary exceptions; losing the delivery would permanently skip the
        # score. Payload parsing and comment resolution happen above and retain
        # the poison-message ACK behavior.
        raise RetryableScoringFailure() from exc
    print("score", score)

    cost = comment_cost(comment) if score > 0 else None

    try:
        claim = idempotency.claim(**claim_kwargs)
    except idempotency.DuplicateRequest as duplicate:
        finish_duplicate_delivery(message, duplicate)
        return

    try:
        # The idempotency result and every database effect commit together.
        # If this block rolls back, release() below makes a retry eligible to
        # do the work. If it commits but ack() is lost, the finished claim
        # makes the redelivery a no-op.
        with transaction.atomic():
            # ban_and_soft_delete() performs a full Creator.save(). Load a
            # fresh instance after the row lock so it cannot restore a stale
            # balance while applying moderation.
            # Creator is locked before Comment, as in comment voting. The helper's
            # FOR NO KEY UPDATE is intentional: it is the same strength as a
            # balance UPDATE and keeps foreign-key inserts compatible.
            ledger.lock_in_order(user)
            user = Creator.objects.get(pk=user.pk)
            comment = Comment.objects.select_for_update().get(pk=comment.pk)

            # A zero score still finishes the claim. Otherwise an identical
            # redelivery could be scored again and receive a different,
            # money-moving LLM result.
            if score > 0:
                # The reward: `sys:promo -> user`, named after the comment and
                # keyed on the same identity as the idempotency claim above.
                # The comment's score below still moves by the full value;
                # only the 2Z paid to the author is limited.
                moved = reward_amount(comment, user, score, cost)
                ledger.credit(
                    user, moved,
                    source=REWARD_SOURCE,
                    ref_kind=REWARD_REF_KIND,
                    ref_id=str(comment.pk),
                    idem=reward_key(comment),
                )
            elif score < 0:
                # A clamped debit moves less than the score implies; the
                # Event must report what actually moved or the audit trail
                # stops reconciling with balances. (codex review.)
                moved = -ledger.debit_up_to(user, -score, action="comment_score")
            if score < 0:
                now = timezone.now()
                Creator.objects.filter(pk=user.pk).update(
                    strikes=F('strikes') + 1,
                    updated_at=now,
                )
                user.refresh_from_db(fields=['strikes'])
            if score != 0:
                # Comment.tuzis is the comment's SCORE, not a balance; the
                # author's 2Z moved through the ledger above. Allowlisted in
                # tuzis/test_ledger_only_balance_writers.py.
                Comment.objects.filter(pk=comment.pk).update(
                    tuzis=F('tuzis') + score)
                comment.refresh_from_db(fields=['tuzis'])
                print("saving comment", comment)

                # A positive score that paid nothing has nothing to report: the
                # event reads "You received N tuzi from the AI".
                if score < 0 or moved > 0:
                    Event.objects.create(
                        receiving_user=user,
                        amount=moved,
                        type="AISCORE_COMMENT",
                        content_object=comment,
                    )

            if user.strikes >= 3 and user.tuzis < 33:
                print("banning user", user)
                user.ban_and_soft_delete()

            claim.finish(status=200)
    except Exception as exc:
        # No database effect committed. Release if possible, then classify the
        # delivery as retryable even if that cleanup itself fails. A surviving
        # claim makes redeliveries wait until the safe stale takeover window;
        # it must never make the outer poison-message handler ACK this away.
        try:
            idempotency.release(claim)
        except Exception:
            traceback.print_exc()
        raise RetryableScoringFailure() from exc

    print("acknowledging message")
    sys.stdout.flush()
    message.ack()


class Command(BaseCommand):
    def handle(self, *args, **options):
        print("aiscore_comments Listening for new comments...")
        sys.stdout.flush()
        ps = PubSubClient()

        ps.subscribe(
            settings.PUBSUB["NEW_COMMENT"]["topic"],
            settings.PUBSUB["NEW_COMMENT"]["AISCORE"],
            callback,
        )


print("aiscore_comments loaded")
