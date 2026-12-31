/**
 * Turning two-factor authentication off: `DELETE /api/otp/disable/`.
 *
 * The server wants a current authenticator code or the account password in the
 * JSON body. This module builds that request and words a refusal;
 * `SecuritySettings.svelte` owns the dialog.
 *
 * Pure, with relative imports, so the node suite can drive it with the real
 * catalogs. The component passes `$t` and the locale in.
 */

import { retryAfterSeconds } from "./api/retry-after.ts";

/** What the person proves the account with. */
export type MfaProof = "code" | "password";

export type MfaTranslate = (
  key: string,
  fallback: string,
  params?: Record<string, string | number>,
) => string;

/** Authenticator apps show "123 456"; the server compares six digits. */
export function codeDigits(value: string): string {
  return value.replace(/\D/g, "");
}

export function mfaProofComplete(proof: MfaProof, value: string): boolean {
  return proof === "code" ? /^\d{6}$/.test(value) : value.length > 0;
}

/**
 * The request for one proof. The password is sent exactly as typed: spaces at
 * either end are part of it.
 */
export function mfaDisableRequest(proof: MfaProof, value: string) {
  return {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(
      proof === "code" ? { token: value } : { password: value },
    ),
  };
}

/** "5 minutes", "1 second", in the reader's language. */
function duration(seconds: number, locale: string): string {
  const minutes = seconds >= 60;
  return new Intl.NumberFormat(locale, {
    style: "unit",
    unit: minutes ? "minute" : "second",
    unitDisplay: "long",
  }).format(minutes ? Math.ceil(seconds / 60) : seconds);
}

/**
 * The sentence for a refused request. An attempt limit says how long to wait;
 * anything else is the server's own reason, when it gave one.
 */
export function describeMfaDisableFailure(
  failure: { status: number; message: string; retryAfter?: string | null },
  t: MfaTranslate,
  locale: string,
): string {
  if (failure.status === 429) {
    const seconds = retryAfterSeconds(failure.retryAfter);
    return seconds === null
      ? t(
          "settings.security.errors.tooManyAttemptsNoWait",
          "Too many attempts. Wait a few minutes and try again.",
        )
      : t(
          "settings.security.errors.tooManyAttempts",
          "Too many attempts. Wait {duration} and try again.",
          { duration: duration(seconds, locale) },
        );
  }
  return (
    failure.message ||
    t("settings.security.errors.disableMfa", "Failed to disable MFA.")
  );
}
