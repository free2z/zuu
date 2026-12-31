// Per-donation `Idempotency-Key` for the classic (React) 2Z panel.
//
// One key is one donation. The key is kept until the server has answered for
// it, so pressing the button again after a lost answer, a reload included,
// sends the same request and the server replays it instead of moving the 2Z
// again.
//
// The storage name is the Svelte app's (`donationStorageKey` in
// subscribe-idempotency.js). Both bundles are served from one origin, and a
// donor who meets one after the other is still making one donation.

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

// Covers a browser that blocks storage: the key then lives as long as the page.
const memory = new Map<string, string>();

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

/** The key for this exact donation: the unresolved one, or a new one. */
export function donationKey(donation: Donation): string {
  const name = slot(donation);
  let key: string | null | undefined;
  try {
    key = localStorage.getItem(name);
  } catch {
    // Storage is blocked.
  }
  if (!key || !UUID_V4.test(key)) key = memory.get(name) ?? mintKey();
  memory.set(name, key);
  try {
    localStorage.setItem(name, key);
  } catch {
    // Storage is blocked or full.
  }
  return key;
}

/**
 * The server answered for `key`, so the next equal donation is a new one. A
 * newer key in the same slot belongs to a donation still unanswered and stays.
 */
export function resolveDonation(donation: Donation, key: string): void {
  const name = slot(donation);
  if (memory.get(name) === key) memory.delete(name);
  try {
    if (localStorage.getItem(name) === key) localStorage.removeItem(name);
  } catch {
    // Storage is blocked.
  }
}
