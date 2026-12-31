"""What an AI-scored comment pays its author.

A positive score credits 2Z from ``sys:promo``. Three limits apply, all decided
under the author's row lock: the reward is never more than the comment cost,
the rewards of one account never exceed ``COMMENT_REWARD_DAILY_LIMIT_2Z`` in a
rolling 24 hours, and one comment is paid for once. ``Comment.tuzis`` is a
ranking score, not a balance, and still moves by the full AI score.
"""
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import close_old_connections, connection
from django.utils import timezone

from dj.apps.comments.management.commands import aiscore_comments
from dj.apps.comments.models import Comment
from dj.apps.comments.test_aiscore_comments import Message, balance
from dj.apps.events.models import Event
from dj.apps.ledger import api as ledger_api
from dj.apps.ledger.models import Transfer
from dj.apps.tuzis import ledger
from dj.apps.tuzis.models import IdempotencyKey

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def score(monkeypatch):
    """Set what the scoring model answers."""
    def _score(value):
        monkeypatch.setattr(
            aiscore_comments, "score_content", lambda _content: value)
    return _score


def post_comment(author, price):
    return Comment.objects.create(author=author, content="hello", tuzis=price)


def deliver(comment):
    message = Message(comment)
    aiscore_comments.callback(message)
    assert (message.acks, message.nacks) == (1, 0)


def rewards(comment):
    """Every reward transfer the ledger holds for this comment, in 2Z."""
    return [
        ledger_api.from_m2z(amount)
        for amount in Transfer.objects.filter(
            ref_kind="comment_score", ref_id=str(comment.pk), code="grant",
        ).values_list("amount", flat=True)
    ]


def paid_since_yesterday(author):
    return ledger_api.from_m2z(ledger_api.credited_since(
        author.pk, "sys:promo", "comment_score",
        timezone.now() - timedelta(hours=24)))


@pytest.mark.parametrize("price", [1, 2, 3, 5, 40])
@pytest.mark.parametrize("ai_score", [1, 3, 5])
def test_reward_is_the_score_up_to_the_price(
        api_client, creator_factory, score, price, ai_score):
    author = creator_factory(tuzis=Decimal("100"))
    api_client.force_authenticate(user=author)
    response = api_client.post(
        "/api/comments/", {"content": "hello", "tuzis": price},
        format="json", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
    assert response.status_code == 201, response.data
    assert balance(author) == 100 - price
    comment = Comment.objects.get(uuid=response.data["uuid"])
    score(ai_score)

    deliver(comment)

    reward = min(price, ai_score)
    assert balance(author) == 100 - price + reward
    assert balance(author) <= 100
    assert rewards(comment) == [reward]
    comment.refresh_from_db()
    assert comment.tuzis == price + ai_score
    assert Event.objects.get(
        type="AISCORE_COMMENT", object_id=str(comment.uuid)).amount == reward


def test_votes_do_not_change_what_the_comment_cost(creator_factory, score):
    """``Comment.tuzis`` moves with votes; the price paid does not."""
    author = creator_factory(tuzis=Decimal("10"))
    upvoted = post_comment(author, 1)
    downvoted = post_comment(author, 2)
    Comment.objects.filter(pk=upvoted.pk).update(tuzis=500)
    Comment.objects.filter(pk=downvoted.pk).update(tuzis=-7)
    score(5)

    deliver(upvoted)
    deliver(downvoted)

    assert rewards(upvoted) == [1]
    assert rewards(downvoted) == [2]
    assert balance(author) == 13


def test_comment_without_a_recorded_price_is_scored_but_not_paid(
        creator_factory, score):
    author = creator_factory(tuzis=Decimal("10"))
    comment = post_comment(author, 3)
    Event.objects.filter(type="MADE_COMMENT").delete()
    score(5)

    deliver(comment)

    assert balance(author) == 10
    assert rewards(comment) == []
    comment.refresh_from_db()
    assert comment.tuzis == 8
    assert not Event.objects.filter(type="AISCORE_COMMENT").exists()


def test_daily_limit_holds_across_many_comments(
        creator_factory, score, settings):
    settings.COMMENT_REWARD_DAILY_LIMIT_2Z = 10
    author = creator_factory(tuzis=Decimal("0"))
    other = creator_factory(tuzis=Decimal("0"))
    score(4)
    comments = [post_comment(author, 4) for _ in range(5)]

    for comment in comments:
        deliver(comment)

    # 4 + 4 + the remaining 2, then nothing.
    assert [sum(rewards(comment)) for comment in comments] == [4, 4, 2, 0, 0]
    assert balance(author) == 10
    assert paid_since_yesterday(author) == 10
    assert sorted(Event.objects.filter(
        type="AISCORE_COMMENT", receiving_user=author,
    ).values_list("amount", flat=True)) == [2, 4, 4]
    # Scored all the same.
    for comment in comments:
        comment.refresh_from_db()
        assert comment.tuzis == 8

    # The allowance is per account.
    theirs = post_comment(other, 4)
    deliver(theirs)
    assert balance(other) == 4


def test_daily_limit_is_a_rolling_24_hours(creator_factory, score, settings):
    settings.COMMENT_REWARD_DAILY_LIMIT_2Z = 5
    author = creator_factory(tuzis=Decimal("0"))
    score(5)
    first, second, third = (post_comment(author, 5) for _ in range(3))
    deliver(first)
    deliver(second)
    assert balance(author) == 5

    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE ledger_transfer SET created_at = created_at - "
            "interval '24 hours 1 minute' WHERE ref_kind = 'comment_score'")
    deliver(third)

    assert rewards(second) == []
    assert rewards(third) == [5]
    assert balance(author) == 10


