// A missing username or thumbnail must not be stringified into a URL.
// `/${null}` is "/null" and srcset="null" is a directory-relative request.
// Issue #1324 (the crawler's `/free2z/null`) stays open; this pins the
// emitters that turn a missing value into that string.
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { profilePath } from "../src/lib/profile-path.ts";
import {
  memberPageTarget,
  thumbnailSrcSet,
} from "../../../react/free2z/src/components/nullableUrlAttribute.ts";

const svelteSrc = fileURLToPath(new URL("../src", import.meta.url));
const reactSrc = fileURLToPath(
  new URL("../../../react/free2z/src", import.meta.url),
);

const PROFILE_EMITTERS = [
  "routes/+page.svelte",
  "lib/components/ZpageCard.svelte",
  "lib/components/RelatedZpageCard.svelte",
  "lib/components/CreatorSearchResultCard.svelte",
  "routes/account/blocks/+page.svelte",
  "lib/components/layout/MobileNavMenu.svelte",
  "routes/[username]/[vanity]/+page.svelte",
  "routes/article/[id]/+page.svelte",
  "routes/[username]/dashboard/billing/+page.svelte",
  "lib/components/comments/CommentCard.svelte",
  "lib/components/converse/ConversePost.svelte",
  "lib/components/CreatorCard.svelte",
  "lib/components/MobileFeed.svelte",
  "lib/components/stream/LiveStreamPage.svelte",
  "lib/components/stream/LiveStreamViewer.svelte",
  "routes/+layout.svelte",
  "lib/components/settings/SecuritySettings.svelte",
];

function walk(dir) {
  const files = [];
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) files.push(...walk(path));
    else files.push(path);
  }
  return files;
}

test("a missing username does not stringify to /null or /undefined", () => {
  for (const missing of [null, undefined, "", "   "]) {
    const bug = `/${missing}`;
    assert.equal(profilePath(missing), null, JSON.stringify(missing));
    assert.notEqual(profilePath(missing), bug);
    assert.notEqual(profilePath(missing), "/null");
    assert.notEqual(profilePath(missing), "/undefined");
  }

  assert.equal(profilePath("alice"), "/alice");
  assert.equal(
    profilePath("alice", "dashboard/notifications"),
    "/alice/dashboard/notifications",
  );
  // A present username is not rewritten, even when it spells the sentinel.
  assert.equal(profilePath("null"), "/null");
  assert.equal(profilePath("."), null);
  assert.equal(profilePath(".."), null);
  assert.equal(profilePath("a/b"), null);
  assert.equal(profilePath("alice", "../dashboard"), null);
});

test("a missing thumbnail does not stringify to srcset null", () => {
  assert.equal(`${null}`, "null");
  assert.equal(`${undefined}`, "undefined");
  for (const missing of [null, undefined, "", "   ", "null", "undefined"]) {
    const srcSet = thumbnailSrcSet(missing);
    assert.equal(srcSet, undefined, JSON.stringify(missing));
    assert.notEqual(srcSet, "null");
    assert.notEqual(srcSet, "undefined");
  }
  assert.equal(thumbnailSrcSet("/uploadz/thumb.jpg"), "/uploadz/thumb.jpg");
  assert.equal(
    thumbnailSrcSet("https://cdn.example/thumb.jpg"),
    "https://cdn.example/thumb.jpg",
  );
});

test("a null or empty member page is not a navigation target", () => {
  for (const missing of [null, undefined, "", "   ", "null", "undefined"]) {
    const target = memberPageTarget(missing);
    assert.equal(target, null, JSON.stringify(missing));
    assert.notEqual(target, "null");
    assert.notEqual(target, `${missing}`);
  }
  assert.equal(memberPageTarget("/alice/page"), "/alice/page");
  assert.equal(
    memberPageTarget("https://free2z.cash/alice/page"),
    "https://free2z.cash/alice/page",
  );
  assert.equal(memberPageTarget("//evil.example/page"), null);
});

test("profile href emitters use profilePath instead of stringifying", () => {
  for (const relative of PROFILE_EMITTERS) {
    const source = readFileSync(join(svelteSrc, relative), "utf8");
    assert.match(source, /profilePath\(/, relative);
    assert.doesNotMatch(source, /href="\/\{/, relative);
    assert.doesNotMatch(source, /href=\{"\/" \+/, relative);
  }
});

test("no Svelte or classic source stringifies null into href or srcSet", () => {
  const forbidden = [
    /href="\/\{/,
    /href=\{"\/" \+/,
    /srcSet=\{`\$\{/,
    /navigate\(`\$\{props\.memberPage\}`\)/,
    /encodeURIComponent\(\$currentUser\?\.username \|\| ""\)/,
    /encodeURIComponent\(creator\?\.username \|\| ""\)/,
  ];
  const files = [...walk(svelteSrc), ...walk(reactSrc)].filter((path) =>
    /\.(svelte|tsx|ts)$/.test(path),
  );
  for (const path of files) {
    const source = readFileSync(path, "utf8");
    for (const pattern of forbidden) {
      assert.equal(pattern.test(source), false, `${path} matches ${pattern}`);
    }
  }

  const imageList = readFileSync(
    join(reactSrc, "components/FileImageListItem.tsx"),
    "utf8",
  );
  const subscribe = readFileSync(
    join(reactSrc, "components/SubscribeToCreator.tsx"),
    "utf8",
  );
  assert.match(imageList, /thumbnailSrcSet\(file\.thumbnail\)/);
  assert.match(imageList, /srcSet=\{thumbnail\}/);
  assert.doesNotMatch(imageList, /srcSet=\{`\$\{file\.thumbnail\}`\}/);
  assert.match(subscribe, /memberPageTarget\(props\.memberPage\)/);
});
