// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const tip = { payer: "fan", recipient: "alice", amount: 100 };

async function restart() {
  vi.resetModules();
  return import("./tuzi-tip-key");
}

beforeEach(() => localStorage.clear());
afterEach(() => vi.restoreAllMocks());

it("keeps an unanswered tip's key across a restart of the app", async () => {
  const key = (await restart()).tuziTipKey(tip);
  const later = await restart();
  expect(later.tuziTipKey(tip)).toBe(key);
  expect(later.tuziTipKey({ ...tip, amount: 101 })).not.toBe(key);
  expect(later.tuziTipKey({ ...tip, payer: "other" })).not.toBe(key);
  later.resolveTuziTip(tip, key);
  const next = (await restart()).tuziTipKey(tip);
  expect(next).not.toBe(key);
  // A late answer for the first tip leaves the next one's key alone.
  later.resolveTuziTip(tip, key);
  expect((await restart()).tuziTipKey(tip)).toBe(next);
});

it("lets a key stand for its tip for one day after it was last sent", async () => {
  const start = 1_800_000_000_000;
  const { TUZI_TIP_KEY_LIFE_MS: day, tuziTipKey } = await restart();
  const key = tuziTipKey(tip, start);
  expect(tuziTipKey(tip, start + day - 1)).toBe(key);
  const later = await restart();
  expect(later.tuziTipKey(tip, start + day + 60_000)).toBe(key);
  // A clock set back and corrected does not end it.
  expect(later.tuziTipKey(tip, start - 3 * day)).toBe(key);
  expect(later.tuziTipKey(tip, start + day + 120_000)).toBe(key);
  expect(later.tuziTipKey(tip, start + 2 * day + 120_001)).not.toBe(key);
});

it("still keeps the key while the page lives when storage is unavailable", async () => {
  for (const method of ["getItem", "setItem", "removeItem"] as const) {
    vi.spyOn(Storage.prototype, method).mockImplementation(() => {
      throw new Error("blocked");
    });
  }
  const { resolveTuziTip, tuziTipKey } = await restart();
  const key = tuziTipKey(tip);
  expect(tuziTipKey(tip)).toBe(key);
  resolveTuziTip(tip, key);
  expect(tuziTipKey(tip)).not.toBe(key);
});
