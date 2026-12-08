import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let server;
let schema;
let render;
let Indicator;
let createAppQueryClient;
let releaseSsrQueryClient;

before(async () => {
  server = await createServer({
    appType: "custom",
    logLevel: "silent",
    server: { hmr: false, middlewareMode: true },
  });
  ({ liveStatusResponseSchema: schema } = await server.ssrLoadModule(
    "/src/lib/services/stream.ts",
  ));
  ({ render } = await server.ssrLoadModule("svelte/server"));
  ({ createAppQueryClient, releaseSsrQueryClient } = await server.ssrLoadModule(
    "/src/lib/query-client.ts",
  ));
  Indicator = (await server.ssrLoadModule("/tests/fixtures/live-status/Indicator.svelte")).default;
});

after(async () => server?.close());

function payload(counts) {
  const types = ["broadcast", "ppv", "subscribers-only"];
  return Object.fromEntries(counts.map((count, index) => [types[index], {
    meeting_type: types[index], participants: count,
  }]));
}

for (const counts of [[null], [null, 3], [2, null]]) {
  test(`unknown participant count survives schema and LIVE display: ${JSON.stringify(counts)}`, () => {
    const status = schema.parse(payload(counts));
    assert.equal(status.is_live, true);
    assert.equal(status.participant_count, null);
    assert.deepEqual(status.streams.map((stream) => stream.participant_count), counts);
    const client = createAppQueryClient();
    try {
      const html = render(Indicator, { props: { client, initialStatus: status } }).body;
      assert.match(html, /viewer count unavailable/);
      assert.doesNotMatch(html, /with \d+ viewers?/);
    } finally {
      releaseSsrQueryClient(client);
    }
  });
}

test("confirmed counts are summed exactly and an empty response stays offline", () => {
  const status = schema.parse(payload([2, 3]));
  assert.equal(status.participant_count, 5);
  const client = createAppQueryClient();
  try {
    const html = render(Indicator, { props: { client, initialStatus: status } }).body;
    assert.match(html, /with 5 viewers/);
    assert.doesNotMatch(html, /viewer count unavailable/);
  } finally {
    releaseSsrQueryClient(client);
  }
  assert.deepEqual(schema.parse({}), { is_live: false, participant_count: 0, streams: [] });
});
