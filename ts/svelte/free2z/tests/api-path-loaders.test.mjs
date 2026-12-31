import assert from "node:assert/strict";
import { after, before, mock, test } from "node:test";
import { createServer } from "vite";

// The loaders and clients that place a route parameter in an API path, against
// the real modules: a legitimate name is encoded exactly once, and a parameter
// that is not one segment is the route's own 404 with no backend request.

const API = "https://api.free2z.test";
const UUID = "0f7e1a2b-3c4d-4e6f-8a8b-9c0d1e2f3a4b";
const previousApiBase = process.env.PRIVATE_API_BASE_URL;

/** Names the API can hold, with their one encoding. */
const NAMES = [
  ["alice.smith", "alice.smith"],
  ["100%", "100%25"],
  ["two words", "two%20words"],
  ["жук", "%D0%B6%D1%83%D0%BA"],
];
/** Decoded parameters that are not one segment. */
const REFUSED = ["..", ".", "%2e%2e", "a/b", "a%2Fb", "../a?b=c"];

let vite;
let load;

before(async () => {
  process.env.PRIVATE_API_BASE_URL = API;
  vite = await createServer({
    appType: "custom",
    logLevel: "silent",
    server: { hmr: false, middlewareMode: true },
  });
  load = async (route) =>
    (await vite.ssrLoadModule(`/src/routes/${route}`)).load;
});

after(async () => {
  await vite?.close();
  if (previousApiBase === undefined) delete process.env.PRIVATE_API_BASE_URL;
  else process.env.PRIVATE_API_BASE_URL = previousApiBase;
});

function pageEvent(
  params,
  respond = () => new Response("{}", { status: 404 }),
) {
  const calls = [];
  const url = new URL("https://free2z.cash/page");
  return {
    calls,
    params,
    url,
    request: new Request(url),
    cookies: { get: () => undefined },
    locals: { locale: "en" },
    route: { id: null },
    isDataRequest: true,
    setHeaders: () => {},
    fetch: async (input) => {
      calls.push(String(input));
      return respond(String(input));
    },
  };
}

async function thrownStatus(run) {
  try {
    await run();
  } catch (thrown) {
    return thrown?.status;
  }
  return null;
}

const ROUTES = [
  {
    name: "profile",
    file: "[username]/+page.server.ts",
    params: (value) => ({ username: value }),
    path: (segment) => `/api/creator/${segment}/`,
  },
  {
    name: "article by vanity",
    file: "[username]/[vanity]/+page.server.ts",
    params: (value) => ({ username: "skylar", vanity: value }),
    path: (segment) => `/api/zpage/${segment}/?lang=en`,
  },
  {
    name: "legacy article",
    file: "[username]/zpage/[slug]/+page.server.ts",
    params: (value) => ({ username: "skylar", slug: value }),
    path: (segment) => `/api/zpage/${segment}/`,
  },
  {
    name: "live viewer",
    file: "live/[username]/+page.server.ts",
    params: (value) => ({ username: value }),
    path: (segment) => `/api/creator/${segment}/`,
  },
  {
    name: "broadcast viewer",
    file: "[username]/broadcast/+page.server.ts",
    params: (value) => ({ username: value }),
    path: (segment) => `/api/creator/${segment}/`,
  },
];

for (const { name, file, params, path } of ROUTES) {
  test(`${name}: the parameter fills one segment, encoded once`, async () => {
    const run = await load(file);
    for (const [value, segment] of NAMES) {
      const event = pageEvent(params(value));
      assert.equal(await thrownStatus(() => run(event)), 404);
      assert.equal(event.calls[0], API + path(segment));
    }
  });

  test(`${name}: any other parameter is a 404 without a request`, async () => {
    const run = await load(file);
    for (const value of REFUSED) {
      const event = pageEvent(params(value));
      assert.equal(await thrownStatus(() => run(event)), 404, value);
      assert.deepEqual(event.calls, [], value);
    }
  });
}

test("conversation: the UUID and every ancestor fill one segment", async () => {
  const run = await load("converse/[uuid]/+page.server.ts");
  const parent = UUID.replace(/^0/, "1");
  const event = pageEvent({ uuid: UUID }, (url) =>
    Response.json({
      uuid: url.split("/")[5],
      parent: url.includes(UUID) ? parent : null,
      content: "",
    }),
  );
  await run(event);
  assert.deepEqual(event.calls, [
    `${API}/api/comments/${UUID}/`,
    `${API}/api/comments/${parent}/`,
  ]);

  for (const uuid of REFUSED) {
    const refused = pageEvent({ uuid });
    assert.equal(await thrownStatus(() => run(refused)), 404, uuid);
    assert.deepEqual(refused.calls, [], uuid);
  }

  // Any other segment stays this route's question and this route's 404; it is
  // never read as `/{username}/{vanity}`.
  const unknown = pageEvent({ uuid: "not-a-uuid" });
  assert.equal(await thrownStatus(() => run(unknown)), 404);
  assert.deepEqual(unknown.calls, [`${API}/api/comments/not-a-uuid/`]);
});

