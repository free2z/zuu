// @vitest-environment jsdom
import { act, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Livestream } from "@/lib/api/types";
import { MESSAGE_KEYS } from "@/i18n/messages";

const controls = vi.hoisted(() => ({
  listPublic: vi.fn(),
  getPublic: vi.fn(),
  join: vi.fn(),
  leave: vi.fn(),
  refreshTicket: null as null | ((ticket: any) => boolean),
  session: {
    user: { id: 2, username: "viewer" },
    loading: false,
    tuzis: 100,
    adjustTuzis: vi.fn(),
    setUser: vi.fn(),
  },
}));
vi.mock("@/lib/api/free2z", () => ({
  live: {
    listPublic: controls.listPublic,
    getPublic: controls.getPublic,
    join: controls.join,
  },
  auth: {},
  tuzi: { subscriptionStatus: async () => null },
}));
vi.mock("@/store/session", () => ({
  useSession: Object.assign((select: any) => select(controls.session), {
    getState: () => controls.session,
  }),
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@/hooks/usePaidIntent", () => ({ usePaidIntent: () => null }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("./Stage", () => ({
  Stage: ({ ticket, onTicketRefreshed }: any) => {
    controls.refreshTicket = onTicketRefreshed;
    useEffect(() => () => controls.leave(), []);
    return (
      <div
        data-testid="connected-stage"
        data-meeting={ticket.meetingId}
        data-token={ticket.authToken}
      >
        Connected
      </div>
    );
  },
}));
import { Room } from "./Room";
let root: Root;
let container: HTMLDivElement;
let poll: () => void;
const stream: Livestream = {
  id: "1",
  meetingId: "alice-room",
  username: "alice",
  creator: {
    username: "alice",
    free2zaddr: "alice",
    display_name: "Alice",
    image: null,
  },
  title: "Alice live",
  kind: "broadcast",
  live: true,
  participants: 2,
  participants_as_of: new Date().toISOString(),
  price_tuzis: 0,
  admission_minimum_tuzis: null,
};
beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  controls.listPublic
    .mockReset()
    .mockResolvedValueOnce([stream])
    .mockResolvedValue([]);
  controls.getPublic
    .mockReset()
    .mockResolvedValue({ ...stream, participants: 7 });
  controls.join.mockReset().mockResolvedValue({
    authToken: "test-token",
    meetingId: "alice-room",
    as: "participant",
  });
  controls.leave.mockReset();
  controls.refreshTicket = null;
  vi.spyOn(window, "setInterval").mockImplementation(
    (callback: TimerHandler) => {
      poll = callback as () => void;
      return 7;
    },
  );
  vi.spyOn(window, "clearInterval").mockImplementation(() => {});
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.restoreAllMocks();
});
async function mountRoom() {
  await act(async () =>
    root.render(
      <MemoryRouter initialEntries={["/live/alice"]}>
        <Routes>
          <Route path="/live/:username" element={<Room />} />
        </Routes>
      </MemoryRouter>,
    ),
  );
}
async function connect(kind: "broadcast" | "ppv" = "broadcast") {
  const selected = { ...stream, kind, price_tuzis: kind === "ppv" ? 45 : 0 };
  controls.listPublic
    .mockReset()
    .mockResolvedValueOnce([selected])
    .mockResolvedValue([]);
  controls.getPublic.mockResolvedValue({ ...selected, participants: 7 });
  await mountRoom();
  const join = [...container.querySelectorAll("button")].find((button) =>
    button.textContent?.includes(
      kind === "broadcast" ? "Join free" : MESSAGE_KEYS.livePpvJoin,
    ),
  );
  expect(join).toBeTruthy();
  await act(async () => join!.click());
  if (kind === "ppv") {
    const confirm = [...document.querySelectorAll("button")].find((button) =>
      button.textContent?.includes(MESSAGE_KEYS.livePpvConfirmButton),
    );
    expect(confirm).toBeTruthy();
    await act(async () => confirm!.click());
  }
  expect(container.querySelector("[data-testid=connected-stage]")).toBeTruthy();
}
it.each(["broadcast", "ppv"] as const)(
  "keeps a connected %s room off the first discovery page and refreshes by its exact identity",
  async (kind) => {
    await connect(kind);
    await act(async () => poll());
    expect(controls.leave).not.toHaveBeenCalled();
    expect(
      container.querySelector("[data-testid=connected-stage]"),
    ).toBeTruthy();
    expect(controls.listPublic).toHaveBeenCalledTimes(1);
    expect(controls.getPublic).toHaveBeenCalledWith("alice-room");
    expect(container.textContent).toContain("7 people watching");
  },
);
it("retains a connected room during a failed identity refresh", async () => {
  await connect();
  controls.getPublic.mockRejectedValueOnce(
    new Error("temporary network failure"),
  );
  await act(async () => poll());
  expect(controls.leave).not.toHaveBeenCalled();
  expect(container.querySelector("[data-testid=connected-stage]")).toBeTruthy();
  expect(container.textContent).toContain("Couldn't refresh this stream");
});
it("closes a room when its identity endpoint authoritatively reports it unavailable", async () => {
  await connect();
  controls.getPublic.mockResolvedValueOnce(null);
  await act(async () => poll());
  expect(controls.leave).toHaveBeenCalledOnce();
  expect(container.textContent).toContain("Stream unavailable");
});

