"""The following feed: ``GET /api/zpage/?following=true``.

Published zPages from creators the caller follows (free ``CreatorFollow``) or
holds an active paid membership with (``Subscription.expires`` in the future),
keyset-paginated, with every public visibility rule still applied. Driven
through the real API against PostgreSQL.
"""
import uuid
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from dj.apps.g12f.models import (
    Creator, CreatorBlock, CreatorFollow, Subscription, zPage,
)

pytestmark = pytest.mark.django_db

FEED = "/api/zpage/?following=true"


def client_for(user):
    client = APIClient()
    client.force_authenticate(user=Creator.objects.get(pk=user.pk))
    return client


def page_for(creator, vanity, *, minutes_ago=0, **fields):
    values = {
        "creator": creator,
        "free2zaddr": str(uuid.uuid4()),
        "vanity": vanity,
        "title": f"Title {vanity}",
        "content": f"Body of {vanity}.",
        "is_published": True,
    }
    values.update(fields)
    page = zPage.objects.create(**values)
    when = timezone.now() - timedelta(minutes=minutes_ago)
    zPage.objects.filter(pk=page.pk).update(published_at=when, created_at=when)
    return page


def follow(follower, creator):
    return CreatorFollow.objects.create(follower=follower, creator=creator)


def membership(fan, star, *, expires_in=timedelta(days=30)):
    return Subscription.objects.create(
        fan=fan, star=star, expires=timezone.now() + expires_in,
    )


def vanities(response):
    assert response.status_code == 200, response.content
    return [row["vanity"] for row in response.json()["results"]]


def local(url):
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}"


@pytest.fixture
def cast(creator_factory):
    reader = creator_factory(username="reader_r")
    followed = creator_factory(username="followed_f")
    member_of = creator_factory(username="memberof_m")
    stranger = creator_factory(username="stranger_s")
    follow(reader, followed)
    membership(reader, member_of)
    return reader, followed, member_of, stranger


def test_feed_is_followed_and_member_creators_only_newest_first(cast):
    reader, followed, member_of, stranger = cast
    page_for(followed, "f-old", minutes_ago=30)
    page_for(member_of, "m-mid", minutes_ago=20)
    page_for(followed, "f-new", minutes_ago=10)
    page_for(stranger, "s-unrelated", minutes_ago=5)
    page_for(reader, "r-own", minutes_ago=1)

    response = client_for(reader).get(FEED)

    assert vanities(response) == ["f-new", "m-mid", "f-old"]
    assert response.json()["count"] == 3


def test_a_creator_both_followed_and_paid_for_appears_once(cast):
    reader, followed, _, _ = cast
    membership(reader, followed)
    page_for(followed, "once")

    assert vanities(client_for(reader).get(FEED)) == ["once"]


def test_expired_membership_is_not_a_relationship(cast, creator_factory):
    reader = cast[0]
    lapsed = creator_factory(username="lapsed_l")
    membership(reader, lapsed, expires_in=-timedelta(minutes=1))
    page_for(lapsed, "lapsed-page")

    assert vanities(client_for(reader).get(FEED)) == []


def test_unfollow_removes_creator_from_feed(cast):
    reader, followed, _, _ = cast
    page_for(followed, "gone-after-unfollow")
    assert vanities(client_for(reader).get(FEED)) == ["gone-after-unfollow"]

    CreatorFollow.objects.filter(follower=reader, creator=followed).delete()

    assert vanities(client_for(reader).get(FEED)) == []


def test_public_visibility_rules_still_apply(cast, creator_factory):
    reader, followed, member_of, _ = cast
    page_for(followed, "visible")
    page_for(followed, "draft", is_published=False)
    page_for(
        followed, "scheduled", is_published=False,
        publish_at=timezone.now() + timedelta(days=1),
    )
    banned = creator_factory(username="banned_b")
    follow(reader, banned)
    page_for(banned, "banned-page")
    Creator.objects.filter(pk=banned.pk).update(is_active=False)
    # Deletion grace: a requested deletion deactivates the account at once.
    pending = creator_factory(username="pending_p")
    membership(reader, pending)
    page_for(pending, "pending-delete-page")
    Creator.objects.filter(pk=pending.pk).update(is_active=False)

    assert vanities(client_for(reader).get(FEED)) == ["visible"]


def test_blocked_creator_is_omitted_even_when_followed(cast):
    reader, followed, member_of, _ = cast
    page_for(followed, "from-followed")
    page_for(member_of, "from-member")
    CreatorBlock.objects.create(blocker=reader, blocked=followed)

    assert vanities(client_for(reader).get(FEED)) == ["from-member"]


