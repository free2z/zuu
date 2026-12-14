// ZUULI's account client must carry linked-identity state only as the backend
// reports it (#256): hydrated from GET /api/auth/user/ on every read, never
// synthesized from a link the client just attempted.
import { beforeEach, expect, it, vi } from "vitest";

vi.mock("./http", async (importOriginal) => {
  const original = await importOriginal<typeof import("./http")>();
  return { ...original, request: vi.fn() };
});
vi.mock("../platform", () => ({ useMock: () => false, isTauri: () => false }));

import { auth } from "./free2z";
import { ApiError, request } from "./http";

const requestMock = vi.mocked(request);

const account = (overrides: Record<string, unknown> = {}) => ({
  username: "owner",
  full_name: "Owner",
  tuzis: "0",
  zcash_identity_linked: true,
  social_identities: ["github", "not-a-provider"],
  ...overrides,
});

beforeEach(() => {
  requestMock.mockReset();
});

it("auth.me hydrates authoritative link state and drops unknown providers", async () => {
  requestMock.mockResolvedValue(account());

  const user = await auth.me();
  expect(user.zcash_identity_linked).toBe(true);
  expect(user.social_identities).toEqual(["github"]);
});

it("an account response without valid link fields stays unknown, not unlinked", async () => {
  requestMock.mockResolvedValue(
    account({ zcash_identity_linked: "yes", social_identities: undefined }),
  );

  const user = await auth.me();
  expect(user.zcash_identity_linked).toBeUndefined();
  expect(user.social_identities).toBeUndefined();
});

it("Zcash association returns the re-read account, not the submitted key", async () => {
  requestMock.mockImplementation(async (path: string) =>
    path.includes("zcash/login")
      ? {}
      : account({ zcash_identity_linked: false }),
  );

  const user = await auth.zcashAssociate({
    address: "t1submitted",
    challenge: "challenge",
    signature: "signature",
  });
  expect(user.zcash_identity_linked).toBe(false);
  expect(requestMock).toHaveBeenCalledTimes(2);
  expect(JSON.stringify(user)).not.toContain("t1submitted");
});

it.each([
  [
    "This Zcash address is linked to another account.",
    /already linked to a different free2z account/,
  ],
  [
    "This account already has a Zcash identity.",
    /already has a different Zcash key linked/,
  ],
  [
    undefined,
    /linked to a different free2z account, or this account already has/,
  ],
])(
  "a Zcash 409 (%j) names the actual conflict and offers no unlink",
  async (detail, message) => {
    requestMock.mockRejectedValue(
      new ApiError(409, "conflict", detail ? { detail } : "conflict"),
    );

    const error = await auth
      .zcashAssociate({ address: "t1conflict", challenge: "c", signature: "s" })
      .then(
        () => null,
        (e: unknown) => e as Error,
      );
    expect(error?.message).toMatch(message);
    expect(error?.message).not.toMatch(/unlink/i);
    expect(requestMock).toHaveBeenCalledTimes(1);
  },
);
