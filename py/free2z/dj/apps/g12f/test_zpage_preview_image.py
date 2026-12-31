"""
`preview_image`: a page with no featured image previews its own body (#51).

Before this, a zPage with no featured image showed the default logo in every
listing and social card even when its body opened with a photo, and the list
payload carries no body, so no client could fix it. The tests are grouped by
the mistake each one prevents:

  * a body image never reaching the listing at all (the original bug),
  * the featured image losing precedence,
  * a third-party URL, someone else's upload, or a gated upload being
    promoted to a public card (privacy / beacon / metadata leak),
  * a subscriber-only page previewing its paid body in a public listing,
  * a stale choice outliving the body or the upload's access,
  * an N+1 on the homepage feed.
"""
import time
import uuid

import pytest

from django.core.files.base import ContentFile
from django.db import connection
from django.test.utils import CaptureQueriesContext

from dj.apps.g12f.models import zPage, ZPageTranslation
from dj.apps.g12f.preview_image import (
    MAX_BODY_IMAGE_CANDIDATES,
    backfill_body_images,
    body_image_upload_names,
    derive_body_image_id,
)
from dj.apps.uploads.models import GenericFile


@pytest.fixture(autouse=True)
def _local_media(settings, tmp_path):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        },
    }
    settings.MEDIA_ROOT = str(tmp_path)


def _image(owner, access="public", stem="photo", ext="png", mime="image/png"):
    return GenericFile.objects.create(
        owner=owner,
        file=ContentFile(b"not-really-an-image", name=f"{stem}.{ext}"),
        mime_type=mime,
        access=access,
    )


def _page(creator, content, **kwargs):
    kwargs.setdefault("is_published", True)
    # Public listings exclude pages without a vanity.
    kwargs.setdefault("vanity", f"p-{uuid.uuid4().hex[:12]}")
    return zPage.objects.create(
        creator=creator,
        free2zaddr=str(uuid.uuid4()),
        title=kwargs.pop("title", "A page"),
        content=content,
        **kwargs,
    )


def _public_path(gfile):
    return f"/uploadz/public/{gfile.file.name}"


def _listed(api_client, creator):
    response = api_client.get(
        f"/api/zpage/?username={creator.username}&page_size=20"
    )
    assert response.status_code == 200
    return {row["free2zaddr"]: row for row in response.json()["results"]}


# ---------------------------------------------------------------------------
# parsing: what counts as an image the reader sees
# ---------------------------------------------------------------------------

def test_candidates_are_first_party_images_in_document_order():
    content = "\n".join([
        "Intro text.",
        "::embed[/uploadz/public/u/second.webp]",
        "![one](/uploadz/public/u/first.png) inline",  # later in the doc...
        "![abs](https://free2z.cash/uploadz/public/u/third.jpg \"t\")",
        "![dup](/uploadz/public/u/first.png)",
        "![angle](</uploadz/public/u/fourth.gif>)",
    ])
    assert body_image_upload_names(content) == [
        "u/second.webp", "u/first.png", "u/third.jpg", "u/fourth.gif",
    ]


@pytest.mark.parametrize("url", [
    "https://evil.example/beacon.png",
    "//evil.example/uploadz/public/u/x.png",
    "http://127.0.0.1/uploadz/public/u/x.png",
    "http://169.254.169.254/uploadz/public/u/x.png",
    "https://free2z.cash.evil.example/uploadz/public/u/x.png",
    "https://user:pw@evil.example/uploadz/public/u/x.png",
    "data:image/png;base64,AAAA",
    "/uploadz/public/u/../../etc/passwd.png",
    "/uploadz/public/u/cut%00short.png",
    "https://free2z.cash/uploadz/public/u/%00",
    "/uploadz/public/",
    "https://[free2z.cash/uploadz/public/u/x.png",
    "/not-uploads/u/x.png",
])
def test_off_site_and_malformed_urls_are_never_candidates(url):
    assert body_image_upload_names(f"![x]({url})") == []


def test_code_frontmatter_and_videos_are_not_candidates():
    content = "\n".join([
        "---",
        "cover: ![x](/uploadz/public/u/frontmatter.png)",
        "---",
        "```md",
        "![x](/uploadz/public/u/fenced.png)",
        "```",
        "Use `![x](/uploadz/public/u/inline-code.png)` to embed.",
        "::embed[/uploadz/public/u/clip.mp4]",
        "![real](/uploadz/public/u/real.png)",
    ])
    assert body_image_upload_names(content) == ["u/real.png"]


