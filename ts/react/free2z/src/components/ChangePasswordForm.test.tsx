import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import { QueryClient, QueryClientProvider } from "react-query";
import { getGlobalState } from "../state/global";
import ChangePasswordForm from "./ChangePasswordForm";

jest.mock("axios");

const METHODS = ["log", "info", "debug", "warn", "error"] as const;
const OLD = "the-current-passphrase";
const NEW = "the-next-passphrase";

test("a refused change shows the reason and does not write form values to the console", async () => {
  (axios.get as jest.Mock).mockResolvedValue({ data: { password_set: true } });
  // The shape axios gives a refusal: the answer, and the request it answers.
  (axios.post as jest.Mock).mockImplementation(async (url, body) => {
    const config = { url, data: JSON.stringify(body) };
    throw Object.assign(new Error("Request failed with status code 400"), {
      config,
      response: {
        status: 400,
        data: { new_password: ["This password is too common."] },
        headers: {},
        config,
      },
    });
  });
  const written: string[] = [];
  const spies = METHODS.map((method) =>
    jest.spyOn(console, method).mockImplementation((...args) => {
      written.push(
        ...args.map((arg) => `${arg?.stack ?? arg} ${JSON.stringify(arg)}`)
      );
    })
  );

  render(
    <QueryClientProvider client={new QueryClient()}>
      <ChangePasswordForm />
    </QueryClientProvider>
  );
  fireEvent.change(await screen.findByLabelText("Current Password"), {
    target: { value: OLD },
  });
  fireEvent.change(screen.getByLabelText("New Password"), {
    target: { value: NEW },
  });
  fireEvent.click(screen.getByRole("button"));

  await waitFor(() =>
    expect(getGlobalState("snackbar")?.message).toEqual([
      "This password is too common.",
    ])
  );
  spies.forEach((spy) => spy.mockRestore());

  expect((axios.post as jest.Mock).mock.calls[0][1]).toMatchObject({
    old_password: OLD,
    new_password: NEW,
  });
  // react-query reports the refusal, so an empty list would prove nothing.
  expect(written.join("\n")).toContain("This password is too common.");
  expect(written.join("\n")).not.toContain(OLD);
  expect(written.join("\n")).not.toContain(NEW);
});
