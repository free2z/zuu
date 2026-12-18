// Unit guards for the broadcaster's live 2Z usage counter (#1418).
//
// The browser spec proves the host view renders it; this pins what the loop
// and the parser decide: exact decimal text in and out, one request at a time,
// no requests from a hidden tab, and no late result after teardown.
import assert from "node:assert/strict";
import test from "node:test";

import {
  BROADCAST_USAGE_POLL_MS,
  broadcastRatePerMinute,
  parseBroadcastUsage,
  pollBroadcastUsage,
} from "../src/lib/utils/broadcast-usage.ts";
import { formatTuzisExact } from "../src/lib/utils/format-tuzis.ts";

const AS_OF = "2026-12-14T12:00:00Z";
const available = (amount_2z) => ({
  amount_2z,
  complete: false,
  as_of: AS_OF,
  status: "available",
});
const flush = async () => {
  for (let i = 0; i < 5; i++) await Promise.resolve();
};

test("keeps the server's exact decimal text, never a float", () => {
  for (const amount of [
    "0.000",
    "0.750",
    "0.001",
    "40.125",
    "12345678901234.999",
  ]) {
    assert.deepEqual(parseBroadcastUsage(available(amount)), {
      status: "available",
      amount,
      asOf: AS_OF,
    });
  }
  // 2^53/1000 territory: a Number() round-trip would already change a digit.
  assert.equal(
    formatTuzisExact(
      parseBroadcastUsage(available("9007199254740.993")).amount,
      "en-US",
    ),
    "9,007,199,254,740.993",
  );
});

test("rejects malformed or negative amounts instead of guessing", () => {
  for (const amount of [0.75, 3, "-1", "1e3", "0.7500", "", ".5", " 1", null]) {
    assert.equal(parseBroadcastUsage(available(amount)), null, String(amount));
  }
  assert.equal(
    parseBroadcastUsage({ ...available("1"), as_of: "never" }),
    null,
  );
  assert.equal(
    parseBroadcastUsage({ ...available("1"), status: "final" }),
    null,
  );
  assert.equal(parseBroadcastUsage(null), null);
  assert.deepEqual(
    parseBroadcastUsage({
      amount_2z: null,
      complete: false,
      as_of: AS_OF,
      status: "unavailable",
    }),
    { status: "unavailable" },
  );
});

test("usage is formatted exactly: milli-2Z kept, trailing zeros trimmed", () => {
  const fmt = (v) => formatTuzisExact(v, "en-US");
  assert.equal(fmt("0.750"), "0.75");
  assert.equal(fmt("0.125"), "0.125");
  assert.equal(fmt("0.001"), "0.001");
  assert.equal(fmt("3.000"), "3");
  assert.equal(fmt("0.000"), "0");
  assert.equal(fmt("1234.500"), "1,234.5");
  assert.equal(formatTuzisExact("1234.125", "de-DE"), "1.234,125");
  assert.equal(fmt("nonsense"), "—");
});

test("the rate is n/2 2Z per minute in exact text", () => {
  assert.equal(broadcastRatePerMinute(0), null);
  assert.equal(broadcastRatePerMinute(-1), null);
  assert.equal(broadcastRatePerMinute(1.5), null);
  assert.equal(broadcastRatePerMinute(1), "0.5");
  assert.equal(broadcastRatePerMinute(2), "1");
  assert.equal(broadcastRatePerMinute(7), "3.5");
  assert.equal(broadcastRatePerMinute(9007199254740991), "4503599627370495.5");
});

function visibility(hidden = false) {
  const target = new EventTarget();
  target.hidden = hidden;
  target.set = (value) => {
    target.hidden = value;
    target.dispatchEvent(new Event("visibilitychange"));
  };
  return target;
}

