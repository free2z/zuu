import { act, fireEvent, render, screen } from "@testing-library/react";
import axios from "axios";

const state: Record<string, any> = {
  creator: { username: "fan", tuzis: "100" },
  snackbar: {},
  loginModal: false,
};
jest.mock("../state/global", () => ({
  useGlobalState: (name: string) => [state[name], jest.fn()],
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

beforeEach(() => post.mockReset());

it("sends the same key until a donation is answered, then a new one", async () => {
  post
    .mockRejectedValueOnce(new Error("Network Error"))
    .mockResolvedValue({ data: "90.000" });
  const view = panel();

  await press("Share 2Zs");
  // Closing and reopening the dialog does not forget the donation.
  view.unmount();
  panel();
  await press("Share 2Zs");
  await press("Share 2Zs");

  expect(post).toHaveBeenCalledTimes(3);
  expect(post.mock.calls[0][0]).toBe("/api/tuzis/donate/star");
  expect(sentKey(0)).toMatch(UUID_V4);
  expect(sentKey(1)).toBe(sentKey(0));
  expect(sentKey(2)).not.toBe(sentKey(0));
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

it("sends one request while the first is still undecided", async () => {
  let answer: (value: unknown) => void = () => {};
  post.mockReturnValue(new Promise((resolve) => (answer = resolve)));
  panel("another-star");

  await press("Share 2Zs");
  await press("Share 2Zs");
  expect(post).toHaveBeenCalledTimes(1);

  await act(async () => answer({ data: "90.000" }));
  await press("Share 2Zs");
  expect(post).toHaveBeenCalledTimes(2);
  expect(sentKey(1)).not.toBe(sentKey(0));
});