def test_zero_limit_turns_rewards_off(creator_factory, score, settings):
    settings.COMMENT_REWARD_DAILY_LIMIT_2Z = 0
    author = creator_factory(tuzis=Decimal("3"))
    comment = post_comment(author, 5)
    score(5)

    deliver(comment)

    assert balance(author) == 3
    comment.refresh_from_db()
    assert comment.tuzis == 10


def test_rewards_paid_by_another_release_count_against_the_limit(
        creator_factory, score, settings):
    """During a rollout two worker versions run side by side."""
    settings.COMMENT_REWARD_DAILY_LIMIT_2Z = 10
    author = creator_factory(tuzis=Decimal("0"))
    earlier = post_comment(author, 1)
    # The credit exactly as the previous release posted it.
    ledger.credit(
        author, 8, source="sys:promo", ref_kind="comment_score",
        ref_id=str(earlier.pk), idem=f"comment_score:{earlier.uuid}")
    comment = post_comment(author, 5)
    score(5)

    deliver(comment)

    assert rewards(comment) == [2]
    assert balance(author) == 10


def test_other_promotional_credits_do_not_use_the_allowance(
        creator_factory, score, settings):
    settings.COMMENT_REWARD_DAILY_LIMIT_2Z = 5
    author = creator_factory(tuzis=Decimal("0"))
    ledger.credit(
        author, 50, source="sys:promo", ref_kind="tuzi_grant", ref_id="1",
        idem="grant:reward-limits")
    comment = post_comment(author, 5)
    score(5)

    deliver(comment)

    assert balance(author) == 55


def test_scoring_a_paid_comment_again_pays_nothing(creator_factory, score):
    """The ledger key outlives the scoring marker."""
    author = creator_factory(tuzis=Decimal("10"))
    comment = post_comment(author, 5)
    score(2)
    deliver(comment)
    assert balance(author) == 12

    IdempotencyKey.objects.filter(scope="aiscore_comment").delete()
    score(5)
    deliver(comment)

    assert balance(author) == 12
    assert rewards(comment) == [2]
    assert Event.objects.filter(
        type="AISCORE_COMMENT", object_id=str(comment.uuid)).count() == 1


