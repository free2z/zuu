// Move every inline script of the built site into a file of the site.
//
//   node scripts/external-scripts.mjs docsbuild   # runs after `npm run build`
//
// The site is served with `script-src 'self'`, which runs script files of this
// site and no inline script. Docusaurus writes its theme script inline, and it
// has no option to change that. A blocking file at the same place in the page
// still sets the theme before the first paint. The file name is a hash of the
// content, so all pages share one file.
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const SCRIPT = /<script\b([^>]*)>([\s\S]*?)<\/script\s*>/gi;
const DIRECTORY = "assets/js";

// A script of any other type (JSON-LD) is data, which the policy leaves alone.
function isInlineCode(attributes) {
  const type = attributes.match(/\stype\s*=\s*["']?([^"'\s>]*)/i)?.[1] ?? "";
  return (
    !/\ssrc\s*=/i.test(attributes) &&
    /^(|module|(text|application)\/javascript)$/i.test(type)
  );
}

/** Returns the page with each inline script replaced by `save(code)`. */
export function moveInlineScripts(html, save) {
  return html.replace(SCRIPT, (tag, attributes, code) =>
    isInlineCode(attributes)
      ? `<script${attributes} src="${save(code)}"></script>`
      : tag,
  );
}

/** Counts opening tags, so a script the pattern above misses is still found. */
export function countInlineScripts(html) {
  return [...html.matchAll(/<script\b([^>]*)>/gi)].filter(([, attributes]) =>
    isInlineCode(attributes),
  ).length;
}

export function externalizeBuild(root, baseUrl) {
  const files = new Map();
  const save = (code) => {
    const hash = createHash("sha256").update(code).digest("hex").slice(0, 16);
    const name = `${DIRECTORY}/inline-${hash}.js`;
    files.set(name, code);
    return baseUrl + name;
  };

  const pages = readdirSync(root, { recursive: true })
    .filter((name) => name.endsWith(".html"))
    .map((name) => join(root, name));
  if (!pages.length) throw new Error(`no built pages in ${root}`);
  for (const page of pages) {
    const html = readFileSync(page, "utf8");
    const moved = moveInlineScripts(html, save);
    if (countInlineScripts(moved)) throw new Error(`inline script left in ${page}`);
    if (moved !== html) writeFileSync(page, moved);
  }

  mkdirSync(join(root, DIRECTORY), { recursive: true });
  for (const [name, code] of files) writeFileSync(join(root, name), code);
  return { pages: pages.length, files: [...files.keys()] };
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { baseUrl } = createRequire(import.meta.url)("../docusaurus.config.js");
  const { pages, files } = externalizeBuild(resolve(process.argv[2]), baseUrl);
  console.log(`${pages} pages use ${files.length} script file(s): ${files.join(", ")}`);
}
