// Pure helpers for the /following feed.
//
// Plain JS with no SvelteKit imports (like $lib/trending.js) so the rules are
// unit-tested directly by `npm test` (node --test). The feed itself is
// `GET /api/zpage/?following=true`, which is keyset-paginated: the API hands
// back an absolute `next` URL carrying an opaque `cursor`, and this route
// re-exposes only that token as `/following?cursor=…`.

/** Page size for the following grid. 12 divides evenly into 2/3/4 columns. */
export const FOLLOWING_PAGE_SIZE = 12;

/** The backend refuses longer cursors with a 404; do not even forward them. */
const MAX_CURSOR_LENGTH = 1024;

/** The cursor is unpadded URL-safe base64 (pagination.py `_encode_cursor`). */
const CURSOR_PATTERN = /^[A-Za-z0-9_-]+$/;

/**
 * The continuation token from a `/following` URL, or `null` for page 1.
 * Anything that cannot be a cursor the API issued is dropped rather than sent
 * upstream, so a mangled link lands on the newest page instead of an error.
 *
 * @param {URLSearchParams | null | undefined} searchParams
 * @returns {string | null}
 */
export function parseFollowingCursor(searchParams) {
  const raw = searchParams?.get?.("cursor") ?? "";
  if (!raw || raw.length > MAX_CURSOR_LENGTH || !CURSOR_PATTERN.test(raw)) {
    return null;
  }
  return raw;
}

/**
 * Extract the cursor from the API's absolute `next` link. Only the token is
 * kept: the link's host and other parameters are the API's, never a place this
 * page should navigate to.
 *
 * @param {string | null | undefined} next
 * @returns {string | null}
 */
export function cursorFromNext(next) {
  if (!next || typeof next !== "string") return null;
  let url;
  try {
    url = new URL(next, "http://api.invalid");
  } catch {
    return null;
  }
  return parseFollowingCursor(url.searchParams);
}

/**
 * The /following href for a continuation token (or page 1 when absent).
 *
 * @param {{ cursor?: string | null }} [params]
 * @returns {string}
 */
export function followingHref({ cursor = null } = {}) {
  if (!cursor) return "/following";
  return `/following?${new URLSearchParams({ cursor }).toString()}`;
}
