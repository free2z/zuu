import { isSubscriptionUsername } from "./subscription-username.ts";

// Suffixes are our own route tails (`dashboard/notifications`), never user text.
const PROFILE_SUFFIX = /^(?:[a-z0-9-]+)(?:\/[a-z0-9-]+)*$/;

/**
 * Profile path for a creator username, or null when there is nothing to link.
 *
 * `/${username}` stringifies a missing username to `/null` or `/undefined`.
 * That is not a profile. Callers omit the link instead of inventing one.
 * A username that is the word "null" is left alone: that is a present name.
 */
export function profilePath(username: unknown, suffix = ""): string | null {
  if (!isSubscriptionUsername(username)) return null;
  if (suffix === "") return `/${username}`;
  if (!PROFILE_SUFFIX.test(suffix)) return null;
  return `/${username}/${suffix}`;
}
