/**
 * Scheme allowlist for every string this app is about to hand to a live URL
 * sink — `el.src`, `el.href`, `window.open`, `location =`.
 *
 * WHY A PARSER AND NOT A REGEXP. The obvious implementation is
 * `!/^javascript:/i.test(url)`, and it loses. All of these are `javascript:` to
 * a browser and none of them match that pattern:
 *
 *   "JaVaScRiPt:alert(1)"          case
 *   "java\tscript:alert(1)"        the URL parser strips ASCII tab/LF/CR
 *   "  javascript:alert(1)"        leading C0 controls and space are stripped
 *   "&;avascript:alert(1)"     the HTML parser decodes entities first
 *   "data:text/html;base64,…"     not `javascript:` at all, still script
 *   "vbscript:msgbox(1)"          a scheme a javascript-only blocklist forgets
 *
 * `new URL()` is the same WHATWG parser the browser uses to resolve the
 * attribute, so it collapses every one of those to `protocol === "javascript:"`
 * before we decide. Comparing the parsed protocol against a closed set is the
 * only check that cannot be out-encoded: a scheme we have never heard of is
 * rejected by default rather than allowed by omission.
 *
 * Runs on the server too (SSR, `@sveltejs/adapter-node`) — `URL` is a global in
 * Node, so nothing here touches `document` or `window`.
 */
const SAFE_URL_PROTOCOLS = new Set(["http:", "https:"]);

/**
 * An absolute `http:`/`https:` URL, or `null`.
 *
 * Returns the PARSED `href`, not the input, so callers cannot accidentally use
 * a raw string that the parser read differently than they did.
 */
export function getSafeHttpUrl(url: unknown): string | null {
  if (typeof url !== "string" || url === "") {
    return null;
  }

  try {
    const parsed = new URL(url);
    return SAFE_URL_PROTOCOLS.has(parsed.protocol) ? parsed.href : null;
  } catch {
    return null;
  }
}

/**
 * Same allowlist, but also admits a root-relative path.
 *
 * Uploads are served from `PUBLIC_API_BASE_URL`, which is empty in dev, in the
 * test suite and in any deployment where the API is same-origin — so
 * `renderUploadEmbed` legitimately emits `/uploadz/...` with no origin, and a
 * strict absolute-URL check would silently drop every same-origin audio embed.
 *
 * The browser strips ASCII tab and line breaks before parsing. Disallow
 * those anywhere and classify the normalized path before returning it.
 */
export function getSafeMediaUrl(url: unknown): string | null {
  if (typeof url !== "string" || /[\t\r\n]/.test(url)) return null;
  const value = url.trim();
  if (!value.startsWith("/")) return getSafeHttpUrl(value);
  if (/^\/[/\\]/.test(value)) return null;

  // Root-relative paths can be normalized identically on the server and
  // client. Keep exactly one leading slash even after resolving dot segments.
  const base = "https://media.invalid";
  try {
    const parsed = new URL(value, base);
    if (parsed.origin !== base || parsed.pathname.startsWith("//")) return null;
    return parsed.pathname + parsed.search + parsed.hash;
  } catch {
    return null;
  }
}

/**
 * Only validated root-relative media is first-party without a page origin
 * during server rendering. Other URLs need an explicit origin comparison.
 */
export function isThirdPartyMediaUrl(
  url: unknown,
  pageOrigin: string | null,
): boolean {
  if (typeof url !== "string" || url === "") {
    return false;
  }

  const safe = getSafeMediaUrl(url);
  if (!safe) return true;
  if (safe.startsWith("/")) return false;
  return !pageOrigin || new URL(safe).origin !== pageOrigin;
}