it("rediscovers a replacement after confirmed absence and requires a fresh join", async () => {
  await connect();
  controls.getPublic.mockResolvedValue(null);
  await act(async () => poll());
  expect(controls.leave).toHaveBeenCalledOnce();
  controls.listPublic.mockReset().mockResolvedValue([
    {
      ...stream,
      id: "2",
      meetingId: "alice-replacement",
      title: "Replacement stream",
    },
  ]);
  await act(async () => poll());
  expect(container.textContent).toContain("Replacement stream");
  expect(container.querySelector("[data-testid=connected-stage]")).toBeNull();
  expect(controls.join).toHaveBeenCalledTimes(1);
  const join = [...container.querySelectorAll("button")].find((button) =>
    button.textContent?.includes("Join free"),
  );
  expect(join).toBeTruthy();
  controls.join.mockResolvedValueOnce({
    authToken: "replacement-token",
    meetingId: "alice-replacement",
    as: "participant",
  });
  await act(async () => join!.click());
  expect(controls.join).toHaveBeenLastCalledWith(
    "alice",
    "broadcast",
    undefined,
    "participant",
    { expectedMeetingId: "alice-replacement" },
  );
  expect(container.querySelector("[data-testid=connected-stage]")).toBeTruthy();
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}

it("a superseded 404 cannot invalidate the selection retained after a newer refresh failure", async () => {
  await connect();
  const first = deferred<Livestream | null>();
  const second = deferred<Livestream | null>();
  controls.getPublic
    .mockReset()
    .mockReturnValueOnce(first.promise)
    .mockReturnValueOnce(second.promise)
    .mockResolvedValue({ ...stream, participants: 8 });
  await act(async () => poll());
  await act(async () => poll());
  await act(async () => first.resolve(null));
  await act(async () => second.reject(new Error("503")));
  await act(async () => poll());
  expect(controls.listPublic).toHaveBeenCalledTimes(1);
  expect(controls.getPublic).toHaveBeenCalledTimes(3);
  expect(controls.leave).not.toHaveBeenCalled();
  expect(
    container
      .querySelector("[data-testid=connected-stage]")
      ?.getAttribute("data-meeting"),
  ).toBe("alice-room");
});

it.each(["alice-replacement", "alice-room"])(
  "a delayed obsolete join cannot overwrite replacement %s",
  async (replacementId) => {
    const oldJoin = deferred<any>();
    controls.join
      .mockReset()
      .mockReturnValueOnce(oldJoin.promise)
      .mockResolvedValueOnce({
        authToken: "replacement-token",
        meetingId: replacementId,
        as: "participant",
      });
    await mountRoom();
    const clickJoin = async () => {
      const button = [...container.querySelectorAll("button")].find((button) =>
        button.textContent?.includes("Join free"),
      );
      expect(button).toBeTruthy();
      await act(async () => button!.click());
    };
    await clickJoin();
    controls.getPublic.mockResolvedValue(null);
    await act(async () => poll());
    controls.listPublic.mockReset().mockResolvedValue([
      {
        ...stream,
        id: "2",
        meetingId: replacementId,
        title: "Replacement stream",
      },
    ]);
    await act(async () => poll());
    await clickJoin();
    expect(
      container
        .querySelector("[data-testid=connected-stage]")
        ?.getAttribute("data-meeting"),
    ).toBe(replacementId);
    await act(async () =>
      oldJoin.resolve({
        authToken: "old-token",
        meetingId: "alice-room",
        as: "participant",
      }),
    );
    expect(
      container
        .querySelector("[data-testid=connected-stage]")
        ?.getAttribute("data-meeting"),
    ).toBe(replacementId);
    expect(
      container
        .querySelector("[data-testid=connected-stage]")
        ?.getAttribute("data-token"),
    ).toBe("replacement-token");
  },
);

it("rejects a delayed ticket refresh after the selected room ends", async () => {
  await connect();
  const obsoleteRefresh = controls.refreshTicket;
  expect(obsoleteRefresh).toBeTypeOf("function");
  controls.getPublic.mockResolvedValue(null);
  await act(async () => poll());
  await act(async () => {
    expect(
      obsoleteRefresh!({
        authToken: "obsolete-refreshed",
        meetingId: "alice-room",
        as: "participant",
      }),
    ).toBe(false);
  });
  expect(container.querySelector("[data-testid=connected-stage]")).toBeNull();
});