def test_daily_limit_holds_under_concurrent_workers(
        creator_factory, monkeypatch, settings):
    """Several workers score different comments by one author at once."""
    settings.COMMENT_REWARD_DAILY_LIMIT_2Z = 7
    author = creator_factory(tuzis=Decimal("0"))
    comments = [post_comment(author, 5) for _ in range(6)]
    all_scored = threading.Barrier(len(comments))

    def score_together(_content):
        # Every worker has left the provider call before any starts settling.
        all_scored.wait(timeout=20)
        return 5

    monkeypatch.setattr(aiscore_comments, "score_content", score_together)
    messages = [Message(comment) for comment in comments]

    def work(message):
        try:
            aiscore_comments.callback(message)
        finally:
            close_old_connections()
            connection.close()

    with ThreadPoolExecutor(max_workers=len(messages)) as executor:
        for future in [executor.submit(work, m) for m in messages]:
            future.result(timeout=60)

    assert [(m.acks, m.nacks) for m in messages] == [(1, 0)] * len(messages)
    assert balance(author) == 7
    assert sorted(sum(rewards(comment)) for comment in comments) == [
        0, 0, 0, 0, 2, 5]


def test_the_allowance_is_read_under_the_author_lock(
        creator_factory, score, monkeypatch):
    """Reading it before the lock would let two workers see the same total."""
    author = creator_factory(tuzis=Decimal("0"))
    comment = post_comment(author, 5)
    score(5)
    order = []
    real_lock, real_read = ledger.lock_in_order, ledger_api.credited_since

    def lock(*creators):
        order.append("lock")
        return real_lock(*creators)

    def read(*args, **kwargs):
        assert connection.in_atomic_block
        order.append("read")
        return real_read(*args, **kwargs)

    monkeypatch.setattr(aiscore_comments.ledger, "lock_in_order", lock)
    monkeypatch.setattr(aiscore_comments.ledger_api, "credited_since", read)

    deliver(comment)

    assert order[:2] == ["lock", "read"]


def test_credited_since_counts_the_part_that_repaid_debt(creator_factory):
    """A credit to an account in debt posts to two accounts; both count."""
    author = creator_factory(tuzis=Decimal("5"))
    ledger.credit(
        author, 5, source="sys:clearing_stripe",
        ref_kind="stripe_transaction", ref_id="pi_reward", idem="stripe:pi_reward")
    ledger.debit(author, 9, action="test")
    ledger_api.refund_purchase(
        author.pk, "stripe_transaction", "pi_reward", ledger_api.to_m2z(5),
        "clawback", "dispute", "refund:pi_reward")
    assert ledger_api.debt_m2z(author.pk) == ledger_api.to_m2z(4)

    ledger.credit(
        author, 5, source="sys:promo", ref_kind="comment_score",
        ref_id="c1", idem="comment_score:c1")

    assert paid_since_yesterday(author) == 5


def test_made_comment_event_records_the_price(creator_factory):
    """``comment_cost`` depends on this row, written with the comment."""
    author = creator_factory(tuzis=Decimal("10"))
    comment = post_comment(author, 4)
    row = Event.objects.get(
        type="MADE_COMMENT", receiving_user=author, object_id=str(comment.pk),
        content_type=ContentType.objects.get_for_model(Comment))
    assert row.amount == 4
    assert aiscore_comments.comment_cost(comment) == 4


def test_the_price_comes_from_the_database(creator_factory, score):
    """The queue message carries a price as well; the stored row decides."""
    author = creator_factory(tuzis=Decimal("10"))
    comment = post_comment(author, 1)
    message = Message(comment)
    payload = json.loads(message.data)
    message.data = json.dumps({**payload, "tuzis": 5}).encode()
    score(5)

    aiscore_comments.callback(message)

    assert balance(author) == 11
