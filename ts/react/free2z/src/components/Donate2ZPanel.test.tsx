import { act, fireEvent, render, screen } from "@testing-library/react";
import axios from "axios";

const state: Record<string, any> = {
  creator: { username: "fan", tuzis: "100" },
  snackbar: {},
  loginModal: false,
};
const mockSet: Record<string, jest.Mock> = {
  creator: jest.fn(),
  snackbar: jest.fn(),
  loginModal: jest.fn(),
};
jest.mock("../state/global", () => ({
  useGlobalState: (name: string) => [state[name], mockSet[name]],
}));
jest.mock("./TuzisButton", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("./RandomSuccess", () => ({
  SUCCESS_MESSAGES: ["Thanks"],
  getRando: (messages: string[]) => messages[0],
}));
jest.mock("axios");

import Donate2ZPanel from "./Donate2ZPanel";

const UUID_V4 =
  /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const post = axios.post as jest.Mock;

function panel(username = "star") {
  return render(
    <Donate2ZPanel
      value={0}
      creator={{ username } as any}
      handleChangeIndex={() => {}}
    />
  );
}

async function press(name: string) {
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name }));
  });
}

function sentKey(call: number): string {
  return post.mock.calls[call][2].headers["Idempotency-Key"];
}

const receipt = (balance: string, replayed = false) => ({
  data: { balance, charged: "10.000", replayed },
});

beforeEach(() => {
  localStorage.clear();
  post.mockReset();
  (axios.get as jest.Mock).mockReset();
  Object.values(mockSet).forEach((set) => set.mockReset());
});

it("sends the same key until a donation is answered, then a new one", async () => {
  (axios.get as jest.Mock).mockResolvedValue({
    data: { username: "fan", tuzis: "85.000" },
  });
  post
    .mockRejectedValueOnce(new Error("Network Error"))
    .mockResolvedValueOnce(receipt("90.000", true))
    .mockResolvedValueOnce(receipt("75.000"));
  const view = panel();

  await press("Share 2Zs");
  // Closing and reopening the dialog does not forget the donation.
  view.unmount();
  panel();
  await press("Share 2Zs");

  expect(post.mock.calls[0][0]).toBe("/api/tuzis/donate-idempotent/star");
  expect(sentKey(0)).toMatch(UUID_V4);
  expect(sentKey(1)).toBe(sentKey(0));
  // The donor hears that nothing new was sent, and sees today's balance.
  expect(mockSet.snackbar.mock.calls[1][0]).toMatchObject({
    severity: "info",
    message: "This was already sent. You were not charged again.",
  });
  expect(mockSet.creator).toHaveBeenLastCalledWith({
    username: "fan",
    tuzis: "85.000",
  });

  await press("Share 2Zs");
  expect(sentKey(2)).not.toBe(sentKey(0));
  expect(mockSet.creator).toHaveBeenLastCalledWith({
    username: "fan",
    tuzis: "75.000",
  });
});

it("keeps an unanswered donation's key across a reload", async () => {
  const donation = { payer: "fan", recipient: "star", amount: 10, anon: false };
  const load = () => {
    let module!: typeof import("../donationIdempotency");
    jest.isolateModules(() => {
      module = require("../donationIdempotency");
    });
    return module;
  };
  const key = load().donationKey(donation);
  const reloaded = load();
  expect(reloaded.donationKey(donation)).toBe(key);
  // The slot is the Svelte app's, so either bundle finds the other's key.
  expect(
    localStorage.getItem(
      `f2z:donation-idempotency:${encodeURIComponent(
        JSON.stringify({
          actor: "fan",
          creator: "star",
          amount: "10",
          anonymous: false,
          intent: "donation",
        })
      )}`
    )
  ).toBe(key);
  reloaded.resolveDonation(donation, key);
  const next = load().donationKey(donation);
  expect(next).not.toBe(key);
  // A late answer for the first donation leaves the next one's key alone.
  reloaded.resolveDonation(donation, key);
  expect(load().donationKey(donation)).toBe(next);
});

it("lets a key stand for its donation for one day after it was last sent", () => {
  const { donationKey, DONATION_KEY_LIFE_MS, resolveDonation } =
    require("../donationIdempotency") as typeof import("../donationIdempotency");
  const donation = { payer: "fan", recipient: "star", amount: 10, anon: false };
  const start = 1_800_000_000_000;
  for (const blocked of [false, true]) {
    const spies = blocked
      ? (["getItem", "setItem", "removeItem"] as const).map((method) =>
          jest.spyOn(Storage.prototype, method).mockImplementation(() => {
            throw new Error("blocked");
          })
        )
      : [];
    const key = donationKey(donation, start);
    const day = DONATION_KEY_LIFE_MS;
    expect(donationKey(donation, start + day - 1)).toBe(key);
    expect(donationKey(donation, start + day + 60_000)).toBe(key);
    // A clock set back and corrected does not end it.
    expect(donationKey(donation, start - 3 * day)).toBe(key);
    expect(donationKey(donation, start + day + 120_000)).toBe(key);
    const later = donationKey(donation, start + 2 * day + 120_001);
    expect(later).not.toBe(key);
    resolveDonation(donation, later);
    spies.forEach((spy) => spy.mockRestore());
  }
});

it("starts the day of a key stored without a date when it is next read", () => {
  const { donationKey, DONATION_KEY_LIFE_MS } =
    require("../donationIdempotency") as typeof import("../donationIdempotency");
  const donation = { payer: "fan", recipient: "star", amount: 10, anon: false };
  const start = 1_800_000_000_000;
  const first = donationKey(donation, start);
  const name = Object.keys(localStorage).find(
    (entry) => localStorage.getItem(entry) === first
  ) as string;
  localStorage.removeItem(`${name}:offered`);
  expect(donationKey(donation, start + 2 * DONATION_KEY_LIFE_MS)).toBe(first);
  expect(donationKey(donation, start + 3 * DONATION_KEY_LIFE_MS + 1)).not.toBe(
    first
  );
});

it("gives a different donation its own key", async () => {
  post.mockRejectedValue(new Error("Network Error"));
  panel();

  await press("Share 2Zs");
  await press("Share with username hidden");
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "11" } });
  await press("Share 2Zs");

  expect(new Set([sentKey(0), sentKey(1), sentKey(2)]).size).toBe(3);
});

it("takes whole amounts only, like the route it calls", () => {
  panel();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "2.5" } });
  expect(screen.getByText("Invalid amount")).toBeTruthy();
  expect(
    (screen.getByRole("button", { name: "Share 2Zs" }) as HTMLButtonElement)
      .disabled
  ).toBe(true);
});

it("sends one request while the first is still undecided", async () => {
  let answer: (value: unknown) => void = () => {};
  post.mockReturnValue(new Promise((resolve) => (answer = resolve)));
  panel();

  await press("Share 2Zs");
  await press("Share 2Zs");
  expect(post).toHaveBeenCalledTimes(1);

  await act(async () => answer(receipt("90.000")));
  await press("Share 2Zs");
  expect(post).toHaveBeenCalledTimes(2);
  expect(sentKey(1)).not.toBe(sentKey(0));
});
