import { expect, test } from "@playwright/test";

for (const initialViewMode of ["ACTIVE_GRID", "MANUAL"]) {
  test(`renders SDK-managed screenshares through ${initialViewMode} lifecycle without owning subscriptions`, async ({
    page,
  }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto("/");
    await page.evaluate(async (initialViewMode) => {
      const target = document.createElement("div");
      document.body.append(target);
      const runtimeUrl = "/tests/browser/svelte-runtime.ts";
      const fixtureUrl =
        "/tests/browser/concurrent-screen-shares-fixture.svelte";
      const [{ mount }, { default: Fixture }] = await Promise.all([
        import(runtimeUrl),
        import(fixtureUrl),
      ]);
      (window as any).__mountedShares = mount(Fixture, {
        target,
        props: { initialViewMode },
      });
    }, initialViewMode);
    await expect(page.getByTestId("share-fixture-ready")).toHaveAttribute(
      "data-ready",
      "true",
    );
    const grid = page.getByTestId("screen-share-grid");
    for (const name of ["Ada", "Bea", "You"])
      await expect(grid.getByText(name, { exact: true })).toBeVisible();
    const before = await page.evaluate(() =>
      window.__shareFixture.subscriptionState(),
    );
    await page.getByRole("button", { name: "Bea", exact: true }).click();
    await expect(
      page.getByRole("button", { name: "Bea", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");
    await page.evaluate(() => window.__shareFixture.stop("remote-a"));
    await expect(grid.getByText("Ada", { exact: true })).toHaveCount(0);
    await page.evaluate(() => {
      window.__shareFixture.replace("remote-b");
      window.__shareFixture.reconnect();
    });
    await expect(grid.getByText("Replacement", { exact: true })).toBeVisible();
    await page.evaluate(() => window.__shareFixture.stop("remote-b"));
    await expect(grid.getByText("Replacement", { exact: true })).toHaveCount(0);
    await page.evaluate(() => window.__shareFixture.mode("ACTIVE_GRID"));
    await page.evaluate(() => window.__shareFixture.mode("MANUAL"));
    expect(
      await page.evaluate(() => window.__shareFixture.subscriptionState()),
    ).toBe(before);
    await page.evaluate(() => window.__shareFixture.dispose());
    expect(await page.evaluate(() => window.__shareFixture.calls)).toEqual([]);
    expect(
      await page.evaluate(() => window.__shareFixture.listenerCount()),
    ).toBe(0);
    expect(errors).toEqual([]);
  });
}

declare global {
  interface Window {
    __shareFixture: {
      calls: string[];
      mode: (mode: string) => void;
      stop: (id: string) => void;
      replace: (id: string) => void;
      reconnect: () => void;
      subscriptionState: () => string;
      listenerCount: () => number;
      dispose: () => Promise<void>;
    };
  }
}
