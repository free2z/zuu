// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

vi.mock("@/hooks/useSocialProviders", () => ({
  useSocialProviders: () => ({
    providers: ["github"],
    loading: false,
    error: null,
    reload: vi.fn(),
  }),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { toast } from "sonner";
import { auth } from "@/lib/api/free2z";
import { socialLinkConflictMessage } from "@/lib/api/link-conflicts";
import { useSession } from "@/store/session";
import { SocialButtons } from "./SocialButtons";

const initialRefresh = useSession.getState().refresh;

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  useSession.setState({ refresh: initialRefresh });
});

it("re-reads the authoritative account after a failed link (#256)", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const refresh = vi.fn(async () => undefined);
  useSession.setState({ refresh });
  vi.spyOn(auth, "socialLogin").mockRejectedValue(
    new Error(socialLinkConflictMessage("github")),
  );
  const container = document.createElement("div");
  const root = createRoot(container);
  try {
    await act(async () =>
      root.render(
        <MemoryRouter>
          <SocialButtons associate />
        </MemoryRouter>,
      ),
    );
    const button = container.querySelector("button");
    expect(button?.textContent).toContain("Link GitHub");
    await act(async () => button!.click());

    expect(auth.socialLogin).toHaveBeenCalledWith("github", {
      associate: true,
    });
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(vi.mocked(toast.error)).toHaveBeenCalledWith(
      "Couldn't link that account",
      expect.objectContaining({
        description: expect.stringContaining("different free2z account"),
      }),
    );
  } finally {
    await act(async () => root.unmount());
  }
});

it("does not re-read the account after a failed login", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const refresh = vi.fn(async () => undefined);
  useSession.setState({ refresh });
  vi.spyOn(auth, "socialLogin").mockRejectedValue(new Error("nope"));
  const container = document.createElement("div");
  const root = createRoot(container);
  try {
    await act(async () =>
      root.render(
        <MemoryRouter>
          <SocialButtons />
        </MemoryRouter>,
      ),
    );
    await act(async () => container.querySelector("button")!.click());
    expect(refresh).not.toHaveBeenCalled();
  } finally {
    await act(async () => root.unmount());
  }
});
