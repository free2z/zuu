import { expect, test } from "@playwright/test";

test("wallet section nav stays inside a 10-inch tablet content column", async ({
  page,
}) => {
  await page.setViewportSize({ width: 800, height: 1280 });
  await page.goto("/wallet/send");
  const nav = page.getByRole("navigation", { name: "Wallet sections" });
  await expect(nav).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Send", exact: true }),
  ).toBeVisible();

  const geometry = await page
    .locator("[data-scroll-area-viewport]")
    .evaluate((viewport) => {
      const nav = document.querySelector<HTMLElement>(
        "[aria-label='Wallet sections']",
      );
      const navBox = nav?.getBoundingClientRect();
      return {
        viewportScroll: viewport.scrollWidth,
        viewportClient: viewport.clientWidth,
        navRight: navBox ? Math.round(navBox.right) : null,
        innerWidth: window.innerWidth,
      };
    });

  expect(geometry.navRight).not.toBeNull();
  expect(geometry.navRight!).toBeLessThanOrEqual(geometry.innerWidth);
  expect(geometry.viewportScroll).toBeLessThanOrEqual(
    geometry.viewportClient + 1,
  );
});
