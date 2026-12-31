import { isDonationIdempotencyKey } from "@/lib/api/donation";

/**
 * The retry key of a 2Z tip: one key is one tip.
 *
 * The key is kept until the server has answered for it, so tapping again after
 * a lost answer, a restart of the app included, sends the same request and the
 * server replays it instead of charging again.
 */
export interface TuziTip {
  payer: string;
  recipient: string;
  amount: number;
}

const STORAGE_PREFIX = "free2z.pending-tuzi-tip.v1:";
// Covers a webview without storage: the key then lives as long as the page.
const memory = new Map<string, string>();

function slot({ payer, recipient, amount }: TuziTip): string {
  return `${STORAGE_PREFIX}${encodeURIComponent(
    JSON.stringify([payer, recipient, amount]),
  )}`;
}

/** The key for this exact tip: the unresolved one, or a new one. */
export function tuziTipKey(tip: TuziTip): string {
  const name = slot(tip);
  let key: string | null | undefined;
  try {
    key = localStorage.getItem(name);
  } catch {
    // Storage is unavailable.
  }
  if (!key || !isDonationIdempotencyKey(key)) {
    key = memory.get(name) ?? crypto.randomUUID();
  }
  memory.set(name, key);
  try {
    localStorage.setItem(name, key);
  } catch {
    // Storage is unavailable or full.
  }
  return key;
}

/**
 * The server answered for `key`, so the next equal tip is a new one. A newer
 * key in the same slot belongs to a tip still unanswered and stays.
 */
export function resolveTuziTip(tip: TuziTip, key: string): void {
  const name = slot(tip);
  if (memory.get(name) === key) memory.delete(name);
  try {
    if (localStorage.getItem(name) === key) localStorage.removeItem(name);
  } catch {
    // Storage is unavailable.
  }
}