def test_subscriber_only_pages_show_the_public_teaser(cast):
    reader, followed, member_of, _ = cast
    page_for(
        followed, "paywalled-follow", is_subscriber_only=True,
        content="Secret follower-only body.",
    )
    page_for(
        member_of, "paywalled-member", is_subscriber_only=True,
        content="Secret member body.", minutes_ago=1,
    )

    rows = client_for(reader).get(FEED).json()["results"]

    assert [row["vanity"] for row in rows] == [
        "paywalled-follow", "paywalled-member",
    ]
    for row in rows:
        assert row["is_subscriber_only"] is True
        assert row["content"] == "Subscribe for exclusive content"
        assert "Secret" not in str(row)


def test_anonymous_is_rejected():
    response = APIClient().get(FEED)
    assert response.status_code in (401, 403)


def test_following_cannot_be_combined_with_mine(cast):
    response = client_for(cast[0]).get(FEED + "&mine=true")
    assert response.status_code == 400
    assert "following" in response.json()


def test_page_numbers_are_refused(cast):
    response = client_for(cast[0]).get(FEED + "&page=2")
    assert response.status_code == 400


def test_keyset_pagination_walks_every_row_once(cast):
    reader, followed, member_of, stranger = cast
    expected = []
    for i in range(7):
        author = followed if i % 2 else member_of
        page_for(author, f"p{i}", minutes_ago=100 - i)
        expected.insert(0, f"p{i}")
    # Two rows sharing one publication instant are split by id, not dropped.
    tie = timezone.now() - timedelta(minutes=50)
    a = page_for(followed, "tie-a")
    b = page_for(member_of, "tie-b")
    zPage.objects.filter(pk__in=[a.pk, b.pk]).update(
        published_at=tie, created_at=tie,
    )
    page_for(stranger, "never")

    client = client_for(reader)
    seen = []
    url = FEED + "&page_size=3"
    pages = 0
    while url:
        response = client.get(url)
        body = response.json()
        assert body["count"] == 9
        assert body["previous"] is None
        seen.extend(vanities(response))
        url = local(body["next"]) if body["next"] else None
        if url:
            query = parse_qs(urlsplit(url).query)
            assert "cursor" in query and "page" not in query
        pages += 1
        assert pages < 10

    assert pages == 3
    assert len(seen) == len(set(seen)) == 9
    assert "never" not in seen
    # Newest first: the tie pair (50 minutes ago, higher id first within the
    # shared instant) straddles the first page boundary at size 3, then the
    # seven older spaced pages.
    assert seen == ["tie-b", "tie-a", *expected]


def test_a_page_published_mid_scroll_does_not_shift_later_pages(cast):
    reader, followed, _, _ = cast
    for i in range(4):
        page_for(followed, f"old{i}", minutes_ago=10 + i)
    client = client_for(reader)
    first = client.get(FEED + "&page_size=2").json()
    assert [r["vanity"] for r in first["results"]] == ["old0", "old1"]

    page_for(followed, "brand-new")

    second = client.get(local(first["next"])).json()
    assert [r["vanity"] for r in second["results"]] == ["old2", "old3"]


def test_query_count_does_not_grow_with_rows(cast, creator_factory):
    reader, followed, member_of, _ = cast

    def run():
        with CaptureQueriesContext(connection) as queries:
            response = client_for(reader).get(FEED + "&page_size=20")
        assert response.status_code == 200
        return len(queries), len(response.json()["results"])

    page_for(followed, "q0")
    small, small_rows = run()
    for i in range(1, 8):
        other = creator_factory(username=f"extra_{i}")
        follow(reader, other)
        page_for(other, f"q{i}", minutes_ago=i)
        page_for(member_of, f"qm{i}", minutes_ago=i)
    large, large_rows = run()

    assert (small_rows, large_rows) == (1, 15)
    assert large == small, (small, large)


def test_reader_with_no_relationships_gets_an_empty_feed(creator_factory):
    lonely = creator_factory(username="lonely_l")
    page_for(creator_factory(), "someone-else")

    response = client_for(lonely).get(FEED)

    assert vanities(response) == []
    assert response.json() == {
        "count": 0, "next": None, "previous": None, "results": [],
    }


def test_public_list_is_unchanged_without_the_flag(cast):
    reader, followed, _, stranger = cast
    page_for(followed, "a")
    page_for(stranger, "b", minutes_ago=1)

    assert vanities(client_for(reader).get("/api/zpage/")) == ["a", "b"]
