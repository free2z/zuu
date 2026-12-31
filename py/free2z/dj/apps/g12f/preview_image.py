"""
A zPage's preview image when the creator set no featured image (#51).

Listings, the detail API and the social card used to fall straight back to
the site logo for a page with no featured image, even when the article body
opens with a perfectly good photo. The list payload carries only an excerpt
-- the body is never loaded for a listing -- so no client can recover that
photo on its own. The choice is therefore made HERE, once, when the body is
written, and persisted as ``zPage.body_image``; every reader then agrees.

What is eligible, and why
-------------------------
* **Only the page creator's OWN upload.** A body may reference anybody's
  ``/uploadz/...`` path. Promoting someone else's file to a card would put
  their upload (and, through ``FeaturedImageSerializer``, its title and
  description) in front of every listing reader on the strength of an
  author typing its path -- the same metadata-oracle class
  ``embedded_media`` refuses.
* **Only ``access == "public"`` images.** A ``members`` or ``private``
  upload is behind authentication; advertising it in a public listing is
  either a broken image or a leak.
* **Only first-party uploads.** Arbitrary Markdown URLs -- other hosts,
  protocol-relative ``//host/x.png``, loopback, link-local -- are never
  candidates. A card in a scrolling list is fetched by every reader, so a
  remote URL there is a tracking beacon on the whole audience.
* **Only what the reader actually sees.** Fenced code, frontmatter and
  inline code spans are removed before scanning, mirroring the renderer,
  exactly as ``embedded_media`` does for videos.

The read side (``zPage.get_body_preview_image``) re-checks access, owner and
mime type on every render, so an upload switched to ``members`` after the
page was saved stops being advertised immediately, and a subscriber-only
page never exposes a body image at all: its body is paid content.
"""
import re
import time
from typing import NamedTuple

from django.db import OperationalError, connections, transaction
from django.db.models import Q

from dj.apps.g12f.embedded_media import (
    EMBED_DIRECTIVE_RE,
    FRONTMATTER_RE,
    VIDEO_EXTENSION_RE,
    _strip_fenced_blocks,
    upload_name_for_embed,
)

# A body has no bound on how many images it references. Only the first few
# can ever win, and this runs inside ``zPage.save()``, so cap the ``IN``
# list rather than let one page turn every save into a huge lookup.
MAX_BODY_IMAGE_CANDIDATES = 20

# Inline Markdown image: ``![alt](dest)``, ``![alt](<dest>)`` and either form
# followed by a quoted or parenthesized title. Reference-style images
# (``![alt][ref]``) are not supported by the editor and are not matched.
#
# An escaped ``\![`` opens no image. Neither the alt text, the ``<dest>`` nor a
# parenthesized title may contain its own opener, as in CommonMark for the last
# two; for alt text the nested image is matched on its own instead. That also
# keeps the scan linear when a body holds many unterminated openers.
MARKDOWN_IMAGE_RE = re.compile(
    r"(?<!\\)(?:\\\\)*!\[(?:(?!!\[)[^\]\\\n]|\\.)*\]"
    r"\(\s*(?:<([^<>\n]+)>|([^\s()<>]+))"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*\)"
)

BACKTICKS_RE = re.compile(r"`+")


def _blank_inline_code(line: str) -> str:
    """Replace inline code spans with spaces.

    A span is a run of backticks closed by the next run of exactly the same
    length, as in CommonMark, but only on one line. Each run is visited once,
    so a body full of unclosed runs costs no more than any other.
    """
    runs = [match.span() for match in BACKTICKS_RE.finditer(line)]
    closer = [None] * len(runs)
    next_of_length = {}
    for index in range(len(runs) - 1, -1, -1):
        length = runs[index][1] - runs[index][0]
        closer[index] = next_of_length.get(length)
        next_of_length[length] = index
    parts = []
    index = position = 0
    while index < len(runs):
        if closer[index] is None:
            index += 1
            continue
        start, end = runs[index][0], runs[closer[index]][1]
        parts += [line[position:start], " " * (end - start)]
        position = end
        index = closer[index] + 1
    return "".join(parts) + line[position:]


def body_image_upload_names(content: str):
    """Storage names (``<username>/<file>``) of first-party images in
    ``content``, in document order, de-duplicated and capped.

    Pure: no database access. Considers inline Markdown images and the
    ``::embed[...]``/``::iframe[...]`` directives the renderer turns into an
    image. Video embeds are skipped; anything off-site is skipped.
    """
    normalized = (content or "").replace("\r\n", "\n").replace("\r", "\n")
    normalized = FRONTMATTER_RE.sub("", normalized, count=1)
    visible = "\n".join(
        _blank_inline_code(line)
        for line in _strip_fenced_blocks(normalized).split("\n")
    )

    found = []
    for match in MARKDOWN_IMAGE_RE.finditer(visible):
        found.append((match.start(), match.group(1) or match.group(2)))
    for match in EMBED_DIRECTIVE_RE.finditer(visible):
        value = match.group(1).strip()
        if VIDEO_EXTENSION_RE.search(value.split("#", 1)[0]):
            continue
        found.append((match.start(), value))
    found.sort(key=lambda item: item[0])

    names = []
    for _position, value in found:
        name = upload_name_for_embed(value.strip())
        if name and name not in names:
            names.append(name)
            if len(names) >= MAX_BODY_IMAGE_CANDIDATES:
                break
    return names


def eligible_body_image_filter(creator_id):
    """The stored-selection predicate, as ``GenericFile`` filter kwargs."""
    return {
        "owner_id": creator_id,
        "access": "public",
        "mime_type__startswith": "image/",
    }


