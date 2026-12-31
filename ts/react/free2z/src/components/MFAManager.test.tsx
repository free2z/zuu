import { createTheme, ThemeProvider } from "@mui/material";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import { QueryClient, QueryClientProvider, setLogger } from "react-query";
import { getGlobalState } from "../state/global";
import MFAManager from "./MFAManager";

jest.mock("axios");
jest.mock("react-qr-code", () => () => null);

const REFUSED =
  "A valid current TOTP token or your account password is required to disable MFA.";

const get = axios.get as jest.Mock;
const del = axios.delete as jest.Mock;
const logged = jest.fn();

let enabled: boolean;
let passwordSet: boolean;

beforeEach(() => {
  jest.resetAllMocks();
  enabled = true;
  passwordSet = true;
  setLogger({ log: logged, warn: logged, error: logged });
  get.mockImplementation(async (url: string) =>
    url === "/api/otp/status/"
      ? { data: { enabled } }
      : { data: { password_set: passwordSet } }
  );
});

afterAll(() => setLogger(console));

async function openDialog() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <ThemeProvider theme={createTheme()}>
      <QueryClientProvider client={client}>
        <MFAManager />
      </QueryClientProvider>
    </ThemeProvider>
  );
  fireEvent.click(await screen.findByRole("button", { name: "Disable" }));
  return {
    code: () => screen.getByLabelText("Verification Code") as HTMLInputElement,
    password: () =>
      screen.getByLabelText("Current Password") as HTMLInputElement,
    submit: () => screen.getByRole("button", { name: "Disable MFA" }),
  };
}

function type(field: HTMLInputElement, value: string) {
  fireEvent.change(field, { target: { value } });
}

test("a current code turns two-factor off", async () => {
  del.mockImplementation(async () => {
    enabled = false;
    return {
      data: { message: "OTP deleted successfully.", other_sessions_ended: true },
    };
  });
  const { code, submit } = await openDialog();
  expect(document.activeElement).toBe(code());
  expect((submit() as HTMLButtonElement).disabled).toBe(true);
  expect(del).not.toHaveBeenCalled();

  type(code(), "123 456");
  expect(code().value).toBe("123456");
  fireEvent.click(submit());

  await screen.findByText("No Multi-Factor Auth (MFA)!");
  expect(del.mock.calls).toEqual([
    ["/api/otp/disable/", { data: { token: "123456" }, timeout: 30000 }],
  ]);
  expect(getGlobalState("snackbar")?.message).toBe(
    "MFA disabled. You were signed out on your other devices, and connected apps must ask for access again."
  );
});

test("the password works in place of a code, sent as typed", async () => {
  del.mockImplementation(async () => {
    enabled = false;
    return { data: {} };
  });
  const { password, submit } = await openDialog();
  fireEvent.click(
    screen.getByRole("button", { name: "Use your password instead" })
  );
  expect(password().type).toBe("password");
  expect(document.activeElement).toBe(password());
  type(password(), " a pass phrase ");
  fireEvent.click(submit());

  await screen.findByText("No Multi-Factor Auth (MFA)!");
  expect(del.mock.calls).toEqual([
    [
      "/api/otp/disable/",
      { data: { password: " a pass phrase " }, timeout: 30000 },
    ],
  ]);
});

test("a refusal shows the server's reason, asks again and logs no proof", async () => {
  // The app's response interceptor rejects with the response itself.
  del.mockRejectedValue({
    status: 403,
    data: { message: REFUSED },
    headers: {},
    config: { data: '{"password":"not-this-one"}' },
  });
  const { password, submit } = await openDialog();
  fireEvent.click(
    screen.getByRole("button", { name: "Use your password instead" })
  );
  type(password(), "not-this-one");
  fireEvent.click(submit());

  const refusal = (await screen.findByText(REFUSED)).closest('[role="alert"]');
  expect(password().getAttribute("aria-describedby")).toBe(refusal?.id);
  expect(password().value).toBe("");
  expect(document.activeElement).toBe(password());
  expect(logged).toHaveBeenCalled();
  for (const args of logged.mock.calls) {
    for (const arg of args) {
      expect(`${arg?.stack ?? ""}${JSON.stringify(arg)}`).not.toContain(
        "not-this-one"
      );
    }
  }
});

test.each([
  ["300", "Too many attempts. Wait 5 minutes and try again."],
  ["1", "Too many attempts. Wait 1 second and try again."],
  [undefined, "Too many attempts. Wait a few minutes and try again."],
])("an attempt limit with Retry-After %s says %s", async (after, sentence) => {
  del.mockRejectedValue({
    status: 429,
    data: { message: "Too many two-factor attempts." },
    headers: after ? { "retry-after": after } : {},
  });
  const { code, submit } = await openDialog();
  type(code(), "000000");
  fireEvent.click(submit());
  await screen.findByText(sentence);
});

test("an account without a password is asked for a code only", async () => {
  passwordSet = false;
  const { code } = await openDialog();
  await waitFor(() => expect(code()).toBeTruthy());
  expect(
    screen.queryByRole("button", { name: "Use your password instead" })
  ).toBeNull();
});

test("an unread password status still offers the password", async () => {
  get.mockImplementation(async (url: string) => {
    if (url === "/api/otp/status/") return { data: { enabled } };
    throw new Error("unavailable");
  });
  await openDialog();
  screen.getByRole("button", { name: "Use your password instead" });
});

test("the dialog stays open until its request is answered", async () => {
  let refuse = (_: unknown) => {};
  del.mockImplementation(
    () => new Promise((_, reject) => (refuse = reject))
  );
  const { code, submit } = await openDialog();
  type(code(), "000000");
  fireEvent.click(submit());

  const cancel = screen.getByRole("button", { name: "Cancel" });
  await waitFor(() =>
    expect((cancel as HTMLButtonElement).disabled).toBe(true)
  );
  fireEvent.keyDown(code(), { key: "Escape" });
  refuse({ status: 403, data: { message: REFUSED }, headers: {} });

  await screen.findByText(REFUSED);
  expect((cancel as HTMLButtonElement).disabled).toBe(false);
  expect(del).toHaveBeenCalledTimes(1);
});
