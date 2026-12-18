/**
 * The broadcaster's own 2Z usage for the live session (#1418).
 *
 * `GET /api/dyte/<username>/broadcast-usage` is owner-only and reports the
 * PLATFORM_FEE settled so far for the CURRENT provider session as an exact
 * decimal string (#1743). Fees settle when each viewer leaves, so the number
 * only moves on departures and is always partial (`complete: false`) while the
 * broadcast runs. That is why one slow, single-flight poll is enough: a faster
 * one could not show anything sooner than the webhook that settles it.
 *
 * Nothing here turns 2Z into a float. The amount stays the server's decimal
 * text, validated, and is formatted as text by `formatTuzisExact`.
 */
import { createAbortSignalWithTimeout } from "../abort-signal.js";

/** One host tab per creator (the broadcaster seat), so this is one request per 30 s. */
export const BROADCAST_USAGE_POLL_MS = 30_000;
const REQUEST_TIMEOUT_MS = 12_000;
const MAX_BACKOFF_MS = 120_000;

/** A non-negative decimal with milli-2Z precision, as `HostUsage.amount_2z` sends it. */
const AMOUNT = /^\d{1,14}(?:\.\d{1,3})?$/;

export type BroadcastUsage =
  | { status: "available"; amount: string; asOf: string }
  | { status: "unavailable" };

export type BroadcastUsageView = {
  usage: BroadcastUsage | null;
  /** The last refresh failed; `usage` is the last good value, if any. */
  error: boolean;
};

/**
 * Validate a `HostUsage` payload. Anything malformed is `null` (shown as a
 * failed refresh), never a guessed number.
 */
export function parseBroadcastUsage(payload: unknown): BroadcastUsage | null {
  if (!payload || typeof payload !== "object") return null;
  const body = payload as Record<string, unknown>;
  if (body.status === "unavailable") return { status: "unavailable" };
  if (body.status !== "available") return null;
  const amount = body.amount_2z;
  const asOf = body.as_of;
  if (typeof amount !== "string" || !AMOUNT.test(amount)) return null;
  if (typeof asOf !== "string" || Number.isNaN(Date.parse(asOf))) return null;
  return { status: "available", amount, asOf };
}

/**
 * The broadcast fee rate for `viewers` concurrent viewer sessions, in 2Z per
 * minute, as exact decimal text: 1 2Z per 2 minutes per viewer session
 * (`calculate_platform_fee`), so n viewers burn n/2 2Z a minute. Integer
 * arithmetic only. Returns null when there is nobody to charge for.
 */
export function broadcastRatePerMinute(viewers: number): string | null {
  if (!Number.isSafeInteger(viewers) || viewers <= 0) return null;
  const whole = Math.floor(viewers / 2);
  return viewers % 2 ? `${whole}.5` : String(whole);
}

type Visibility = Pick<
  EventTarget,
  "addEventListener" | "removeEventListener"
> & {
  hidden?: boolean;
};

/**
 * Single-flight poll loop. Skips while the tab is hidden and refreshes as soon
 * as it is visible again; backs off on failure; `stop()` aborts the request in
 * flight and drops its late result.
 */
export function pollBroadcastUsage(
  request: (signal: AbortSignal) => Promise<unknown>,
  onChange: (view: BroadcastUsageView) => void,
  visibility: Visibility | null = typeof document === "undefined"
    ? null
    : document,
) {
  let stopped = false;
  let busy = false;
  let failures = 0;
  let usage: BroadcastUsage | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const abort = new AbortController();

  function schedule() {
    clearTimeout(timer);
    if (stopped) return;
    const delay = failures
      ? Math.min(MAX_BACKOFF_MS, BROADCAST_USAGE_POLL_MS * 2 ** (failures - 1))
      : BROADCAST_USAGE_POLL_MS;
    timer = setTimeout(() => void refresh(), delay);
  }

  async function refresh() {
    if (stopped || busy) return;
    // A hidden tab neither needs nor gets a request; becoming visible refreshes.
    if (visibility?.hidden) return schedule();
    busy = true;
    clearTimeout(timer);
    const deadline = createAbortSignalWithTimeout(
      abort.signal,
      REQUEST_TIMEOUT_MS,
    );
    try {
      const parsed = parseBroadcastUsage(await request(deadline.signal));
      if (stopped) return;
      if (!parsed) throw new Error("Malformed broadcast usage");
      failures = 0;
      usage = parsed;
      onChange({ usage, error: false });
    } catch {
      if (stopped) return;
      failures++;
      onChange({ usage, error: true });
    } finally {
      deadline.cleanup();
      busy = false;
      schedule();
    }
  }

  const onVisible = () => {
    if (!visibility?.hidden) void refresh();
  };
  visibility?.addEventListener("visibilitychange", onVisible);
  onChange({ usage, error: false });
  void refresh();

  return {
    refresh,
    stop() {
      stopped = true;
      abort.abort();
      clearTimeout(timer);
      visibility?.removeEventListener("visibilitychange", onVisible);
    },
  };
}
