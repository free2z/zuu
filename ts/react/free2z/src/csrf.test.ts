/** @jest-environment node */
import Cookies from "js-cookie";
import { csrfCookieName, csrfToken } from "./csrf";

jest.mock("js-cookie", () => ({ get: jest.fn(), set: jest.fn() }));

test("only loopback clients use the local Django cookie", () => {
  for (const host of ["localhost", "127.0.0.1", "[::1]"]) {
    expect(csrfCookieName(host)).toEqual("csrftoken");
  }
  for (const host of ["free2z.cash", "stage.free2z.com", "test.free2give.xyz"]) {
    expect(csrfCookieName(host)).toEqual("__Host-csrftoken");
  }
});

test("the first deployed write prepares the host cookie only once", () => {
  Object.defineProperty(globalThis, "window", {
    value: { location: new URL("https://free2z.test") },
  });
  Object.defineProperty(globalThis, "crypto", {
    value: require("crypto").webcrypto,
  });
  const values = new Map([["csrftoken", "legacy"]]);
  (Cookies.get as jest.Mock).mockImplementation(name => values.get(name));
  (Cookies.set as jest.Mock).mockImplementation((name, value) =>
    values.set(name, value),
  );
  expect(csrfToken(false)).toBeUndefined();
  expect(Cookies.set).not.toHaveBeenCalled();
  const prepared = csrfToken();
  expect(prepared).toMatch(/^[a-zA-Z0-9]{32}$/);
  expect(Cookies.set).toHaveBeenCalledWith("__Host-csrftoken", prepared, {
    path: "/",
    sameSite: "lax",
    secure: true,
  });
  expect(csrfToken()).toBe(prepared);
  expect(Cookies.set).toHaveBeenCalledTimes(1);
});
