import { readFile, writeFile } from "node:fs/promises";
import { parse } from "yaml";
const source = new URL(
  "../../../../py/free2z/dj/free2z/openapi/f2z.yaml",
  import.meta.url,
);
const target = new URL("../schema.json", import.meta.url);
const expected =
  JSON.stringify(parse(await readFile(source, "utf8")), null, 2) + "\n";
if (process.argv.includes("--check")) {
  if ((await readFile(target, "utf8")) !== expected)
    throw new Error(
      "Bundled API schema differs from py/free2z/dj/free2z/openapi/f2z.yaml: " +
        "run `npm run schema:update --prefix ts/free2z/mcp` from the repository root " +
        "and commit schema.json (after a merge conflict, take either side and regenerate)",
    );
} else await writeFile(target, expected);
