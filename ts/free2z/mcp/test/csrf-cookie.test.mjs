import assert from "node:assert/strict";
import test from "node:test";
import { csrfCookieName } from "../dist/config.js";

test("select the CSRF cookie name for the configured API host", () => {
  for (const host of ["localhost", "127.0.0.1", "[::1]"])
    assert.equal(csrfCookieName(host), "csrftoken");
  for (const host of ["free2z.cash", "stage.free2z.com", "free2give.xyz"])
    assert.equal(csrfCookieName(host), "__Host-csrftoken");
});
