import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { externalizeBuild, hasInlineScript, moveInlineScripts } from "./external-scripts.mjs";

test("inline code moves to a file and keeps its place, order and attributes", () => {
  const saved = [];
  const save = (code) => `/docs/${saved.push(code)}.js`;
  const html =
    '<head><script src="/docs/main.js" defer></script></head>' +
    '<body><script>a("<b>")</script><script type="module">b()</script><p>x</p></body>';
  assert.equal(
    moveInlineScripts(html, save),
    '<head><script src="/docs/main.js" defer></script></head>' +
      '<body><script src="/docs/1.js"></script>' +
      '<script type="module" src="/docs/2.js"></script><p>x</p></body>',
  );
  assert.deepEqual(saved, ['a("<b>")', "b()"]);
});

test("structured data stays in the page", () => {
  const html = '<script data-rh="true" type="application/ld+json">{"a":1}</script>';
  assert.equal(moveInlineScripts(html, assert.fail), html);
  assert.equal(hasInlineScript(html), false);
});

test("attributes are read as a browser reads them", () => {
  const saved = [];
  const save = (code) => `/docs/${saved.push(code)}.js`;
  for (const [html, moved] of [
    ['<script data-a="1 > 0">a()</script>', '<script data-a="1 > 0" src="/docs/1.js"></script>'],
    ["<script data-a='x src=y'>b()</script>", "<script data-a='x src=y' src=\"/docs/2.js\"></script>"],
    ['<script type="text/ecmascript">c()</script>', '<script type="text/ecmascript" src="/docs/3.js"></script>'],
    ["<SCRIPT async>d()</SCRIPT >", '<script async src="/docs/4.js"></script>'],
    ["<script src=/docs/main.js></script>", "<script src=/docs/main.js></script>"],
  ]) {
    assert.equal(moveInlineScripts(html, save), moved);
    assert.equal(hasInlineScript(moved), false);
  }
  assert.deepEqual(saved, ["a()", "b()", "c()", "d()"]);
});

test("a build ends with no inline code and one file per distinct script", () => {
  const root = mkdtempSync(join(tmpdir(), "free2z-docs-scripts-"));
  try {
    mkdirSync(join(root, "legal"));
    for (const page of ["index.html", "legal/index.html"]) {
      writeFileSync(join(root, page), "<body><script>theme()</script></body>");
    }
    const { pages, files } = externalizeBuild(root, "/docs/");
    assert.equal(pages, 2);
    assert.equal(files.length, 1);
    assert.deepEqual(readdirSync(join(root, "assets/js")).map((name) => `assets/js/${name}`), files);
    assert.equal(readFileSync(join(root, files[0]), "utf8"), "theme()");
    for (const page of ["index.html", "legal/index.html"]) {
      const html = readFileSync(join(root, page), "utf8");
      assert.equal(hasInlineScript(html), false);
      assert.ok(html.includes(`<script src="/docs/${files[0]}"></script>`));
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a script that cannot be moved fails the build", () => {
  const root = mkdtempSync(join(tmpdir(), "free2z-docs-scripts-"));
  try {
    writeFileSync(join(root, "index.html"), "<script>never closed");
    assert.throws(() => externalizeBuild(root, "/docs/"), /inline script left in/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
