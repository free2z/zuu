// What a 409 from an identity *association* actually means, and what the
// person can do about it (#256).
//
// Both association endpoints are dual-mode (anonymous = log in, knox token
// attached = link to this account) and both answer 409 for a conflict. The
// earlier copy here folded every 409 into one "either … or … — unlink it there
// first" sentence. That named a conflict the social endpoint never returns,
// and offered an unlink path that does not exist for Zcash. The messages below
// say which conflict happened and offer only resolutions that work today.
import { ApiError } from "./http";
import type { SocialProvider } from "./types";

const PROVIDER_NAME: Record<SocialProvider, string> = {
  x: "X",
  google: "Google",
  github: "GitHub",
};

/**
 * `POST /api/auth/social/{provider}/` with a knox token answers 409 on exactly
 * one branch: the provider identity already belongs to a DIFFERENT free2z
 * account (`SocialLoginView`, `dj.apps.social.views`). Another identity of the
 * same provider on THIS account is not a conflict (accounts may hold several),
 * and re-linking one this account already owns succeeds.
 */
export function socialLinkConflictMessage(provider: SocialProvider): string {
  const name = PROVIDER_NAME[provider];
  return `That ${name} account is already linked to a different free2z account, so it can't be added to this one. Continue with ${name} from the login screen to use that account, or link a different ${name} account here.`;
}

// `ZcashIdentityConflict` details raised by `_provision_identity_and_token`
// (`dj.apps.zauth.views`). They are the only machine-distinguishable signal the
// 409 carries today; anything else falls back to the generic message.
const ZCASH_ADDRESS_LINKED_ELSEWHERE =
  "This Zcash address is linked to another account.";
const ZCASH_ACCOUNT_HAS_OTHER_KEY =
  "This account already has a Zcash identity.";

export const ZCASH_LINK_CONFLICT_GENERIC =
  "That Zcash key can't be linked: it's linked to a different free2z account, or this account already has a different Zcash key. Sign in with that key to reach the account that owns it, or sign with the key this account already uses.";

/**
 * Map a 409 from `POST /api/auth/zcash/login/` (authenticated = associate) to
 * the conflict that occurred. There is no self-service Zcash unlink route
 * (removal is an admin ownership event), so neither message offers one.
 */
export function zcashLinkConflictMessage(error: ApiError): string {
  const detail =
    error.body && typeof error.body === "object"
      ? (error.body as Record<string, unknown>).detail
      : undefined;
  if (detail === ZCASH_ADDRESS_LINKED_ELSEWHERE) {
    return "That Zcash key is already linked to a different free2z account, so it can't be added to this one. Sign in with that key to use that account, or sign with a different key here.";
  }
  if (detail === ZCASH_ACCOUNT_HAS_OTHER_KEY) {
    return "This account already has a different Zcash key linked, and an account holds one Zcash key. Keep signing in with the linked key; replacing it isn't available from the app.";
  }
  return ZCASH_LINK_CONFLICT_GENERIC;
}

export function isConflict(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status === 409;
}
