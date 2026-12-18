// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { auth } from "@/lib/api/free2z";
import { ApiError, getToken, setToken } from "@/lib/api/http";
import type { AuthUser } from "@/lib/api/types";
import { useSession } from "./session";

const owner: AuthUser = {
  username: "owner",
  tuzis: 1,
  zcash_identity_linked: false,
  social_identities: [],
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

afterEach(() => {
  vi.restoreAllMocks();
  setToken(null);
  useSession.setState({ user: null, tuzis: 0, loading: true });
});

describe("authoritative account refresh (#256)", () => {
  it("publishes the re-read link state for the session that asked", async () => {
    setToken("owner-token");
    useSession.setState({ user: owner, tuzis: 1, loading: false });
    const me = vi.spyOn(auth, "me").mockResolvedValue({
      ...owner,
      zcash_identity_linked: true,
      social_identities: ["github"],
    });

    await useSession.getState().refresh();

    expect(me).toHaveBeenCalledWith("owner-token");
    expect(useSession.getState().user?.zcash_identity_linked).toBe(true);
    expect(useSession.getState().user?.social_identities).toEqual(["github"]);
  });

  it("drops a read that resolves after the account changed", async () => {
    setToken("owner-token");
    useSession.setState({ user: owner, tuzis: 1, loading: false });
    const pending = deferred<AuthUser>();
    vi.spyOn(auth, "me").mockReturnValue(pending.promise);

    const refresh = useSession.getState().refresh();
    setToken("other-token");
    const other: AuthUser = { username: "other", tuzis: 5 };
    useSession.setState({ user: other, tuzis: 5 });
    pending.resolve({ ...owner, social_identities: ["github"] });
    await refresh;

    expect(useSession.getState().user).toEqual(other);
  });

  it("does not let a stale 401 sign the new session out", async () => {
    setToken("owner-token");
    useSession.setState({ user: owner, tuzis: 1, loading: false });
    const pending = deferred<AuthUser>();
    vi.spyOn(auth, "me").mockReturnValue(pending.promise);

    const refresh = useSession.getState().refresh();
    setToken("other-token");
    pending.reject(new ApiError(401, "expired"));
    await refresh;

    expect(getToken()).toBe("other-token");
    expect(useSession.getState().user).toEqual(owner);
  });
});