test("conversation: an ancestor that is not one segment is not requested", async () => {
  mock.method(console, "error", () => {});
  try {
    const run = await load("converse/[uuid]/+page.server.ts");
    const event = pageEvent({ uuid: UUID }, () =>
      Response.json({ uuid: UUID, parent: "../creator/a", content: "" }),
    );
    assert.equal(await thrownStatus(() => run(event)), 503);
    assert.deepEqual(event.calls, [`${API}/api/comments/${UUID}/`]);
  } finally {
    mock.restoreAll();
  }
});

test("social card: an identifier that is not one segment is a 400", async () => {
  const { GET } = await vite.ssrLoadModule(
    "/src/routes/og/zpage/[id].png/+server.ts",
  );
  for (const id of REFUSED) {
    const event = pageEvent({ id });
    assert.equal((await GET(event)).status, 400, id);
    assert.deepEqual(event.calls, [], id);
  }
  const event = pageEvent({ id: "alice.smith" });
  await GET(event);
  assert.equal(event.calls[0], `${API}/api/zpage/alice.smith/`);
});

// The routes below go through the generated clients, which use global `fetch`.
async function withGlobalFetch(run, respond) {
  const calls = [];
  mock.method(globalThis, "fetch", async (input) => {
    calls.push(String(input));
    return respond(String(input));
  });
  mock.method(console, "error", () => {});
  try {
    const status = await thrownStatus(run);
    return { calls, status };
  } finally {
    mock.restoreAll();
  }
}
const notFound = () =>
  new Response("{}", {
    status: 404,
    headers: { "content-type": "application/json" },
  });

test("article by address: encoded once by the client, or a 404 with no request", async () => {
  const run = await load("article/[id]/+page.server.ts");
  for (const [value, segment] of NAMES) {
    const { calls, status } = await withGlobalFetch(
      () => run(pageEvent({ id: value })),
      notFound,
    );
    assert.equal(status, 404);
    assert.deepEqual(calls, [`${API}/api/zpage/${segment}/?lang=en`]);
  }
  for (const id of ["", ...REFUSED]) {
    const { calls, status } = await withGlobalFetch(
      () => run(pageEvent({ id })),
      notFound,
    );
    assert.equal(status, 404, id);
    assert.deepEqual(calls, [], id);
  }
});

test("topic hub: a non-ASCII slug is encoded once by the client", async () => {
  const run = await load("tag/[slug]/+page.server.ts");
  const { calls, status } = await withGlobalFetch(
    () => run(pageEvent({ slug: "жук" })),
    notFound,
  );
  assert.equal(status, 404);
  assert.deepEqual(calls, [`${API}/api/tagging/hub/%D0%B6%D1%83%D0%BA`]);
});

test("generated clients: two arguments fill two segments, and a refusal sends nothing", async () => {
  const { dyteRetrieve } = await vite.ssrLoadModule(
    "/src/lib/api/dyte/dyte.ts",
  );
  const { getCreatorRetrieveQueryKey } = await vite.ssrLoadModule(
    "/src/lib/api/creator/creator.ts",
  );
  const { calls } = await withGlobalFetch(
    () => dyteRetrieve("alice.smith%", "ppv", { baseURL: API }),
    notFound,
  );
  assert.deepEqual(calls, [`${API}/api/dyte/alice.smith%25/ppv`]);

  for (const value of REFUSED) {
    const refused = await withGlobalFetch(
      async () => dyteRetrieve(value, "ppv", { baseURL: API }),
      notFound,
    );
    assert.equal(refused.status, 404, value);
    assert.deepEqual(refused.calls, [], value);
  }
  // A disabled query builds its key before it has an argument.
  assert.deepEqual(getCreatorRetrieveQueryKey(""), ["/api/creator//"]);
});

test("hand-written zPage client: the identifier fills one segment", async () => {
  const { deleteZPage, fetchZPage, fetchZPageValidator, updateZPage } =
    await vite.ssrLoadModule("/src/lib/api/zpage.ts");
  const requests = [
    [(id) => fetchZPage(id), ""],
    [(id) => updateZPage({ free2zaddr: id }), ""],
    [(id) => deleteZPage(id), ""],
    [(id) => fetchZPageValidator(id), "?mine=true"],
  ];
  for (const [request, query] of requests) {
    const { calls } = await withGlobalFetch(() => request("50%off"), notFound);
    assert.deepEqual(calls, [`/api/zpage/50%25off/${query}`]);
    for (const id of REFUSED) {
      const refused = await withGlobalFetch(() => request(id), notFound);
      assert.deepEqual(refused.calls, [], id);
    }
  }
});

test("translation jobs: the address is encoded once by the client", async () => {
  const { listTranslationJobs } = await vite.ssrLoadModule(
    "/src/lib/api/zpage-translations.ts",
  );
  const { calls } = await withGlobalFetch(
    () => listTranslationJobs("50%off"),
    notFound,
  );
  assert.equal(calls.length, 1);
  assert.equal(new URL(calls[0]).pathname, "/api/zpage/50%25off/translations/");
});
