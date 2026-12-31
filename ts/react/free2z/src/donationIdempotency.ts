// Per-donation `Idempotency-Key` for the classic (React) 2Z panel.
//
// One key is one donation. The key is kept until the server has answered for
// it, so pressing the button again after a lost answer, a reload included,
// sends the same request and the server replays it instead of moving the 2Z
// again.
//
// A key stands for its donation for one day; the same gift sent later is a new
// one.
//
// The storage names are the Svelte app's (`donationStorageKey` and
// `donationSinceName` in subscribe-idempotency.js). Both bundles are served
// from one origin, and a donor who meets one after the other is still making
// one donation.

import { mintKey } from "./subscribeIdempotency";

const STORAGE_PREFIX = "f2z:donation-idempotency:";
const UUID_V4 =
  /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export type Donation = {
  payer: string;
  recipient: string;
  amount: number;
  anon: boolean;
};

export const DONATION_KEY_LIFE_MS = 24 * 60 * 60 * 1000;

type Held = { key: string; since: number };

// Covers a browser that blocks storage: the key then lives as long as the page.
const memory = new Map<string, Held>();

function slot({ payer, recipient, amount, anon }: Donation): string {
  return `${STORAGE_PREFIX}${encodeURIComponent(
    JSON.stringify({
      actor: payer,
      creator: recipient,
      amount: String(amount),
      anonymous: anon,
      intent: "donation",
    })
  )}`;
}

/** The stored key and when it was first offered; one without a date is new. */
function read(name: string, now: number): Held | undefined {
  try {
    const key = localStorage.getItem(name);
    if (key && UUID_V4.test(key)) {
      const [stamped, at] = (localStorage.getItem(`${name}:since`) ?? "").split(
        " "
      );
      const since = Number(at);
      const dated = stamped === key && since > 0 && since <= now;
      return { key, since: dated ? since : now };
    }
  } catch {
    // Storage is blocked.
  }
  return memory.get(name);
}

/** The key for this exact donation: the unresolved one, or a new one. */
export function donationKey(donation: Donation, now = Date.now()): string {
  const name = slot(donation);
  let held = read(name, now);
  if (!held || now - held.since > DONATION_KEY_LIFE_MS) {
    held = { key: mintKey(), since: now };
  }
  memory.set(name, held);
  try {
    localStorage.setItem(name, held.key);
    localStorage.setItem(`${name}:since`, `${held.key} ${held.since}`);
  } catch {
    // Storage is blocked or full.
  }
  return held.key;
}

/**
 * The server answered for `key`, so the next equal donation is a new one. A
 * newer key in the same slot belongs to a donation still unanswered and stays.
 */
export function resolveDonation(donation: Donation, key: string): void {
  const name = slot(donation);
  if (memory.get(name)?.key === key) memory.delete(name);
  try {
    if (localStorage.getItem(name) !== key) return;
    localStorage.removeItem(name);
    localStorage.removeItem(`${name}:since`);
  } catch {
    // Storage is blocked.
  }
}
