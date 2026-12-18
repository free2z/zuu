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
MARKDOWN_IMAGE_RE = re.compile(
    r"!\[(?:[^\]\\\n]|\\.)*\]"
    r"\(\s*(?:<([^>\n]+)>|([^\s()<>]+))"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^)\n]*\)))?\s*\)"
)

# Inline code spans: a run of backticks closed by a run of the same length on
# the same line. Not a full CommonMark implementation; over-stripping only
# makes a page fall back to the default image, which is the safe direction.
INLINE_CODE_RE = re.compile(r"(`+)(?:(?!\1).)+?\1")


def _blank(match):
    return " " * len(match.group(0))


def body_image_upload_names(content: str):
    """Storage names (``<username>/<file>``) of first-party images in
    ``content``, in document order, de-duplicated and capped.

    Pure: no database access. Considers inline Markdown images and the
    ``::embed[...]``/``::iframe[...]`` directives the renderer turns into an
    image. Video embeds are skipped; anything off-site is skipped.
    """
    normalized = (content or "").replace("\r\n", "\n").replace("\r", "\n")
    normalized = FRONTMATTER_RE.sub("", normalized, count=1)
    visible = INLINE_CODE_RE.sub(_blank, _strip_fenced_blocks(normalized))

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


def backfill_body_images(zpage_model, files, using, batch_size=500):
    """Set ``body_image`` for every existing page from its current body.

    Idempotent and batched by primary key. Writes ``body_image`` only, via a
    queryset update, so ``updated_at`` and every freshness timestamp are left
    alone: deriving a preview is not an edit.
    """
    queryset = zpage_model._base_manager.using(using)
    last_pk = 0
    changed = 0
    while True:
        rows = list(
            queryset.filter(pk__gt=last_pk, content__contains="/uploadz/")
            .order_by("pk")
            .values_list("pk", "content", "creator_id", "body_image_id")
            [:batch_size]
        )
        if not rows:
            return changed
        for pk, content, creator_id, current in rows:
            derived = derive_body_image_id(content, creator_id, files)
            if derived != current:
                queryset.filter(pk=pk).update(body_image_id=derived)
                changed += 1
        last_pk = rows[-1][0]
