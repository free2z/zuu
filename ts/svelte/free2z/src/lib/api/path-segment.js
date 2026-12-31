// The one encoder for a value that fills a segment of an API path.
//
// The generated clients call it for every path argument (see the operation
// transformer in `orval.config.ts`), and every hand-written `/api/...` path in
// `src/` calls it too. Pass the plain value: a caller that encodes first gets
// a double-encoded path.
//
// Kept as plain JS with no SvelteKit imports, like request.js, so
// `npm test` (node --test) can exercise it directly.

/**
 * The value cannot name one path segment, so no API resource has this name.
 * `status` is 404 for that reason: a loader that already renders "not found"
 * for the API's 404 renders it for this too.
 */
export class ApiPathSegmentError extends TypeError {
  status = 404;

  constructor() {
    super("This value cannot be used as one segment of an API path.");
    this.name = "ApiPathSegmentError";
  }
}

/** @param {string} text */
function isOneSegment(text) {
  return (
    text !== "" && text !== "." && text !== ".." && !/[/\\\u0000]/.test(text)
  );
}

/**
 * Percent-encode one path segment.
 *
 * Any name that is one segment is kept: dots, spaces, `%`, `?`, `#` and
 * non-ASCII letters all encode and reach the API as written. Refused, both as
 * given and after one round of percent-decoding: an empty value, `.`, `..`,
 * and a value holding a separator. A separator is refused rather than encoded
 * because the API server decodes the path before it matches a route, so `%2F`
 * would still divide it.
 *
 * @param {string | number | null | undefined} value
 * @returns {string}
 */
export function apiPathSegment(value) {
  const text = value === null || value === undefined ? "" : String(value);
  let decoded = text;
  try {
    decoded = decodeURIComponent(text);
  } catch {
    // Not percent-encoded text (`100%`): the value is only itself.
  }
  if (!isOneSegment(text) || !isOneSegment(decoded)) {
    throw new ApiPathSegmentError();
  }
  try {
    return encodeURIComponent(text);
  } catch {
    // An unpaired surrogate has no UTF-8 form.
    throw new ApiPathSegmentError();
  }
}
