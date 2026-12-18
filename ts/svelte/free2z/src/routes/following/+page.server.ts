import { redirect } from "@sveltejs/kit";
import { zpageList } from "$lib/api/zpage/zpage";
import * as env from "$app/env/private";
import { loginDestination } from "$lib/login-destination";
import { getSessionCookie } from "$lib/server/backend";
import {
  FOLLOWING_PAGE_SIZE,
  cursorFromNext,
  followingHref,
  parseFollowingCursor,
} from "$lib/following.js";

// The signed-in reader's feed of pages from creators they follow or are a
// member of (`GET /api/zpage/?following=true`). Personal by definition, so the
// response is never shared-cacheable, and a visitor without a session has
// nothing to see here: send them to sign in and back.
export async function load(event) {
  const { url, cookies } = event;
  const here = url.pathname + url.search;
  if (!getSessionCookie(cookies)) {
    redirect(302, loginDestination(here));
  }

  const cursor = parseFollowingCursor(url.searchParams);
  const cookie = event.request?.headers?.get("cookie");
  const options = {
    headers: cookie ? { cookie } : undefined,
    baseURL: env.PRIVATE_API_BASE_URL || "",
  };

  let response: any;
  try {
    response = await zpageList(
      {
        following: true,
        pagination: "cursor",
        page_size: FOLLOWING_PAGE_SIZE,
        lang: event.locals.locale,
        ...(cursor ? { cursor } : {}),
      },
      options,
    );
  } catch (error: any) {
    // The only header write on the failure path (SvelteKit refuses a second).
    event.setHeaders({ "cache-control": "no-store", vary: "Cookie" });
    // An expired or revoked session: the cookie existed but proved nothing.
    if (error?.status === 401 || error?.status === 403) {
      redirect(302, loginDestination(here));
    }
    // A stale or hand-edited cursor is a navigation mistake, not an outage.
    if (error?.status === 404 && cursor) {
      redirect(302, followingHref());
    }
    console.error("Following: zpage fetch failed", error?.status ?? error);
    return {
      stories: [],
      nextHref: null,
      isContinuation: Boolean(cursor),
      failed: true,
    };
  }

  event.setHeaders({ "cache-control": "private, no-cache", vary: "Cookie" });
  const nextCursor = cursorFromNext(response?.next);
  return {
    stories: response?.results || [],
    nextHref: nextCursor ? followingHref({ cursor: nextCursor }) : null,
    isContinuation: Boolean(cursor),
    failed: false,
  };
}
