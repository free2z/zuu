import { expect, test } from "@playwright/test";

import { PAGE_CLOCK_PAUSE_MARGIN_MS, pausePageClockNow } from "./page-clock";

// The page clock and the test process's clock are separate. These cases set
// the page clock deliberately ahead of the test process, which is the order
// that made `pauseAt(new Date())` throw intermittently in CI.
const PAGE_AHEAD_MS = 250;

test("negative control: pausing at the test process's time fails when the page clock is ahead", async ({
  page,
}) => {
  await page.setContent("<p>clock</p>");
  await page.clock.install({ time: Date.now() + PAGE_AHEAD_MS });
  await expect(page.clock.pauseAt(new Date())).rejects.toThrow(
    "Cannot fast-forward to the past",
  );
});

test("pausing at the page's own time holds timers when the page clock is ahead", async ({
  page,
}) => {
  await page.setContent("<p>clock</p>");
  await page.clock.install({ time: Date.now() + PAGE_AHEAD_MS });
  const before = await page.evaluate(() => Date.now());
  const pausedAt = await pausePageClockNow(page);
  expect(pausedAt).toBeGreaterThanOrEqual(before + PAGE_CLOCK_PAUSE_MARGIN_MS);
  await page.evaluate(() => {
    (window as any).pausedTimerFired = false;
    setTimeout(() => ((window as any).pausedTimerFired = true), 10);
  });
  // A real-time interval much longer than the timer: a paused clock fires
  // nothing and keeps its time until the test advances it.
  await new Promise((resolve) => setTimeout(resolve, 200));
  expect(await page.evaluate(() => (window as any).pausedTimerFired)).toBe(
    false,
  );
  expect(await page.evaluate(() => Date.now())).toBe(pausedAt);
  await page.clock.runFor(10);
  expect(await page.evaluate(() => (window as any).pausedTimerFired)).toBe(
    true,
  );
});