test("polls single-flight at a slow interval and drops a late result after stop", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const calls = [];
  const views = [];
  let resolve;
  const poll = pollBroadcastUsage(
    (signal) => {
      calls.push(signal);
      return new Promise((r) => (resolve = r));
    },
    (v) => views.push(v),
    visibility(),
  );
  assert.equal(calls.length, 1);
  await poll.refresh(); // overlapping refresh is ignored
  assert.equal(calls.length, 1);
  resolve(available("0.250"));
  await flush();
  assert.deepEqual(views.at(-1), {
    usage: { status: "available", amount: "0.250", asOf: AS_OF },
    error: false,
  });

  t.mock.timers.tick(BROADCAST_USAGE_POLL_MS - 1);
  assert.equal(calls.length, 1);
  t.mock.timers.tick(1);
  assert.equal(calls.length, 2);

  const before = views.length;
  poll.stop();
  assert.equal(calls[1].aborted, true);
  resolve(available("9.000"));
  await flush();
  assert.equal(views.length, before);
  t.mock.timers.tick(BROADCAST_USAGE_POLL_MS * 10);
  assert.equal(calls.length, 2);
});

test("a failed refresh keeps the last good value, flags it, and backs off", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const replies = [
    available("1.500"),
    new Error("503"),
    available("oops"),
    available("2.000"),
  ];
  const views = [];
  let calls = 0;
  const poll = pollBroadcastUsage(
    async () => {
      const reply = replies[calls++];
      if (reply instanceof Error) throw reply;
      return reply;
    },
    (v) => views.push(v),
    visibility(),
  );
  t.after(() => poll.stop());
  await flush();
  assert.equal(views.at(-1).usage.amount, "1.500");

  t.mock.timers.tick(BROADCAST_USAGE_POLL_MS);
  await flush();
  assert.deepEqual(views.at(-1), {
    usage: { status: "available", amount: "1.500", asOf: AS_OF },
    error: true,
  });

  // First failure backs off to the normal interval, the second to double.
  t.mock.timers.tick(BROADCAST_USAGE_POLL_MS);
  await flush();
  assert.equal(calls, 3);
  assert.equal(
    views.at(-1).error,
    true,
    "a malformed payload is a failed refresh",
  );
  t.mock.timers.tick(BROADCAST_USAGE_POLL_MS);
  await flush();
  assert.equal(calls, 3);
  t.mock.timers.tick(BROADCAST_USAGE_POLL_MS);
  await flush();
  assert.equal(calls, 4);
  assert.deepEqual(views.at(-1), {
    usage: { status: "available", amount: "2.000", asOf: AS_OF },
    error: false,
  });
});

test("a hidden tab makes no requests and refreshes as soon as it is visible", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const page = visibility(true);
  let calls = 0;
  const poll = pollBroadcastUsage(
    async () => {
      calls++;
      return available("0.500");
    },
    () => {},
    page,
  );
  t.after(() => poll.stop());
  await flush();
  t.mock.timers.tick(BROADCAST_USAGE_POLL_MS * 5);
  await flush();
  assert.equal(calls, 0);
  page.set(false);
  await flush();
  assert.equal(calls, 1);
  poll.stop();
  page.set(true);
  page.set(false);
  await flush();
  assert.equal(calls, 1, "a stopped poll ignores visibility changes");
});

test("only the host dashboard mounts the usage counter, and only while broadcasting", async () => {
  const { readdirSync, readFileSync } = await import("node:fs");
  const { join } = await import("node:path");
  const { fileURLToPath } = await import("node:url");
  const src = fileURLToPath(new URL("../src/", import.meta.url));
  const importers = [];
  const walk = (dir) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name);
      if (entry.isDirectory()) walk(path);
      else if (/\.(svelte|ts|js)$/.test(entry.name)) {
        if (/import\s+HostBroadcastUsage\b/.test(readFileSync(path, "utf8")))
          importers.push(path.slice(src.length));
      }
    }
  };
  walk(src);
  // Viewers (LiveStreamPage/LiveStreamViewer, private rooms) never get it.
  assert.deepEqual(importers, [
    "routes/[username]/dashboard/stream/+page.svelte",
  ]);
  const page = readFileSync(join(src, importers[0]), "utf8");
  assert.match(
    page,
    /\{#if seatState === "live" && streamType === "broadcast"\}\s*<HostBroadcastUsage\s/,
  );
});
