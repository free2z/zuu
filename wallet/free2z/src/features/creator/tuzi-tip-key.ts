/**
 * The retry key of a 2Z tip: one key is one tip.
 *
 * The key is kept until the server has answered for it, so tapping again after
 * a lost answer sends the same request and the server replays it instead of
 * charging again. It lives outside the component because leaving the page must
 * not forget it.
 */
export interface TuziTip {
  payer: string;
  recipient: string;
  amount: number;
}

const unresolved = new Map<string, string>();

function identity({ payer, recipient, amount }: TuziTip): string {
  return JSON.stringify([payer, recipient, amount]);
}

/** The key for this exact tip: the unresolved one, or a new one. */
export function tuziTipKey(tip: TuziTip): string {
  const name = identity(tip);
  const key = unresolved.get(name) ?? crypto.randomUUID();
  unresolved.set(name, key);
  return key;
}

/** The server answered for this tip, so the next one is a new one. */
export function resolveTuziTip(tip: TuziTip): void {
  unresolved.delete(identity(tip));
}
