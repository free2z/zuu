import { openNetworkUrl as openUrl } from "@/lib/network";
import { ApiError } from "@/lib/api/http";
import { CheckoutLinkError } from "@/lib/api/checkout";
import { isTauri } from "@/lib/platform";
import type { CheckoutReturnMode } from "@/lib/checkout/native-return";

interface CheckoutSession {
  url: string;
}

interface StartCardCheckoutOptions {
  authenticated: boolean;
  amount: number;
  returnMode: CheckoutReturnMode;
  createCheckout: (
    amount: number,
    returnMode: CheckoutReturnMode,
  ) => Promise<CheckoutSession>;
  openCheckout: (url: string) => Promise<void>;
}

export type CardCheckoutResult = "sign-in" | "opened";

export class CheckoutOpenError extends Error {
  readonly cause: unknown;

  constructor(cause?: unknown) {
    super("The secure checkout page could not be opened.");
    this.name = "CheckoutOpenError";
    this.cause = cause;
  }
}

/**
 * free2z refuses `zuuli_mobile` with 503 whenever native return issuance is
 * gated off (`ZUULI_NATIVE_CHECKOUT_ENABLED=false`, its state in every
 * environment today) or its dedicated callback host is not yet ready. Without
 * this exactly-once fallback, shipping the native mode would take card
 * checkout on mobile from working to permanently unavailable. Falling back to
 * `web` restores today's behavior — Checkout returns to the Free2Z HTTPS page
 * instead of into the app — and the native path starts being used on its own
 * the moment the server gate flips, with no client release.
 *
 * Only 503 is retried, and only once: a 4xx is the user's problem to fix and a
 * repeat 503 (host policy or Stripe identity, which `web` shares) surfaces the
 * same "temporarily unavailable" message it does today.
 */
async function createNativeOrWebCheckout(
  amount: number,
  returnMode: CheckoutReturnMode,
  createCheckout: StartCardCheckoutOptions["createCheckout"],
): Promise<CheckoutSession> {
  if (returnMode === "web") return createCheckout(amount, "web");
  try {
    return await createCheckout(amount, returnMode);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 503) throw error;
    return createCheckout(amount, "web");
  }
}

/**
 * Keep the authentication boundary outside the protected request. Returning a
 * value instead of navigating here makes the no-request behavior easy to prove.
 */
export async function startCardCheckout({
  authenticated,
  amount,
  returnMode,
  createCheckout,
  openCheckout,
}: StartCardCheckoutOptions): Promise<CardCheckoutResult> {
  if (!authenticated) return "sign-in";
  const { url } = await createNativeOrWebCheckout(
    amount,
    returnMode,
    createCheckout,
  );
  try {
    await openCheckout(url);
  } catch (cause) {
    throw new CheckoutOpenError(cause);
  }
  return "opened";
}

/** Open validated Checkout in the OS browser for Tauri, or navigate on web. */
export async function openCardCheckout(url: string): Promise<void> {
  if (isTauri()) {
    await openUrl(url);
    return;
  }
  // A same-tab navigation is not popup-blocked after the awaited API request,
  // and Stripe returns the web client to the server-controlled currentPath.
  window.location.assign(url);
}

export interface CardCheckoutFeedback {
  title: string;
  description: string;
  signIn: boolean;
}

/** Map technical failure classes to short, distinct recovery instructions. */
export function cardCheckoutFeedback(error: unknown): CardCheckoutFeedback {
  if (
    error instanceof ApiError &&
    (error.status === 401 || error.status === 403)
  ) {
    return {
      title: "Log in again",
      description: "Your session expired. Log in, then retry your purchase.",
      signIn: true,
    };
  }
  if (
    error instanceof ApiError &&
    (error.status === 400 || error.status === 422)
  ) {
    return {
      title: "Check the amount",
      description: "Choose a valid amount, then try again.",
      signIn: false,
    };
  }
  if (error instanceof ApiError && error.status === 409) {
    return {
      title: "Keep the original purchase",
      description:
        "The original checkout needs review. Retry its receipt check or contact support before another purchase.",
      signIn: false,
    };
  }
  if (error instanceof ApiError && error.status === 429) {
    return {
      title: "Too many attempts",
      description: "Wait a moment before trying checkout again.",
      signIn: false,
    };
  }
  if (error instanceof ApiError && error.status >= 500) {
    return {
      title: "Checkout unavailable",
      description:
        "The payment service is temporarily unavailable. Try again shortly.",
      signIn: false,
    };
  }
  if (error instanceof CheckoutLinkError) {
    const blocked = error.reason === "untrusted-host";
    return {
      title: blocked ? "Checkout link blocked" : "Checkout unavailable",
      description: blocked
        ? "The payment link was not an approved Stripe Checkout address."
        : "The payment service returned an invalid checkout link. Try again shortly.",
      signIn: false,
    };
  }
  if (error instanceof CheckoutOpenError) {
    return {
      title: "Couldn't open checkout",
      description: "Allow ZUULI to open external links, then try again.",
      signIn: false,
    };
  }
  if (error instanceof TypeError) {
    return {
      title: "Can't reach checkout",
      description: "Check your connection, then try again.",
      signIn: false,
    };
  }
  return {
    title: "Checkout failed",
    description: "Try again. If this keeps happening, contact support.",
    signIn: false,
  };
}