def test_escaped_and_nested_image_syntax_follows_the_renderer():
    content = "\n".join([
        r"\![a link](/uploadz/public/u/link.png)",
        r"\\![after an escaped backslash](/uploadz/public/u/first.png)",
        "![outer ![inner](/uploadz/public/u/inner.png)",
        "![x](/uploadz/public/u/titled.png (a title))",
    ])
    assert body_image_upload_names(content) == [
        "u/first.png", "u/inner.png", "u/titled.png",
    ]


def test_code_spans_close_on_a_run_of_the_same_length():
    content = "\n".join([
        "`` a ` ![x](/uploadz/public/u/in-code.png) `` after",
        "`one` ![x](/uploadz/public/u/between.png) `two`",
        "``unclosed ![x](/uploadz/public/u/after-unclosed.png)",
        "` ![x](/uploadz/public/u/not-code.png) ``",
    ])
    assert body_image_upload_names(content) == [
        "u/between.png", "u/after-unclosed.png", "u/not-code.png",
    ]


@pytest.mark.parametrize("line", [
    *(fragment * (100_000 // len(fragment)) for fragment in (
        "![", "![\\", "![a](<", "![a](x (", "![a](", "![a](/uploadz/u/",
    )),
    "a " + "`" * 2_000 + "a" * 97_000,
    " a".join("`" * length for length in range(1, 440)),
], ids=lambda line: line[:16])
def test_unterminated_syntax_is_skipped_in_linear_time(line):
    content = line + "\n\n![real](/uploadz/public/u/real.png)"
    started = time.monotonic()
    assert body_image_upload_names(content) == ["u/real.png"]
    # Tens of milliseconds; rescanning per opener takes half a minute or more.
    assert time.monotonic() - started < 5


def test_candidate_list_is_capped():
    content = "\n".join(
        f"![x](/uploadz/public/u/{i}.png)" for i in range(100)
    )
    assert len(body_image_upload_names(content)) == MAX_BODY_IMAGE_CANDIDATES


# ---------------------------------------------------------------------------
# resolution: only the creator's own public image uploads
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_first_eligible_image_is_derived_on_save(creator_factory):
    creator = creator_factory()
    other = creator_factory()
    theirs = _image(other, stem="theirs")
    gated = _image(creator, access="members", stem="gated")
    document = _image(creator, stem="doc", ext="pdf", mime="application/pdf")
    mine = _image(creator, stem="mine")
    content = "\n".join([
        f"![a]({_public_path(theirs)})",
        f"![b](/uploadz/{gated.file.name})",
        f"![c]({_public_path(document)})",
        f"![d]({_public_path(mine)})",
    ])

    page = _page(creator, content)

    assert page.body_image_id == mine.pk
    assert derive_body_image_id(content, creator.pk) == mine.pk


@pytest.mark.django_db
def test_no_eligible_image_leaves_body_image_empty(creator_factory):
    creator = creator_factory()
    other = creator_factory()
    theirs = _image(other, stem="theirs")
    page = _page(creator, f"![a]({_public_path(theirs)}) and text")
    assert page.body_image_id is None
    assert page.get_preview_image() is None


@pytest.mark.django_db
def test_editing_the_body_recomputes_and_clears_the_choice(
    api_client, creator_factory,
):
    creator = creator_factory()
    first = _image(creator, stem="first")
    second = _image(creator, stem="second")
    page = _page(creator, f"![a]({_public_path(first)})")
    assert page.body_image_id == first.pk

    page.content = f"![b]({_public_path(second)})"
    page.save(update_fields=["content"])
    page.refresh_from_db()
    assert page.body_image_id == second.pk

    api_client.force_authenticate(user=creator)
    response = api_client.patch(
        f"/api/zpage/{page.free2zaddr}/",
        {"content": "No pictures any more."},
        format="json",
    )
    assert response.status_code == 200, response.content
    page.refresh_from_db()
    assert page.body_image_id is None
    assert response.json()["preview_image"] is None


