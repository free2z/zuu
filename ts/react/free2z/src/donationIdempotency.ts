// Per-donation `Idempotency-Key` for the classic (React) 2Z panel.
//
// One key is one donation. The key is kept until the server has answered for
// it, so pressing the button again after a lost answer sends the same request
// and the server replays it instead of moving the 2Z again. It lives outside
// the component because closing the dialog must not forget it.

import { mintKey } from "./subscribeIdempotency";

export type Donation = {
  payer: string;
  recipient: string;
  amount: number;
  anon: boolean;
};

const unresolved = new Map<string, string>();

function identity({ payer, recipient, amount, anon }: Donation): string {
  return JSON.stringify([payer, recipient, amount, anon]);
}

/** The key for this exact donation: the unresolved one, or a new one. */
export function donationKey(donation: Donation): string {
  const name = identity(donation);
  const key = unresolved.get(name) ?? mintKey();
  unresolved.set(name, key);
  return key;
}

/** The server answered for this donation, so the next one is a new one. */
export function resolveDonation(donation: Donation): void {
  unresolved.delete(identity(donation));
}
