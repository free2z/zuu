import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import test from "node:test";

import {
  DEV_DEFINES_TIMEOUT_MS,
  waitForDevDefines,
  devSourceModuleLoader,
} from "./browser/dev-source-module.ts";

// The browser specs that reach into the app's own module graph used to fail
// intermittently with `ReferenceError: __SVELTEKIT_APP_VERSION__ is not
// defined` -- a Vite dev-server property, unrelated to whatever branch was
// under test. tests/browser/dev-source-module.ts is the fix. These
// assertions run in the node suite (`npm test`) because the failure mode they
// guard is precisely a browser spec that cannot be trusted.

const browserDir = fileURLToPath(new URL("./browser/", import.meta.url));

// Advance only the requested delay. A missing deadline must fail the test
// instead of leaving the test runner waiting forever.
async function runWait(
  timeoutMs,
  { installAfterPolls = null, maxPolls = 10_000 } = {},
) {
  let elapsed = 0;
  let polls = 0;
  await waitForDevDefines(
    timeoutMs,
    () => elapsed,
    async (delay) => {
      assert.ok(++polls <= maxPolls, "dev define wait exceeded the poll limit");
      elapsed += delay;
      if (installAfterPolls !== null && polls >= installAfterPolls) {
        globalThis.__SVELTEKIT_APP_VERSION__ = "installed-late";
      }
    },
  );
  return { defines: typeof globalThis.__SVELTEKIT_APP_VERSION__, elapsed };
}

test("the wait resolves immediately once the dev defines are installed", async () => {
  globalThis.__SVELTEKIT_APP_VERSION__ = "test";
  try {
    const { defines, elapsed } = await runWait(5_000);
    assert.equal(defines, "string");
    assert.equal(elapsed, 0, "it waited even though the global was present");
  } finally {
    delete globalThis.__SVELTEKIT_APP_VERSION__;
  }
});

test("the wait blocks until the dev defines arrive", async () => {
  delete globalThis.__SVELTEKIT_APP_VERSION__;
  try {
    // Stand in for /@vite/env executing in a freshly reloaded document, five
    // polls after the import was requested.
    const { defines, elapsed } = await runWait(5_000, { installAfterPolls: 5 });
    assert.equal(defines, "string");
    assert.ok(elapsed > 0, "the loader did not wait for the global at all");
    assert.ok(elapsed < 5_000, "the loader waited for its whole deadline");
  } finally {
    delete globalThis.__SVELTEKIT_APP_VERSION__;
  }
});

test("the wait is bounded, so a missing global stays a ReferenceError and never a hang", async () => {
  delete globalThis.__SVELTEKIT_APP_VERSION__;
  // The global never arrives. The wait must give up at its deadline and let
  // the import proceed, so the spec fails with the original, nameable
  // ReferenceError instead of timing out with no message.
  const { defines, elapsed } = await runWait(200);
  assert.equal(defines, "undefined");
  assert.ok(elapsed >= 200, `gave up before its deadline, at ${elapsed}ms`);
  assert.ok(elapsed < 1_000, `overshot its deadline: ${elapsed}ms`);
});

test("the native loader waits for Vite before importing the requested source", async () => {
  // Return a value only after the first read. A premature module evaluation
  // would capture undefined for the lifetime of the import.
  let reads = 0;
  Object.defineProperty(globalThis, "__SVELTEKIT_APP_VERSION__", {
    configurable: true,
    get: () => (++reads > 1 ? "ready" : undefined),
  });
  const specifier =
    "data:text/javascript,export default globalThis.__SVELTEKIT_APP_VERSION__";
  const url = new URL(".." + devSourceModuleLoader(specifier), import.meta.url);
  try {
    assert.equal((await import(url)).source.default, "ready");
    assert.equal(typeof DEV_DEFINES_TIMEOUT_MS, "number");
  } finally {
    delete globalThis.__SVELTEKIT_APP_VERSION__;
  }
});

test("no browser spec imports an app source module the unguarded way", async () => {
  // The whole point is that the guarded loader is the ONLY way in. A spec that
  // re-adds a bare `import('/src/...')` gets the old intermittent
  // ReferenceError back, and nothing else in CI would notice -- it fails on
  // some other branch, weeks later, as ambient noise.
  const files = (await readdir(browserDir)).filter((name) =>
    /\.(spec|test)\.ts$/.test(name),
  );
  assert.ok(files.length > 30, `only found ${files.length} browser specs`);

  const offenders = [];
  for (const name of files) {
    const source = await readFile(
      new URL(name, `file://${browserDir}`),
      "utf8",
    );
    if (
      /import\s*\(\s*['"`]\/src\//.test(source) ||
      source.includes("new Function(")
    )
      offenders.push(name);
  }
  assert.deepEqual(
    offenders,
    [],
    `these specs import an app source module without waiting for Vite's dev defines; ` +
      `use the loaders in tests/browser/dev-source-module.ts instead: ${offenders.join(", ")}`,
  );
});
