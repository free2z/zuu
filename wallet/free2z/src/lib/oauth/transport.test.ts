import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  isTauri: false,
  invoke: vi.fn(),
  getCurrent: vi.fn(),
  onOpenUrl: vi.fn(),
  openUrl: vi.fn(),
}));

vi.mock("../platform", () => ({
  isTauri: () => mocks.isTauri,
}));

vi.mock("@tauri-apps/api/core", () => ({
  invoke: mocks.invoke,
}));

vi.mock("@tauri-apps/plugin-deep-link", () => ({
  getCurrent: mocks.getCurrent,
  onOpenUrl: mocks.onOpenUrl,
}));

vi.mock("@tauri-apps/plugin-opener", () => ({
  openUrl: mocks.openUrl,
}));

const STATE = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG";
const CHALLENGE = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG";

function startResponse(redirectUri: string) {
  const url = new URL("https://accounts.google.com/o/oauth2/v2/auth");
  url.searchParams.set("response_type", "code");
  url.searchParams.set("state", STATE);
  url.searchParams.set("redirect_uri", redirectUri);
  url.searchParams.set("code_challenge", CHALLENGE);
  url.searchParams.set("code_challenge_method", "S256");
  return { authorize_url: url.toString(), state: STATE };
}

function installBrowser(open: (url?: string | URL) => unknown = () => null) {
  const storage = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
    removeItem: (key: string) => storage.delete(key),
  });
  vi.stubGlobal("window", {
    location: { origin: "https://app.example" },
    open,
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    setInterval: globalThis.setInterval.bind(globalThis),
    clearInterval: globalThis.clearInterval.bind(globalThis),
  });
}

beforeEach(() => {
  vi.resetModules();
  mocks.isTauri = false;
  mocks.invoke.mockReset();
  mocks.getCurrent.mockReset();
  mocks.onOpenUrl.mockReset();
  mocks.openUrl.mockReset();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("OAuth session lifecycle", () => {
  it("closes and rejects a web popup when the initiating token changes", async () => {
    let opened!: () => void;
    const didOpen = new Promise<void>((resolve) => {
      opened = resolve;
    });
    const popup = {
      closed: false,
      close: vi.fn(),
      get location(): Location {
        throw new DOMException("cross origin");
      },
    };
    installBrowser(() => {
      opened();
      return popup;
    });
    const [{ captureOAuthCode }, { setToken }] = await Promise.all([
      import("./transport"),
      import("../api/http"),
    ]);
    setToken(null);

    const capture = captureOAuthCode("google", false, async (redirectUri) =>
      startResponse(redirectUri),
    );
    await didOpen;
    setToken("another-account");

    await expect(capture).rejects.toThrow(/session changed/i);
    expect(popup.close).toHaveBeenCalledOnce();
  });

  // #918: App.tsx calls this unconditionally on mount, behind a `.catch` that
  // fires `toast.error("Couldn't finish sign-in")`. Before this change it
  // invoked `oauth_mobile_pending`, a command this binary does not register, so
  // a packaged build greeted every launch with a sign-in failure the user had
  // not asked for. It must resolve "nothing to finish" — and it must not reach
  // the IPC bridge to find that out, because there is nothing there to ask.
  it("has no native callback to recover, and never asks the shell", async () => {
    installBrowser();
    mocks.isTauri = true;
    mocks.invoke.mockRejectedValue(new Error("no such command"));
    const { recoverMobileOAuth } = await import("./transport");

    await expect(recoverMobileOAuth()).resolves.toBeNull();
    expect(mocks.invoke).not.toHaveBeenCalled();
    expect(mocks.onOpenUrl).not.toHaveBeenCalled();
    expect(mocks.getCurrent).not.toHaveBeenCalled();
  });

  // The login screen already hides the affordance (`socialProviders()` answers
  // all-unconfigured without a transport). This is the second refusal, for any
  // caller reaching the API directly: fail before a popup that cannot come back
  // to `tauri://localhost` is opened at all.
  it("refuses to start a flow inside a packaged shell, without opening a popup", async () => {
    const open = vi.fn(() => null);
    installBrowser(open);
    mocks.isTauri = true;
    const [{ captureOAuthCode }, { setToken }] = await Promise.all([
      import("./transport"),
      import("../api/http"),
    ]);
    setToken(null);
    const buildStart = vi.fn(async (redirectUri: string) =>
      startResponse(redirectUri),
    );

    await expect(
      captureOAuthCode("google", false, buildStart),
    ).rejects.toThrow(/not available in the free2z app/i);
    expect(open).not.toHaveBeenCalled();
    expect(buildStart).not.toHaveBeenCalled();
    expect(mocks.invoke).not.toHaveBeenCalled();
  });

  // #380: the backend completes a transaction only for the principal that
  // started it. An association must therefore START with the same knox token
  // that later completes it; a login starts (and completes) anonymously.
  it.each([
    [true, "account-a", "account-a"],
    [false, null, undefined],
  ] as const)(
    "starts associate=%s (signed in as %s) with initiating token %s",
    async (associate, signedIn, expectedToken) => {
      installBrowser();
      const [{ captureOAuthCode }, { setToken }] = await Promise.all([
        import("./transport"),
        import("../api/http"),
      ]);
      setToken(signedIn);
      const buildStart = vi.fn(async (redirectUri: string) =>
        startResponse(redirectUri),
      );

      // No popup is available, so the attempt stops right after starting.
      await expect(
        captureOAuthCode("google", associate, buildStart),
      ).rejects.toThrow();
      expect(buildStart).toHaveBeenCalledOnce();
      expect(buildStart).toHaveBeenCalledWith(
        "https://app.example",
        undefined,
        expectedToken,
      );
    },
  );

  it("rejects a token change while completion is awaiting backend work", async () => {
    installBrowser();
    const [{ withOAuthSession }, { buildSessionBinding }, http] = await Promise.all([
      import("./transport"),
      import("./protocol"),
      import("../api/http"),
    ]);
    http.setToken("account-a");
    const snapshot = http.getTokenSnapshot();
    const capture = {
      provider: "google" as const,
      associate: true,
      code: "provider-code",
      state: STATE,
      redirectUri: "https://app.example",
      sessionBinding: await buildSessionBinding(true, snapshot.token),
      sessionGeneration: snapshot.generation,
      transport: "web" as const,
    };
    let finishWork!: () => void;
    const backendWork = new Promise<void>((resolve) => {
      finishWork = resolve;
    });
    const completion = withOAuthSession(capture, async () => {
      await backendWork;
      return "should-not-publish";
    });

    http.setToken("account-b");
    finishWork();

    await expect(completion).rejects.toThrow(/session changed/i);
  });

  it("rejects logout/relogin to the same token before completion", async () => {
    installBrowser();
    const [{ withOAuthSession }, { buildSessionBinding }, http] = await Promise.all([
      import("./transport"),
      import("./protocol"),
      import("../api/http"),
    ]);
    http.setToken("account-a");
    const snapshot = http.getTokenSnapshot();
    const capture = {
      provider: "google" as const,
      associate: true,
      code: "provider-code",
      state: STATE,
      redirectUri: "https://app.example",
      sessionBinding: await buildSessionBinding(true, snapshot.token),
      sessionGeneration: snapshot.generation,
      transport: "web" as const,
    };
    http.setToken(null);
    http.setToken("account-a");
    const exchange = vi.fn(async () => "must-not-run");

    await expect(withOAuthSession(capture, exchange)).rejects.toThrow(/session changed/i);
    expect(exchange).not.toHaveBeenCalled();
  });
});
