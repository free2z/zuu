import { beforeEach, describe, expect, it, vi } from "vitest";

// The server contract (free2z/zuu#369): `POST /api/token/password/` issues a
// Knox token only after the password AND, for a 2FA account, the TOTP code
// are verified in one request. Until then it answers 401 `otp_required`.
vi.mock("./http", async (importOriginal) => {
  const original = await importOriginal<typeof import("./http")>();
  return { ...original, request: vi.fn(), passwordTokenLogin: vi.fn() };
});
vi.mock("../platform", async (importOriginal) => {
  const original = await importOriginal<typeof import("../platform")>();
  return { ...original, useMock: () => false };
});

import { auth } from "./free2z";
import { ApiError, passwordTokenLogin, request } from "./http";

const loginMock = vi.mocked(passwordTokenLogin);
const requestMock = vi.mocked(request);

function refusal(status: number, code: string) {
  return new ApiError(status, "refused", { code, detail: "refused" });
}

describe("password sign-in", () => {
  beforeEach(() => {
    loginMock.mockReset();
    requestMock.mockReset();
    requestMock.mockResolvedValue({ username: "alice", tuzis: "0" });
  });

  it("completes for an account without 2FA and never calls a status probe", async () => {
    loginMock.mockResolvedValue({ token: "knox-1", expiry: null });
    const result = await auth.login("alice", "pw");
    expect(loginMock).toHaveBeenCalledWith("alice", "pw");
    expect(result.status).toBe("complete");
    if (result.status === "complete") expect(result.session.token).toBe("knox-1");
    expect(requestMock).toHaveBeenCalledTimes(1);
    expect(requestMock.mock.calls[0][0]).toBe("/api/auth/user/");
  });

  it("maps the server's otp_required refusal to the code step", async () => {
    loginMock.mockRejectedValue(refusal(401, "otp_required"));
    await expect(auth.login("alice", "pw")).resolves.toEqual({
      status: "otp_required",
      username: "alice",
    });
    expect(requestMock).not.toHaveBeenCalled();
  });

  it("reports a wrong password as a sign-in failure, not an expired session", async () => {
    loginMock.mockRejectedValue(refusal(401, "invalid_credentials"));
    const error = await auth.login("alice", "nope").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(Error);
    expect(error).not.toBeInstanceOf(ApiError);
  });

  it("sends the code in the same password request to finish 2FA", async () => {
    loginMock.mockResolvedValue({ token: "knox-2", expiry: null });
    const session = await auth.completeOtp("alice", "pw", "123456");
    expect(loginMock).toHaveBeenCalledWith("alice", "pw", "123456");
    expect(session.token).toBe("knox-2");
  });

  it("turns a wrong code into a retryable message and keeps rate limits as 429s", async () => {
    loginMock.mockRejectedValueOnce(refusal(400, "invalid_otp"));
    await expect(auth.completeOtp("alice", "pw", "000000")).rejects.toThrow(
      /didn't match/,
    );
    loginMock.mockRejectedValueOnce(refusal(429, "otp_attempts_exhausted"));
    const limited = await auth
      .completeOtp("alice", "pw", "000000")
      .catch((e: unknown) => e);
    expect(limited).toBeInstanceOf(ApiError);
    expect((limited as ApiError).status).toBe(429);
  });
});
