import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { ignoredBrowserNoise } from "./browser/browser-noise.mjs";

const spec = readFileSync(
  new URL("./browser/concurrent-screen-shares.spec.ts", import.meta.url),
  "utf8",
);

test("the screen-share spec asks the noise filter before recording", () => {
  assert.match(spec, /ignoredBrowserNoise\("http", hit\)/);
  assert.match(spec, /ignoredBrowserNoise\("console", text\)/);
});

const probe = {
  status: 401,
  url: "http://127.0.0.1:21474/api/auth/user/",
};

test("the signed-out auth probe is not a screen-share failure", () => {
  assert.equal(ignoredBrowserNoise("http", probe), true);
  assert.equal(
    ignoredBrowserNoise(
      "console",
      "Failed to load resource: the server responded with a status of 401 (Unauthorized)",
    ),
    true,
  );
  assert.equal(
    ignoredBrowserNoise(
      "console",
      "Failed to load resource: the server responded with a status of 401 (Unauthorized) http://127.0.0.1:21474/api/auth/user/",
    ),
    true,
  );
});

test("another HTTP failure is still recorded", () => {
  assert.equal(
    ignoredBrowserNoise("http", {
      status: 401,
      url: "http://127.0.0.1:21474/api/meeting/shares/",
    }),
    false,
  );
  assert.equal(
    ignoredBrowserNoise("http", {
      status: 500,
      url: "http://127.0.0.1:21474/api/auth/user/",
    }),
    false,
  );
  assert.equal(
    ignoredBrowserNoise(
      "console",
      "Failed to load resource: the server responded with a status of 500 (Internal Server Error)",
    ),
    false,
  );
});
