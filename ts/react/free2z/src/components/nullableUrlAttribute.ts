const STRINGIFIED_NOTHING = new Set(["null", "undefined"]);

/**
 * srcSet for a thumbnail. A missing thumbnail must not become srcset="null":
 * that is a directory-relative URL. Empty and the stringified sentinels are
 * omitted. A real thumbnail string is returned unchanged.
 */
export function thumbnailSrcSet(thumbnail: unknown): string | undefined {
  if (typeof thumbnail !== "string") return undefined;
  const value = thumbnail.trim();
  if (!value || STRINGIFIED_NOTHING.has(value)) return undefined;
  return value;
}

/**
 * Where to send the fan after subscribe. Null, undefined, and blank do not
 * navigate. A relative "null" is the same stringification and is not a page.
 * Real member pages from get_url start with a single slash.
 */
export function memberPageTarget(memberPage: unknown): string | null {
  if (typeof memberPage !== "string") return null;
  const target = memberPage.trim();
  if (!target || STRINGIFIED_NOTHING.has(target)) return null;
  if (target.startsWith("/") && !target.startsWith("//")) return target;
  if (/^https?:\/\//i.test(target)) return target;
  return null;
}
