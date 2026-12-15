import { expect, test, type BrowserContext } from "@playwright/test";
import { browserMockApiOrigin } from "./ports";

// /following (#50): the signed-in reader's keyset-paged feed of pages from
// creators they follow or are a member of. Server-rendered, so the upstream
// answers come from mock-api.mjs (keyed on the `following-fixture*` session).

const MOCK_API_ORIGIN = browserMockApiOrigin();

async function withSession(context: BrowserContext, value: string) {
  await context.addCookies([
    { name: "sessionid", value, domain: "127.0.0.1", path: "/" },
  ]);
}

test("anonymous visitors are sent to sign in and back", async ({ page }) => {
  await page.goto("/following");
  await expect(page).toHaveURL(/\/login\?next=%2Ffollowing/);
});

test("renders followed pages and walks the keyset cursor", async ({
  page,
  context,
  request,
}) => {
  await request.delete(`${MOCK_API_ORIGIN}/__requests`);
  await withSession(context, "following-fixture");

  await page.goto("/following");
  const feed = page.getByTestId("following-feed");
  await expect(feed.getByText("Followed newest-post")).toBeVisible();
  await expect(feed.getByText("Followed member-post")).toBeVisible();

  const older = page.getByRole("link", { name: "Older →" });
  await expect(older).toHaveAttribute(
    "href",
    "/following?cursor=FOLLOWINGPAGE2",
  );
  await older.click();
  await expect(page).toHaveURL(/\/following\?cursor=FOLLOWINGPAGE2$/);
  await expect(feed.getByText("Followed older-post")).toBeVisible();
  await expect(feed.getByText("Followed newest-post")).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Older →" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "← Newest" })).toHaveAttribute(
    "href",
    "/following",
  );

  // What SSR actually asked the API: the keyset following feed, with the
  // reader's session, and never a page number.
  const upstream: { path: string; cookie: string | null }[] = await (
    await request.get(`${MOCK_API_ORIGIN}/__requests`)
  ).json();
  const feedCalls = upstream.filter(
    (r) =>
      r.path.startsWith("/api/zpage/?") && r.path.includes("following=true"),
  );
  expect(feedCalls.length).toBeGreaterThanOrEqual(2);
  for (const call of feedCalls) {
    expect(call.cookie).toContain("sessionid=following-fixture");
    const params = new URL(call.path, "http://x").searchParams;
    expect(params.get("pagination")).toBe("cursor");
    expect(params.get("page")).toBeNull();
  }
  expect(
    feedCalls.some(
      (r) =>
        new URL(r.path, "http://x").searchParams.get("cursor") ===
        "FOLLOWINGPAGE2",
    ),
  ).toBe(true);
});

test("a reader who follows nobody gets an empty state with a way out", async ({
  page,
  context,
}) => {
  await withSession(context, "following-fixture-empty");
  await page.goto("/following");
  const empty = page.getByTestId("following-empty");
  await expect(empty).toContainText(
    "Follow creators or become a member, and their new pages will show up here.",
  );
  await expect(
    empty.getByRole("link", { name: "Find creators" }),
  ).toHaveAttribute("href", "/creators");
});

test("a revoked session goes back to sign in", async ({ page, context }) => {
  await withSession(context, "following-fixture-expired");
  await page.goto("/following");
  await expect(page).toHaveURL(/\/login\?next=%2Ffollowing/);
});
