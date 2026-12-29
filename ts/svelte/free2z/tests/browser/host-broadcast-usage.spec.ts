import { expect, test, type Page } from "@playwright/test";
import { devSourceModuleLoader } from "./dev-source-module";

// #1418: the broadcaster sees the 2Z their live broadcast has used so far.
// Mounted directly (no RealtimeKit), with the owner-only usage endpoint
// stubbed, so the assertions are about what the host view renders from the
// exact decimal the server sends.

const USER = "usage-host";
const USAGE_PATH = `**/api/dyte/${USER}/broadcast-usage`;
const loader = devSourceModuleLoader(
  "/src/lib/components/stream/HostBroadcastUsage.svelte",
);

async function mountUsage(page: Page, viewers: number) {
  await page.goto("/search");
  await page.evaluate(
    async ({ loader, user, viewers }) => {
      const svelteModule = "/tests/browser/svelte-runtime.ts";
      const [{ default: Usage }, { mount }] = await Promise.all([
        import(loader).then((module) => module.source),
        import(/* @vite-ignore */ svelteModule),
      ]);
      const target = document.createElement("div");
      document.body.prepend(target);
      mount(Usage, { target, props: { username: user, viewers } });
    },
    { loader, user: USER, viewers },
  );
}

test("shows the exact settled usage, the current rate, and refreshes on return to the tab", async ({
  page,
}) => {
  let amount = "12.750";
  let requests = 0;
  await page.route(USAGE_PATH, (route) => {
    requests++;
    return route.fulfill({
      json: {
        amount_2z: amount,
        complete: false,
        as_of: "2026-12-14T12:00:00Z",
        status: "available",
      },
    });
  });
  await mountUsage(page, 3);

  const card = page.getByTestId("host-broadcast-usage");
  await expect(page.getByTestId("host-broadcast-usage-amount")).toHaveText(
    "12.75 2Z",
  );
  await expect(page.getByTestId("host-broadcast-usage-status")).toContainText(
    "Partial · updated",
  );
  await expect(page.getByTestId("host-broadcast-usage-rate")).toHaveText(
    "Rate: about 1.5 2Z/min now (1 2Z per 2 min per viewer)",
  );
  await expect(card).toHaveAttribute("aria-label", "2Z used by this broadcast");

  // Milli-2Z must survive: truncating to cents would understate the charge.
  amount = "13.125";
  await page.evaluate(() =>
    document.dispatchEvent(new Event("visibilitychange")),
  );
  await expect(page.getByTestId("host-broadcast-usage-amount")).toHaveText(
    "13.125 2Z",
  );
  expect(requests).toBe(2);
});

test("says when usage failed or is unavailable instead of showing a number", async ({
  page,
}) => {
  let reply: "unavailable" | "error" = "error";
  await page.route(USAGE_PATH, (route) =>
    reply === "error"
      ? route.fulfill({ status: 503, json: { detail: "down" } })
      : route.fulfill({
          json: {
            amount_2z: null,
            complete: false,
            as_of: "2026-12-14T12:00:00Z",
            status: "unavailable",
          },
        }),
  );
  await mountUsage(page, 0);

  await expect(page.getByTestId("host-broadcast-usage-amount")).toHaveText(
    "Could not load",
  );
  await expect(page.getByTestId("host-broadcast-usage-rate")).toHaveText(
    "Rate: 1 2Z per 2 min per viewer",
  );

  reply = "unavailable";
  await page.evaluate(() =>
    document.dispatchEvent(new Event("visibilitychange")),
  );
  await expect(page.getByTestId("host-broadcast-usage-amount")).toHaveText(
    "Not available yet",
  );
  await expect(page.getByTestId("host-broadcast-usage-status")).toHaveText("");
});