def derive_body_image_id(content: str, creator_id, files=None):
    """Primary key of the first eligible image in ``content``, or ``None``.

    ``files`` is the ``GenericFile`` manager/queryset to resolve against;
    the backfill migration passes its historical model.
    """
    if not creator_id:
        return None
    names = body_image_upload_names(content)
    if not names:
        return None
    if files is None:
        from dj.apps.uploads.models import GenericFile
        files = GenericFile.objects
    rows = files.filter(
        file__in=names, **eligible_body_image_filter(creator_id),
    ).order_by("pk").values_list("pk", "file")
    by_name = {}
    for pk, name in rows:
        # Legacy shared-file pairs can share a name; the oldest row wins,
        # matching the unique constraint's choice of canonical owner.
        by_name.setdefault(name, pk)
    for name in names:
        if name in by_name:
            return by_name[name]
    return None


def hold_body_image_id(derived, content: str, creator_id, using):
    """``derived``, kept from being deleted until the transaction ends.

    An upload can be deleted after it was chosen and before the page commits,
    and the foreign key would then refuse the whole save. ``FOR KEY SHARE`` is
    the lock that check takes itself: it makes a delete wait and nothing else.
    If the upload is already gone, the next eligible one takes its place.
    """
    from dj.apps.uploads.models import GenericFile
    table = connections[using].ops.quote_name(GenericFile._meta.db_table)
    while derived is not None:
        with connections[using].cursor() as cursor:
            cursor.execute(
                f"SELECT 1 FROM {table} WHERE id = %s FOR KEY SHARE",
                [derived],
            )
            if cursor.fetchone():
                break
        derived = derive_body_image_id(
            content, creator_id, GenericFile.objects.using(using),
        )
    return derived


# How long one backfill write waits for a row an editor or a delete holds. It
# is shorter than PostgreSQL's one-second ``deadlock_timeout``, so if the two
# ever wait on each other it is the backfill that yields, not the request.
BACKFILL_LOCK_TIMEOUT = "500ms"
BACKFILL_ATTEMPTS = 5
BACKFILL_FIELDS = ("pk", "content", "creator_id", "body_image_id")
LOCK_NOT_AVAILABLE = "55P03"
DEADLOCK_DETECTED = "40P01"


class BackfillResult(NamedTuple):
    """``changed`` pages were rewritten. ``contended`` pages kept changing or
    stayed locked through every attempt; run it again to settle them."""

    changed: int
    contended: int


def _store_if_unchanged(queryset, files, using, row, derived):
    """Write ``derived`` only if the page is still exactly ``row``.

    The comparison is part of the ``UPDATE``, so PostgreSQL re-evaluates it
    against the committed row after waiting for a concurrent writer. The chosen
    upload is locked first, the order an upload delete uses, so it cannot be
    deleted or switched to another access level before this commits.
    """
    pk, content, creator_id, current = row
    with transaction.atomic(using=using):
        with connections[using].cursor() as cursor:
            cursor.execute(f"SET LOCAL lock_timeout = '{BACKFILL_LOCK_TIMEOUT}'")
        if derived is not None and not files.filter(
            pk=derived, **eligible_body_image_filter(creator_id),
        ).select_for_update(no_key=True).values_list("pk", flat=True).first():
            return False
        return bool(
            queryset.filter(
                pk=pk, content=content, creator_id=creator_id,
                body_image_id=current,
            ).update(body_image_id=derived)
        )


def _converge_page(queryset, files, using, row):
    """Make one page's stored preview match its body.

    ``True`` if it was rewritten, ``False`` if nothing was needed, ``None`` if
    it could not be settled within ``BACKFILL_ATTEMPTS``.
    """
    pk, *_ = row
    for attempt in range(BACKFILL_ATTEMPTS):
        if attempt:
            time.sleep(0.1 * attempt)
            row = queryset.filter(pk=pk).values_list(*BACKFILL_FIELDS).first()
            if row is None:
                return False
        _pk, content, creator_id, current = row
        derived = derive_body_image_id(content, creator_id, files)
        if derived == current:
            return False
        try:
            if _store_if_unchanged(queryset, files, using, row, derived):
                return True
        except OperationalError as exc:
            # psycopg 3 names it ``sqlstate``, psycopg2 ``pgcode``.
            cause = exc.__cause__
            state = getattr(cause, "sqlstate", None) or getattr(
                cause, "pgcode", None)
            if state not in (LOCK_NOT_AVAILABLE, DEADLOCK_DETECTED):
                raise
    return None


def backfill_body_images(zpage_model, files, using, batch_size=500):
    """Make every page's ``body_image`` match its current body.

    Safe to run while pages are being edited, to stop at any point and to run
    again: each page commits on its own and a page that already matches is not
    written. Pages that no longer reference an upload but still store a preview
    are included, because a release that predates the column can leave them that
    way. Writes ``body_image`` only, via a queryset update, so ``updated_at``
    and every freshness timestamp are left alone: deriving a preview is not an
    edit. See ``docs/free2z/backend/zpage-preview-image-rollout.md``.
    """
    queryset = zpage_model._base_manager.using(using)
    candidates = queryset.filter(
        Q(content__contains="/uploadz/") | Q(body_image_id__isnull=False)
    )
    last_pk = 0
    changed = contended = 0
    while True:
        rows = list(
            candidates.filter(pk__gt=last_pk)
            .order_by("pk")
            .values_list(*BACKFILL_FIELDS)[:batch_size]
        )
        if not rows:
            return BackfillResult(changed, contended)
        for row in rows:
            outcome = _converge_page(queryset, files, using, row)
            if outcome is None:
                contended += 1
            elif outcome:
                changed += 1
        last_pk = rows[-1][0]