# ---------------------------------------------------------------------------
# the API contract: list and detail agree
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_listing_previews_the_body_image_when_no_featured_image(
    api_client, creator_factory,
):
    creator = creator_factory()
    body = _image(creator, stem="body")
    cover = _image(creator, stem="cover")
    with_body = _page(
        creator, f"Words first.\n\n![a]({_public_path(body)})",
        description="A description, so the list excerpt has no image syntax",
    )
    with_cover = _page(
        creator, f"![a]({_public_path(body)})", featured_image=cover,
    )
    bare = _page(creator, "Just words.")

    rows = _listed(api_client, creator)

    row = rows[with_body.free2zaddr]
    assert row["featured_image"] is None
    assert row["preview_image"]["id"] == body.pk
    assert row["preview_image"]["url"] == body.get_url()
    assert "![" not in row["content"]

    assert rows[with_cover.free2zaddr]["preview_image"]["id"] == cover.pk
    assert rows[bare.free2zaddr]["preview_image"] is None

    detail = api_client.get(f"/api/zpage/{with_body.free2zaddr}/").json()
    assert detail["featured_image"] is None
    assert detail["preview_image"]["id"] == body.pk


@pytest.mark.django_db
def test_subscriber_only_body_never_previews_in_public(
    api_client, creator_factory,
):
    creator = creator_factory()
    body = _image(creator, stem="paid")
    page = _page(
        creator, f"![a]({_public_path(body)})", is_subscriber_only=True,
    )
    assert page.body_image_id == body.pk  # derived, but never exposed

    rows = _listed(api_client, creator)
    assert rows[page.free2zaddr]["preview_image"] is None
    assert page.get_featured_image() != body.get_thumbnail()


@pytest.mark.django_db
def test_upload_made_private_after_save_stops_previewing(
    api_client, creator_factory,
):
    creator = creator_factory()
    body = _image(creator, stem="later-gated")
    page = _page(creator, f"![a]({_public_path(body)})")
    GenericFile.objects.filter(pk=body.pk).update(access="members")

    rows = _listed(api_client, creator)
    assert rows[page.free2zaddr]["preview_image"] is None

    GenericFile.objects.filter(pk=body.pk).delete()
    page.refresh_from_db()
    assert page.body_image_id is None


@pytest.mark.django_db
def test_translated_listing_keeps_the_page_preview(
    api_client, creator_factory,
):
    creator = creator_factory()
    body = _image(creator, stem="source")
    page = _page(
        creator, f"![a]({_public_path(body)})", source_language="en",
    )
    ZPageTranslation.objects.create(
        zpage=page, language="es", title="Título", content="Sin imágenes",
        is_published=True,
    )
    response = api_client.get(
        f"/api/zpage/?username={creator.username}&lang=es"
    )
    assert response.status_code == 200
    row = response.json()["results"][0]
    assert row["actual_language"] == "es"
    assert row["preview_image"]["id"] == body.pk


@pytest.mark.django_db
def test_social_card_falls_back_to_the_body_image(creator_factory):
    creator = creator_factory()
    body = _image(creator, stem="social")
    page = _page(creator, f"![a]({_public_path(body)})")
    assert page.get_featured_image() == body.get_thumbnail()


@pytest.mark.django_db
def test_listing_query_count_does_not_grow_with_body_previews(
    api_client, creator_factory,
):
    creator = creator_factory()

    def count():
        with CaptureQueriesContext(connection) as queries:
            rows = _listed(api_client, creator)
        assert all(row["preview_image"] for row in rows.values())
        return len(queries)

    _page(creator, f"![a]({_public_path(_image(creator, stem='p0'))})")
    one = count()
    for i in range(1, 4):
        _page(creator, f"![a]({_public_path(_image(creator, stem=f'p{i}'))})")
    assert count() == one


# ---------------------------------------------------------------------------
# backfill of pages written before the column existed
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_backfill_derives_existing_pages_without_touching_updated_at(
    creator_factory,
):
    creator = creator_factory()
    body = _image(creator, stem="legacy")
    page = _page(creator, f"![a]({_public_path(body)})")
    zPage.objects.filter(pk=page.pk).update(body_image=None)
    before = zPage.objects.get(pk=page.pk).updated_at

    first_run = backfill_body_images(zPage, GenericFile.objects, "default")

    page.refresh_from_db()
    assert first_run == (1, 0)
    assert page.body_image_id == body.pk
    assert page.updated_at == before
    assert backfill_body_images(
        zPage, GenericFile.objects, "default") == (0, 0)
