import type { Page } from "@playwright/test";

// Margin for the page clock's own advance between reading it and pausing it:
// two CDP round trips, during which the installed clock keeps following real
// time. Jumping this far ahead is indistinguishable from a slow runner.
export const PAGE_CLOCK_PAUSE_MARGIN_MS = 1_000;

/**
 * Pause an installed Playwright clock at the page's own current time.
 *
 * `page.clock.pauseAt(new Date())` reads the test process's wall clock, not
 * the page's. The page clock follows `performance.now()` from its own anchor,
 * and the two can disagree by milliseconds in either direction. When the page
 * was ahead, `pauseAt` threw "Cannot fast-forward to the past" and the test
 * failed before it exercised anything (billing QR budget case, 5 of ~1,400 CI
 * browser shard jobs between 2026-11-29 and 2026-12-14). Anchoring on the page
 * clock removes the cross-process comparison; the margin only covers the page
 * clock's own advance while this call is in flight.
 */
export async function pausePageClockNow(page: Page): Promise<number> {
  const pageNow = await page.evaluate(() => Date.now());
  const pausedAt = pageNow + PAGE_CLOCK_PAUSE_MARGIN_MS;
  await page.clock.pauseAt(pausedAt);
  return pausedAt;
}
