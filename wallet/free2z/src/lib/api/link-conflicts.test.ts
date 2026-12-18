import { describe, expect, it } from "vitest";
import { ApiError } from "./http";
import {
  isConflict,
  socialLinkConflictMessage,
  zcashLinkConflictMessage,
  ZCASH_LINK_CONFLICT_GENERIC,
} from "./link-conflicts";

describe("identity link conflicts (#256)", () => {
  it("names the one social association conflict and a resolution that exists", () => {
    const message = socialLinkConflictMessage("github");
    expect(message).toMatch(
      /GitHub account is already linked to a different free2z account/,
    );
    expect(message).toMatch(/Continue with GitHub/);
    expect(message).toMatch(/link a different GitHub account/);
    // The backend never 409s because this account already has the provider,
    // and the app offers no unlink; neither may be claimed.
    expect(message).not.toMatch(/this account already has/i);
    expect(message).not.toMatch(/unlink/i);
  });

  it("falls back to the generic Zcash conflict for an unknown body", () => {
    expect(zcashLinkConflictMessage(new ApiError(409, "x", "plain text"))).toBe(
      ZCASH_LINK_CONFLICT_GENERIC,
    );
    expect(zcashLinkConflictMessage(new ApiError(409, "x", undefined))).toBe(
      ZCASH_LINK_CONFLICT_GENERIC,
    );
  });

  it("treats only a 409 ApiError as a link conflict", () => {
    expect(isConflict(new ApiError(409, "conflict"))).toBe(true);
    expect(isConflict(new ApiError(401, "recent auth"))).toBe(false);
    expect(isConflict(new Error("409"))).toBe(false);
  });
});
