import { expect, test, type Page } from "@playwright/test";
import { ignoredBrowserNoise } from "./browser-noise.mjs";

type FixtureProps = {
  extraSharers?: string[];
  canShare?: boolean;
  maxShares?: number;
  selfSharing?: boolean;
  enableFails?: boolean;
};

/** Mount the fixture and return the list that collects browser errors. */
async function mountFixture(
  page: Page,
  props: FixtureProps = {},
  options: { withoutDisplayMedia?: boolean } = {},
) {
  const browserErrors: string[] = [];
  await page.goto("/");
  await page.evaluate(
    async ({ props, withoutDisplayMedia }) => {
      if (withoutDisplayMedia)
        // Mobile browsers without getDisplayMedia expose no mediaDevices API to share with.
        Object.defineProperty(navigator, "mediaDevices", {
          configurable: true,
          value: {},
        });
      const target = document.createElement("div");
      target.dataset.testid = "mounted-share-fixture";
      document.body.append(target);
      // Vite serves these source modules to the browser; TypeScript cannot resolve absolute dev-server URLs.
      const runtimeUrl = "/tests/browser/svelte-runtime.ts";
      const fixtureUrl =
        "/tests/browser/concurrent-screen-shares-fixture.svelte";
      const runtime = import(runtimeUrl);
      const fixture = import(fixtureUrl);
      const [{ mount }, { default: Fixture }] = await Promise.all([
        runtime,
        fixture,
      ]);
      (window as any).__mountedShares = mount(Fixture, { target, props });
    },
    { props, withoutDisplayMedia: Boolean(options.withoutDisplayMedia) },
  );
  await expect(page.getByTestId("share-fixture-ready")).toHaveAttribute(
    "data-ready",
    "true",
  );
  // The signed-out landing page probes /api/auth/user/ and gets 401. That
  // response can land after the fixture mounts, so ignore only that probe.
  page.on("requestfailed", (request) =>
    browserErrors.push(
      `REQUEST FAILED ${request.url()}: ${request.failure()?.errorText}`,
    ),
  );
  page.on("response", (response) => {
    if (response.status() < 400) return;
    const hit = { status: response.status(), url: response.url() };
    if (ignoredBrowserNoise("http", hit)) return;
    browserErrors.push(`HTTP ${hit.status} ${hit.url}`);
  });
  page.on("pageerror", (error) =>
    browserErrors.push(error.stack ?? error.message),
  );
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    const text = message.text();
    if (ignoredBrowserNoise("console", text)) return;
    browserErrors.push(text);
  });
  return browserErrors;
}

