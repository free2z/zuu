import { isDonationIdempotencyKey } from "@/lib/api/donation";

/**
 * The retry key of a 2Z tip: one key is one tip.
 *
 * The key is kept until the server has answered for it, so tapping again after
 * a lost answer, a restart of the app included, sends the same request and the
 * server replays it instead of charging again. A key stands for its tip for one
 * day after it was last sent; the same tip sent later is a new one.
 */
export interface TuziTip {
  payer: string;
  recipient: string;
  amount: number;
}

export const TUZI_TIP_KEY_LIFE_MS = 24 * 60 * 60 * 1000;
const STORAGE_PREFIX = "free2z.pending-tuzi-tip.v1:";

interface Held {
  key: string;
  offered: number;
}

// Covers a webview without storage: the key then lives as long as the page.
const memory = new Map<string, Held>();

function slot({ payer, recipient, amount }: TuziTip): string {
  return `${STORAGE_PREFIX}${encodeURIComponent(
    JSON.stringify([payer, recipient, amount]),
  )}`;
}

function read(name: string): Held | undefined {
  try {
    const held = JSON.parse(
      localStorage.getItem(name) ?? "null",
    ) as Held | null;
    if (held && isDonationIdempotencyKey(held.key) && held.offered > 0) {
      return held;
    }
  } catch {
    // Storage is unavailable, or the entry is not ours.
  }
  return memory.get(name);
}

/** The key for this exact tip: the unresolved one, or a new one. */
export function tuziTipKey(tip: TuziTip, now = Date.now()): string {
  const name = slot(tip);
  let held = read(name);
  if (!held || now - held.offered > TUZI_TIP_KEY_LIFE_MS) {
    held = { key: crypto.randomUUID(), offered: now };
  }
  // Never move the record back: the clock may be the one that is wrong.
  held = { key: held.key, offered: Math.max(held.offered, now) };
  memory.set(name, held);
  try {
    localStorage.setItem(name, JSON.stringify(held));
  } catch {
    // Storage is unavailable or full.
  }
  return held.key;
}

/**
 * The server answered for `key`, so the next equal tip is a new one. A newer
 * key in the same slot belongs to a tip still unanswered and stays.
 */
export function resolveTuziTip(tip: TuziTip, key: string): void {
  const name = slot(tip);
  if (read(name)?.key !== key) return;
  memory.delete(name);
  try {
    localStorage.removeItem(name);
  } catch {
    // Storage is unavailable.
  }
}
