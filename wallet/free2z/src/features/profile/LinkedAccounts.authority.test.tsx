// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@/hooks/useSocialProviders", () => ({
  useSocialProviders: () => ({
    providers: ["github"],
    loading: false,
    error: null,
    reload: vi.fn(),
  }),
}));

import { auth } from "@/lib/api/free2z";
import { setToken } from "@/lib/api/http";
import type { AuthUser } from "@/lib/api/types";
import { useSession } from "@/store/session";
import { LinkedAccounts } from "./LinkedAccounts";

function Profile() {
  const user = useSession((s) => s.user);
  return user ? <LinkedAccounts user={user} /> : null;
}

async function mount() {
  const container = document.createElement("div");
  const root = createRoot(container);
  await act(async () =>
    root.render(
      <MemoryRouter>
        <Profile />
      </MemoryRouter>,
    ),
  );
  return { container, root };
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  setToken(null);
  useSession.setState({ user: null, tuzis: 0, loading: true });
});

// The session user this device bootstrapped with, before another device linked
// GitHub and Zcash to the same account.
const stale: AuthUser = {
  username: "owner",
  tuzis: 0,
  zcash_identity_linked: false,
  social_identities: [],
};

it("re-reads the account on mount, so links made elsewhere replace stale state", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  setToken("owner-token");
  useSession.setState({ user: stale, tuzis: 0, loading: false });
  const me = vi.spyOn(auth, "me").mockResolvedValue({
    ...stale,
    zcash_identity_linked: true,
    social_identities: ["github"],
  });

  const { container, root } = await mount();
  try {
    expect(me).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain("GitHub");
    expect(container.textContent).not.toContain("Link GitHub");
    expect(container.textContent).not.toContain("Not linked");
  } finally {
    await act(async () => root.unmount());
  }
});

it("offers a working re-check instead of guessing when link state is unknown", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  setToken("owner-token");
  const unknown: AuthUser = { username: "owner", tuzis: 0 };
  useSession.setState({ user: unknown, tuzis: 0, loading: false });
  const me = vi
    .spyOn(auth, "me")
    .mockResolvedValueOnce(unknown)
    .mockResolvedValueOnce({ ...unknown, ...stale });

  const { container, root } = await mount();
  try {
    expect(container.textContent).toContain("Unable to verify");
    expect(container.textContent).not.toContain("Link GitHub");
    const button = container.querySelector<HTMLButtonElement>(
      "[data-linked-identities-recheck]",
    );
    expect(button).not.toBeNull();
    await act(async () => button!.click());
    expect(me).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain("Not linked");
    expect(container.textContent).toContain("Link GitHub");
  } finally {
    await act(async () => root.unmount());
  }
});
