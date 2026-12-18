// The /following feed (#50): `GET /api/zpage/?following=true`, keyset-paged.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import test from "node:test";

import {
  FOLLOWING_PAGE_SIZE,
  cursorFromNext,
  followingHref,
  parseFollowingCursor,
} from "../src/lib/following.js";

const params = (qs) => new URLSearchParams(qs);
const read = (relative) =>
  readFileSync(
    fileURLToPath(new URL(`../${relative}`, import.meta.url)),
    "utf8",
  );

// What pagination.py `_encode_cursor` emits: unpadded URL-safe base64.
const ISSUED = Buffer.from(
  JSON.stringify({
    v: 1,
    ordering: "publication_order",
    position: ["2026-12-14T10:00:00+00:00", 42],
  }),
)
  .toString("base64url")
  .replace(/=+$/, "");

test("page 1 has no cursor", () => {
  assert.equal(parseFollowingCursor(params("")), null);
  assert.equal(parseFollowingCursor(null), null);
});

test("an issued cursor round-trips through the route", () => {
  assert.equal(parseFollowingCursor(params(`cursor=${ISSUED}`)), ISSUED);
  assert.equal(
    followingHref({ cursor: ISSUED }),
    `/following?cursor=${ISSUED}`,
  );
  assert.equal(
    parseFollowingCursor(
      new URL(followingHref({ cursor: ISSUED }), "http://x").searchParams,
    ),
    ISSUED,
  );
});

test("anything that cannot be an issued cursor is dropped, not forwarded", () => {
  for (const bad of ["a+b", "a/b", "a=b", "<script>", "x".repeat(1025), " "]) {
    assert.equal(
      parseFollowingCursor(
        params(new URLSearchParams({ cursor: bad }).toString()),
      ),
      null,
      bad,
    );
  }
});

test("only the cursor token is taken from the API's next link", () => {
  const next = `https://api.example.test/api/zpage/?following=true&page_size=12&pagination=cursor&cursor=${ISSUED}`;
  assert.equal(cursorFromNext(next), ISSUED);
  assert.equal(cursorFromNext(null), null);
  assert.equal(cursorFromNext(""), null);
  assert.equal(
    cursorFromNext("https://api.example.test/api/zpage/?page=2"),
    null,
  );
  assert.equal(cursorFromNext("http://[bad"), null);
});

test("page 1 has a canonical href with no query", () => {
  assert.equal(followingHref(), "/following");
  assert.equal(followingHref({ cursor: null }), "/following");
});

test("page size divides evenly into the 2/3-column grid", () => {
  assert.equal(FOLLOWING_PAGE_SIZE % 6, 0);
});

test("the server load asks for the keyset following feed and is private", () => {
  const load = read("src/routes/following/+page.server.ts");
  assert.match(load, /following:\s*true/);
  assert.match(load, /pagination:\s*"cursor"/);
  assert.doesNotMatch(load, /\bpage:\s/, "page numbers are refused upstream");
  assert.match(load, /"private, no-cache"/);
  assert.match(load, /loginDestination\(here\)/, "anonymous visitors sign in");
});