test("renders concurrent remote/self shares and cleans up late owned subscriptions", async ({
  page,
}) => {
  const browserErrors = await mountFixture(page);
  await expect(page.getByTestId("concurrent-screen-shares")).toBeVisible();
  await expect(
    page.getByTestId("screen-share-grid").getByText("Ada", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByTestId("screen-share-grid").getByText("Bea", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByTestId("screen-share-grid").getByText("You", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText(/loading/i)).toHaveCount(0);
  // Three shares fit the grid and this viewer may not share: no extra notices.
  await expect(page.getByTestId("screen-share-overflow")).toHaveCount(0);
  await expect(
    page.locator('[data-testid^="screen-share-notice-"]'),
  ).toHaveCount(0);
  const firstCalls = await page.evaluate(() => window.__shareFixture.calls);
  expect(firstCalls).toContain("subscribe:remote-a");
  expect(firstCalls).toContain("subscribe:remote-b");
  expect(firstCalls.some((call) => call.includes("self"))).toBe(false);
  await page.evaluate(() => window.__shareFixture.resolve("remote-a"));
  await page.evaluate(() => window.__shareFixture.reject("remote-b"));
  await expect(page.getByRole("status")).toContainText(/could not subscribe/i);

  await page.getByRole("button", { name: "Bea" }).click();
  await expect(page.getByRole("button", { name: "Bea" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await page.evaluate(() => window.__shareFixture.stop("remote-a"));
  await page.evaluate(() => window.__shareFixture.resolve("remote-a"));
  await expect
    .poll(() => page.evaluate(() => window.__shareFixture.calls))
    .toContain("unsubscribe:remote-a");
  await expect(
    page.getByTestId("screen-share-grid").getByText("Ada", { exact: true }),
  ).toHaveCount(0);
  await expect
    .poll(() => page.evaluate(() => window.__shareFixture.calls))
    .toContain("unsubscribe:remote-a");

  await page.evaluate(() => window.__shareFixture.leave("remote-b"));
  await expect(
    page.getByTestId("screen-share-grid").getByText("Bea", { exact: true }),
  ).toHaveCount(0);
  await page.evaluate(() => window.__shareFixture.dispose());
  expect(browserErrors).toEqual([]);
});

test("keeps a fifth share reachable and reports the room share limit", async ({
  page,
}) => {
  const browserErrors = await mountFixture(page, {
    extraSharers: ["Cy", "Dee", "Eli"],
    canShare: true,
    maxShares: 5,
    selfSharing: false,
  });
  const grid = page.getByTestId("screen-share-grid");
  await expect(grid.getByText("Dee", { exact: true })).toBeVisible();
  await expect(grid.getByText("Eli", { exact: true })).toHaveCount(0);
  await expect(page.getByTestId("screen-share-overflow")).toContainText(
    "Showing 4 of 5 shared screens",
  );
  await expect(
    page.getByTestId("screen-share-notice-limitReached"),
  ).toContainText("allows 5 shared screens");
  let calls = await page.evaluate(() => window.__shareFixture.calls);
  expect(calls).toContain("subscribe:remote-dee");
  expect(calls).not.toContain("subscribe:remote-eli");

  await page.getByRole("button", { name: "Eli" }).click();
  await expect(page.getByRole("button", { name: "Eli" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(grid.getByText("Eli", { exact: true })).toBeVisible();
  await expect(grid.getByText("Dee", { exact: true })).toHaveCount(0);
  calls = await page.evaluate(() => window.__shareFixture.calls);
  expect(calls).toContain("subscribe:remote-eli");
  // Dee's subscription was still in flight when it left the grid.
  await page.evaluate(() => window.__shareFixture.resolve("remote-dee"));
  await expect
    .poll(() => page.evaluate(() => window.__shareFixture.calls))
    .toContain("unsubscribe:remote-dee");

  await page.evaluate(() => window.__shareFixture.stop("remote-a"));
  await expect(page.getByTestId("screen-share-overflow")).toHaveCount(0);
  await expect(
    page.getByTestId("screen-share-notice-limitReached"),
  ).toHaveCount(0);
  await expect(grid.getByText("Dee", { exact: true })).toBeVisible();
  await page.evaluate(() => window.__shareFixture.dispose());
  expect(browserErrors).toEqual([]);
});

test("tells a permitted sharer when this browser cannot share a screen", async ({
  page,
}) => {
  const browserErrors = await mountFixture(
    page,
    { canShare: true, selfSharing: false },
    { withoutDisplayMedia: true },
  );
  const notice = page.getByTestId("screen-share-notice-unsupported");
  await expect(notice).toContainText("This browser cannot share a screen");
  // Remote shares remain watchable.
  await expect(
    page.getByTestId("screen-share-grid").getByText("Ada", { exact: true }),
  ).toBeVisible();
  await notice.getByRole("button", { name: "Dismiss" }).click();
  await expect(notice).toHaveCount(0);
  await page.evaluate(() => window.__shareFixture.dispose());
  expect(browserErrors).toEqual([]);
});

test("a second participant shares beside the ones already up", async ({
  page,
}) => {
  const browserErrors = await mountFixture(page, {
    canShare: true,
    maxShares: -1,
    selfSharing: false,
  });
  await page.getByTestId("screen-share-start").click();
  await expect
    .poll(() => page.evaluate(() => window.__shareFixture.calls))
    .toContain("enable");
  const calls = await page.evaluate(() => window.__shareFixture.calls);
  expect(calls).not.toContain("disable");
  await expect(
    page.getByTestId("screen-share-grid").getByText("Ada", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByTestId("screen-share-grid").getByText("You", { exact: true }),
  ).toBeVisible();
  await expect(page.getByTestId("screen-share-notice-oneScreen")).toBeVisible();
  await page.evaluate(() => window.__shareFixture.dispose());
  expect(browserErrors).toEqual([]);
});

test("stopping your share leaves everyone else's screen up", async ({
  page,
}) => {
  const browserErrors = await mountFixture(page, {
    canShare: true,
    maxShares: -1,
    selfSharing: true,
  });
  await expect(page.getByTestId("screen-share-notice-oneScreen")).toBeVisible();
  await expect(page.getByTestId("screen-share-another")).toHaveCount(0);
  await page.getByTestId("screen-share-stop").click();
  await expect
    .poll(() => page.evaluate(() => window.__shareFixture.calls))
    .toContain("disable");
  const calls = await page.evaluate(() => window.__shareFixture.calls);
  expect(calls).not.toContain("enable");
  await expect(
    page.getByTestId("screen-share-grid").getByText("You", { exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByTestId("screen-share-grid").getByText("Ada", { exact: true }),
  ).toBeVisible();
  await page.evaluate(() => window.__shareFixture.dispose());
  expect(browserErrors).toEqual([]);
});

test("a refused share does not stop screens that are already up", async ({
  page,
}) => {
  const browserErrors = await mountFixture(page, {
    canShare: true,
    maxShares: -1,
    selfSharing: false,
    enableFails: true,
  });
  await page.getByTestId("screen-share-start").click();
  await expect(page.getByTestId("screen-share-notice-rejected")).toContainText(
    "did not accept",
  );
  const calls = await page.evaluate(() => window.__shareFixture.calls);
  expect(calls).toContain("enable");
  expect(calls).not.toContain("disable");
  await expect(
    page.getByTestId("screen-share-grid").getByText("Ada", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByTestId("screen-share-grid").getByText("Bea", { exact: true }),
  ).toBeVisible();
  await page.evaluate(() => window.__shareFixture.dispose());
  expect(browserErrors).toEqual([]);
});

declare global {
  interface Window {
    __shareFixture: {
      calls: string[];
      pending: Array<{
        ids: string[];
        resolve: () => void;
        reject: () => void;
      }>;
      stop: (id: string) => void;
      leave: (id: string) => void;
      track: (id: string) => void;
      resolve: (id: string) => void;
      reject: (id: string) => void;
      dispose: () => Promise<void>;
    };
  }
}
