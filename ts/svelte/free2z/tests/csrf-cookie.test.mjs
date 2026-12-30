import assert from "node:assert/strict";
import test from "node:test";
import { ensureCsrfCookie, readCsrfCookie } from "../src/lib/csrf-cookie.js";

test("deployed sites use only their host-prefixed CSRF cookie", () => {
  for (const host of [
    "free2z.cash",
    "stage.free2z.com",
    "test.free2give.xyz",
  ]) {
    const doc = {
      location: new URL(`https://${host}/`),
      cookie: "csrftoken=legacy",
    };
    assert.equal(readCsrfCookie(doc), null);
    const prepared = ensureCsrfCookie(doc);
    assert.match(prepared, /^[a-zA-Z0-9]{32}$/);
    assert.equal(
      doc.cookie,
      `__Host-csrftoken=${prepared}; Path=/; SameSite=Lax; Secure`,
    );
    doc.cookie = `csrftoken=legacy; __Host-csrftoken=${prepared}`;
    assert.equal(ensureCsrfCookie(doc), prepared);
    assert.equal(doc.cookie, `csrftoken=legacy; __Host-csrftoken=${prepared}`);
  }
});

test("loopback matches Django's local cookie and protocol", () => {
  for (const host of ["localhost", "127.0.0.1", "[::1]"]) {
    for (const protocol of ["http", "https"]) {
      const doc = {
        location: new URL(`${protocol}://${host}/`),
        cookie: "__Host-csrftoken=other",
      };
      assert.equal(readCsrfCookie(doc), null);
      const prepared = ensureCsrfCookie(doc);
      const secure = protocol === "https" ? "; Secure" : "";
      assert.equal(
        doc.cookie,
        `csrftoken=${prepared}; Path=/; SameSite=Lax${secure}`,
      );
    }
  }
});
