import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { cp, mkdtemp, mkdir, readFile, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { PNG } from "pngjs";
import { StoreContractError, validateStoreContract } from "./store-contract.mjs";
import { renderInCaptureContainer, verifyStoreRender } from "./store-render-equivalence.mjs";
import { CAPTURE_CONFIG_PATH, CAPTURE_IMAGE, CAPTURE_INPUTS, CAPTURE_RECORD_PATH, ScreenshotContractError, computeCaptureContractDigest, computeCaptureSourceDigest } from "./store-screenshot-contract.mjs";
import "./store-screenshot-contract.node-test.mjs";

const projectRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");

async function fixture() {
  const parent = await mkdtemp(resolve(tmpdir(), "zuuli-store-contract-"));
  const root = resolve(parent, "zuuli");
  await mkdir(root);
  await mkdir(resolve(root, "assets"), { recursive: true });
  await cp(resolve(projectRoot, "store"), resolve(root, "store"), { recursive: true });
  await cp(resolve(projectRoot, "assets/store"), resolve(root, "assets/store"), { recursive: true });
  await cp(resolve(projectRoot, "release.json"), resolve(root, "release.json"));
  for (const input of CAPTURE_INPUTS) {
    const destination = resolve(root, input);
    await mkdir(dirname(destination), { recursive: true });
    await cp(resolve(projectRoot, input), destination, { recursive: true });
  }
  return root;
}

const GIT_FIXTURE_ENV = Object.freeze({
  GIT_CONFIG_COUNT: "4",
  GIT_CONFIG_KEY_0: "gc.auto",
  GIT_CONFIG_VALUE_0: "0",
  GIT_CONFIG_KEY_1: "maintenance.auto",
  GIT_CONFIG_VALUE_1: "false",
  GIT_CONFIG_KEY_2: "commit.gpgsign",
  GIT_CONFIG_VALUE_2: "false",
  GIT_CONFIG_KEY_3: "core.hooksPath",
  GIT_CONFIG_VALUE_3: "/dev/null",
  GIT_AUTHOR_NAME: "Store Contract",
  GIT_AUTHOR_EMAIL: "store-contract@example.invalid",
  GIT_COMMITTER_NAME: "Store Contract",
  GIT_COMMITTER_EMAIL: "store-contract@example.invalid",
});

async function git(cwd, args) {
  const output = [];
  await new Promise((accept, reject) => {
    const child = spawn("git", args, { cwd, env: { ...process.env, ...GIT_FIXTURE_ENV }, stdio: ["ignore", "pipe", "ignore"] });
    child.stdout.on("data", (chunk) => output.push(chunk));
    child.on("error", reject);
    child.on("exit", (code) => code === 0 ? accept() : reject(new Error(`git ${args[0]} failed`)));
  });
  return Buffer.concat(output).toString("utf8").trim();
}

async function removeFixture(root) {
  await rm(dirname(root), { recursive: true, force: true, maxRetries: 10 });
}

// Rebind a copied tree's capture provenance to a commit of its own render
// inputs, exactly as a real recapture does (commit source, point sourceSha at
// it, recompute digests). The PNGs, renderedText digests and every other
// record field stay the repository's. Current-source and publish validation
// then run end to end without depending on whether ordinary product work has
// moved the live tree past the recorded capture source (#1782).
async function rebindProvenance(root, sourceSha) {
  const config = JSON.parse(await readFile(resolve(root, CAPTURE_CONFIG_PATH), "utf8"));
  config.sourceSha = sourceSha;
  await writeJson(resolve(root, CAPTURE_CONFIG_PATH), config);
  const sourceDigest = await computeCaptureSourceDigest(root);
  const contractDigest = await computeCaptureContractDigest(root);
  const record = JSON.parse(await readFile(resolve(root, CAPTURE_RECORD_PATH), "utf8"));
  Object.assign(record, { sourceSha, sourceDigest, contractDigest });
  for (const entry of record.entries) Object.assign(entry, { sourceSha, sourceDigest });
  await writeJson(resolve(root, CAPTURE_RECORD_PATH), record);
  const value = await manifest(root);
  Object.assign(value.capturePolicy, { sourceSha, sourceDigest, contractDigest });
  for (const set of value.screenshotSets) for (const file of set.files) file.sourceSha = sourceSha;
  await writeJson(resolve(root, "store/manifest.json"), value);
}

async function currentSourceFixture() {
  const root = await fixture();
  const parent = dirname(root);
  await git(parent, ["init", "-q"]);
  await git(parent, ["add", "-A"]);
  await git(parent, ["commit", "-qm", "capture source"]);
  await rebindProvenance(root, await git(parent, ["rev-parse", "HEAD"]));
  return root;
}

async function manifest(root) {
  return JSON.parse(await readFile(resolve(root, "store/manifest.json"), "utf8"));
}

async function writeJson(path, value) {
  await writeFile(path, `${JSON.stringify(value, null, 2)}\n`);
}

async function rejectsCode(operation, code) {
  await assert.rejects(operation, (error) => error instanceof StoreContractError && error.code === code);
}

function crc32(bytes) {
  let crc = -1;
  for (const byte of bytes) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit += 1) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
  }
  return (crc ^ -1) >>> 0;
}

function insertTextChunk(png, text) {
  const type = Buffer.from("tEXt");
  const data = Buffer.from(`review\0${text}`);
  const chunk = Buffer.alloc(12 + data.length);
  chunk.writeUInt32BE(data.length, 0);
  type.copy(chunk, 4);
  data.copy(chunk, 8);
  chunk.writeUInt32BE(crc32(Buffer.concat([type, data])), 8 + data.length);
  return Buffer.concat([png.subarray(0, png.length - 12), chunk, png.subarray(png.length - 12)]);
}

test("the repository captured-media contract validates and publication fails closed", async () => {
  const result = await validateStoreContract({ root: projectRoot });
  assert.equal(result.phase, "captured");
  assert.equal(result.publicationReady, false);
  assert.deepEqual(result.screenshotSets.map(({ count }) => count), [4, 4, 4, 4, 4]);
  const manifest = JSON.parse(await readFile(resolve(projectRoot, "store/manifest.json"), "utf8"));
  assert.deepEqual(manifest.capturePolicy.blockedByIssues, [371, 373]);
  await rejectsCode(() => validateStoreContract({ root: projectRoot, publish: true }), "NOT_PUBLICATION_READY");
});

test("metadata must be canonical and within provider limits", async (t) => {
  const root = await fixture();
  t.after(() => rm(dirname(root), { recursive: true, force: true }));
  const applePath = resolve(root, "store/locales/en-US/apple.json");
  const apple = JSON.parse(await readFile(applePath, "utf8"));
  apple.name = "X".repeat(31);
  await writeJson(applePath, apple);
  await rejectsCode(() => validateStoreContract({ root }), "INVALID_METADATA");
  apple.name = "ZUULI";
  await writeFile(applePath, JSON.stringify(apple));
  await rejectsCode(() => validateStoreContract({ root }), "NONCANONICAL_JSON");
});

test("media hashes, dimensions, RGB encoding, and fixed contracts are authoritative", async (t) => {
  const root = await fixture();
  t.after(() => rm(dirname(root), { recursive: true, force: true }));
  const manifestPath = resolve(root, "store/manifest.json");
  const value = await manifest(root);
  value.brandMedia[1].sha256 = value.brandMedia[0].sha256;
  value.brandMedia[1].path = value.brandMedia[0].path;
  value.brandMedia[1].width = 1024;
  value.brandMedia[1].height = 1024;
  await writeJson(manifestPath, value);
  await rejectsCode(() => validateStoreContract({ root }), "INVALID_MANIFEST");

  const fresh = await manifest(projectRoot);
  const imagePath = resolve(root, fresh.brandMedia[0].path);
  const png = new PNG({ width: 3, height: 2 });
  png.data.fill(255);
  const bytes = PNG.sync.write(png, { colorType: 2 });
  await writeFile(imagePath, bytes);
  fresh.brandMedia[0].sha256 = createHash("sha256").update(bytes).digest("hex");
  await writeJson(manifestPath, fresh);
  await rejectsCode(() => validateStoreContract({ root }), "INVALID_MEDIA");
});

test("publication-ready screenshot declarations reject duplicate content", async (t) => {
  const root = await fixture();
  t.after(() => rm(dirname(root), { recursive: true, force: true }));
  const manifestPath = resolve(root, "store/manifest.json");
  const value = await manifest(root);
  value.phase = "ready";
  value.publicationReady = true;
  value.locales[0].copyStatus = "approved";
  value.classification.reviewStatus = "approved";
  value.capturePolicy.status = "approved";
  value.capturePolicy.blockedByIssues = [];
  const set = value.screenshotSets[0];
  const png = new PNG({ width: set.width, height: set.height });
  png.data.fill(255);
  const bytes = PNG.sync.write(png, { colorType: 2 });
  const digest = createHash("sha256").update(bytes).digest("hex");
  await mkdir(resolve(root, "store/media/en-US"), { recursive: true });
  await writeFile(resolve(root, "store/media/en-US/duplicate.png"), bytes);
  set.files = Array.from({ length: 4 }, (_, index) => ({ id: `duplicate-${index}`, path: "store/media/en-US/duplicate.png", sha256: digest, sourceSha: "a".repeat(40), reviewIssue: 387 }));
  await writeJson(manifestPath, value);
  await rejectsCode(() => validateStoreContract({ root, publish: true }), "DUPLICATE_MEDIA");
});

test("screenshot file IDs are unique within each upload set", async (t) => {
  const root = await fixture();
  t.after(() => rm(dirname(root), { recursive: true, force: true }));
  const manifestPath = resolve(root, "store/manifest.json");
  const value = await manifest(root);
  value.phase = "ready";
  value.publicationReady = true;
  value.locales[0].copyStatus = "approved";
  value.classification.reviewStatus = "approved";
  value.capturePolicy.status = "approved";
  value.capturePolicy.blockedByIssues = [];
  const set = value.screenshotSets[0];
  const png = new PNG({ width: set.width, height: set.height });
  png.data.fill(255);
  const bytes = PNG.sync.write(png, { colorType: 2 });
  const digest = createHash("sha256").update(bytes).digest("hex");
  await mkdir(resolve(root, "store/media/en-US"), { recursive: true });
  await writeFile(resolve(root, "store/media/en-US/duplicate-id.png"), bytes);
  set.files = Array.from({ length: 4 }, () => ({ id: "same-id", path: "store/media/en-US/duplicate-id.png", sha256: digest, sourceSha: "a".repeat(40), reviewIssue: 387 }));
  await writeJson(manifestPath, value);
  await rejectsCode(() => validateStoreContract({ root, publish: true }), "INVALID_MANIFEST");
});

test("forbidden textual PNG chunks are rejected without logging their payload", async (t) => {
  const root = await fixture();
  t.after(() => rm(dirname(root), { recursive: true, force: true }));
  const manifestPath = resolve(root, "store/manifest.json");
  const value = await manifest(root);
  const spec = value.brandMedia[0];
  const mediaPath = resolve(root, spec.path);
  const bytes = insertTextChunk(await readFile(mediaPath), "seed phrase");
  await writeFile(mediaPath, bytes);
  spec.sha256 = createHash("sha256").update(bytes).digest("hex");
  await writeJson(manifestPath, value);
  await assert.rejects(() => validateStoreContract({ root }), (error) => error instanceof StoreContractError && error.code === "FORBIDDEN_MEDIA_TEXT" && !error.message.includes("seed phrase"));
});

test("declared paths cannot traverse or resolve through symlinks", async (t) => {
  const root = await fixture();
  t.after(() => rm(dirname(root), { recursive: true, force: true }));
  const manifestPath = resolve(root, "store/manifest.json");
  const value = await manifest(root);
  value.locales[0].appleMetadata = "store/locales/en-US/../en-US/apple.json";
  await writeJson(manifestPath, value);
  await rejectsCode(() => validateStoreContract({ root }), "UNSAFE_PATH");

  const actual = resolve(root, "store/locales/en-US/apple.json");
  const link = resolve(root, "store/locales/en-US/link.json");
  await symlink(actual, link);
  value.locales[0].appleMetadata = "store/locales/en-US/link.json";
  await writeJson(manifestPath, value);
  await rejectsCode(() => validateStoreContract({ root }), "UNSAFE_PATH");
});

test("undeclared screenshot media is rejected during foundation", async (t) => {
  const root = await fixture();
  t.after(() => rm(dirname(root), { recursive: true, force: true }));
  await mkdir(resolve(root, "store/media/en-US"), { recursive: true });
  await writeFile(resolve(root, "store/media/en-US/unreviewed.png"), await readFile(resolve(root, "assets/store/play-store-icon-512.png")));
  await rejectsCode(() => validateStoreContract({ root }), "UNDECLARED_MEDIA");
});

test("application and contact identities cannot drift", async (t) => {
  const root = await fixture();
  t.after(() => rm(dirname(root), { recursive: true, force: true }));
  const manifestPath = resolve(root, "store/manifest.json");
  const value = await manifest(root);
  value.application.bundleId = "example.invalid";
  await writeJson(manifestPath, value);
  await rejectsCode(() => validateStoreContract({ root }), "IDENTITY_MISMATCH");
});

test("release identity is canonical, returned, and cannot drift", async (t) => {
  const root = await fixture();
  t.after(() => rm(dirname(root), { recursive: true, force: true }));
  const releasePath = resolve(root, "release.json");
  const release = JSON.parse(await readFile(releasePath, "utf8"));
  const valid = await validateStoreContract({ root });
  assert.deepEqual(valid.release, { version: release.version, build: release.build });
  // The identity is read, never assumed: an identity this repository has never
  // shipped must come back verbatim, so a hardcoded constant cannot pass.
  const rolled = { ...release, version: "9.9.9", build: release.build + 1000 };
  await writeJson(releasePath, rolled);
  assert.deepEqual((await validateStoreContract({ root })).release, { version: "9.9.9", build: release.build + 1000 });
  await writeJson(releasePath, { ...release, version: "0.1" });
  await rejectsCode(() => validateStoreContract({ root }), "IDENTITY_MISMATCH");
  await writeJson(releasePath, { ...release, applicationId: "example.invalid" });
  await rejectsCode(() => validateStoreContract({ root }), "IDENTITY_MISMATCH");
});

test("provider locale mappings must be one-to-one", async (t) => {
  const root = await fixture();
  t.after(() => rm(dirname(root), { recursive: true, force: true }));
  const manifestPath = resolve(root, "store/manifest.json");
  const value = await manifest(root);
  value.locales.push({ ...value.locales[0], id: "fr-FR" });
  await writeJson(manifestPath, value);
  await rejectsCode(() => validateStoreContract({ root }), "INVALID_MANIFEST");
});

// Current-source checking is independently usable for an unapproved draft.
// It is the same provenance check publication requires, without inventing approval.
test("current-source draft validation exercises publish provenance while approval stays blocked", async (t) => {
  const live = await validateStoreContract();
  assert.equal(live.publicationReady, false);
  await rejectsCode(() => validateStoreContract({ publish: true }), "NOT_PUBLICATION_READY");
  const root = await currentSourceFixture();
  t.after(() => removeFixture(root));
  const valid = await validateStoreContract({ root, enforceCurrentSource: true });
  assert.equal(valid.publicationReady, false);
  await rejectsCode(() => validateStoreContract({ root, publish: true }), "NOT_PUBLICATION_READY");
  await writeFile(resolve(root, "src/unregistered.ts"), "export {};\n");
  await validateStoreContract({ root });
  await rejectsCode(() => validateStoreContract({ root, enforceCurrentSource: true }), "STALE_CAPTURE");
});

test("re-deriving digests cannot launder uncommitted render drift past the source commit", async (t) => {
  const root = await currentSourceFixture();
  t.after(() => removeFixture(root));
  const config = JSON.parse(await readFile(resolve(root, CAPTURE_CONFIG_PATH), "utf8"));
  await writeFile(resolve(root, "index.html"), "changed production renderer\n");
  // Digests now agree with the drifted tree, but sourceSha still names a commit
  // whose render inputs differ, so the git comparison must refuse it.
  await rebindProvenance(root, config.sourceSha);
  await validateStoreContract({ root });
  await rejectsCode(() => validateStoreContract({ root, enforceCurrentSource: true }), "STALE_CAPTURE");
});

test("publish cannot opt out of current source validation", async (t) => {
  const root = await currentSourceFixture();
  t.after(() => removeFixture(root));
  const value = await manifest(root);
  value.phase = "ready"; value.publicationReady = true;
  for (const locale of value.locales) locale.copyStatus = "approved";
  value.classification.reviewStatus = "approved";
  value.capturePolicy.status = "approved"; value.capturePolicy.blockedByIssues = [];
  await writeJson(resolve(root, "store/manifest.json"), value);
  // Positive control: the approved fixture publishes while its source is current.
  await validateStoreContract({ root, publish: true });
  await writeFile(resolve(root, "index.html"), "changed production renderer\n");
  await rejectsCode(() => validateStoreContract({ root, publish: true }), "STALE_CAPTURE");
  await rejectsCode(() => validateStoreContract({ root, publish: true, enforceCurrentSource: true }), "STALE_CAPTURE");
  const synthetic = await validateStoreContract({ root, publish: true, enforceCurrentSource: false });
  assert.equal(synthetic.publicationReady, true);
});

test("synthetic approval control completes local publish validation without approving the actual catalog", async (t) => {
  const root = await currentSourceFixture();
  t.after(() => removeFixture(root));
  const actualManifest = await readFile(resolve(projectRoot, "store/manifest.json"));
  const fixtureManifest = await readFile(resolve(root, "store/manifest.json"));
  const value = await manifest(root);
  value.phase = "ready"; value.publicationReady = true;
  for (const locale of value.locales) locale.copyStatus = "approved";
  value.classification.reviewStatus = "approved";
  value.capturePolicy.status = "approved"; value.capturePolicy.blockedByIssues = [];
  const manifestPath = resolve(dirname(root), "synthetic-approval-control.json");
  await writeJson(manifestPath, value);
  // Only a temporary manifest supplies synthetic approval, and only a temporary
  // copy supplies current provenance. The saved pixels, rendered-text digests,
  // production source bytes and the git commit comparison are all real. The
  // live tree is not checked here, so an ordinary src edit does not fail this
  // control. `--publish` and `--current-source` still reject a stale record.
  const result = await validateStoreContract({ root, manifestPath, publish: true });
  assert.equal(result.screenshotSets.reduce((sum, set) => sum + set.count, 0), 20);
  assert.deepEqual(await readFile(resolve(projectRoot, "store/manifest.json")), actualManifest);
  assert.deepEqual(await readFile(resolve(root, "store/manifest.json")), fixtureManifest);
  assert.equal(JSON.parse(actualManifest).publicationReady, false);
});

// The PR gate (#1782): exact provenance short-circuits; source drift requires a
// render that reproduces the committed bytes; anything else fails before a render.
test("render gate accepts current provenance without rendering", async (t) => {
  const root = await currentSourceFixture();
  t.after(() => removeFixture(root));
  let renders = 0;
  const result = await verifyStoreRender({ root, render: async () => { renders += 1; } });
  assert.equal(result.verdict, "current-source");
  assert.equal(renders, 0);
});

test("render gate requires a current render when render inputs drift from the capture", async (t) => {
  const root = await currentSourceFixture();
  t.after(() => removeFixture(root));
  await writeFile(resolve(root, "src/unregistered.ts"), "export {};\n");
  const calls = [];
  const result = await verifyStoreRender({ root, render: async (call) => { calls.push(call); } });
  assert.equal(result.verdict, "render-equivalent");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].root, root);
  assert.equal(calls[0].expected.sourceDigest, await computeCaptureSourceDigest(root));
  assert.equal(calls[0].expected.contractDigest, await computeCaptureContractDigest(root));
  assert.equal(calls[0].config.sourceSha, JSON.parse(await readFile(resolve(root, CAPTURE_CONFIG_PATH), "utf8")).sourceSha);
  // A render that does not reproduce the committed screenshots fails the gate.
  const mismatch = new Error("committed screenshot differs from deterministic capture: apple-iphone-6.9-portrait/01-vault-home");
  await assert.rejects(() => verifyStoreRender({ root, render: async () => { throw mismatch; } }), (error) => error === mismatch);
});

test("render gate also renders when the capture source commit is unavailable", async (t) => {
  const root = await fixture();
  t.after(() => removeFixture(root));
  let renders = 0;
  assert.equal((await verifyStoreRender({ root, render: async () => { renders += 1; } })).verdict, "render-equivalent");
  assert.equal(renders, 1);
});

test("render gate refuses capture-contract drift and inputs that change during the render", async (t) => {
  const root = await currentSourceFixture();
  t.after(() => removeFixture(root));
  let renders = 0;
  const preflight = resolve(root, "scripts/store-screenshot-preflight.mjs");
  const original = await readFile(preflight);
  await writeFile(preflight, `${original}\n// changed capture contract\n`);
  await assert.rejects(() => verifyStoreRender({ root, render: async () => { renders += 1; } }), (error) => error instanceof ScreenshotContractError && error.code === "STALE_CAPTURE");
  assert.equal(renders, 0);
  await writeFile(preflight, original);
  await writeFile(resolve(root, "src/unregistered.ts"), "export {};\n");
  await assert.rejects(
    () => verifyStoreRender({ root, render: async () => { await writeFile(resolve(root, "src/unregistered.ts"), "export const late = 1;\n"); } }),
    (error) => error instanceof ScreenshotContractError && error.code === "STALE_CAPTURE",
  );
});

test("render gate pins the committed PNGs it compares against", async (t) => {
  const root = await fixture();
  t.after(() => removeFixture(root));
  const record = JSON.parse(await readFile(resolve(root, CAPTURE_RECORD_PATH), "utf8"));
  const png = resolve(root, record.entries[0].path);
  const original = await readFile(png);
  let renders = 0;
  await writeFile(png, Buffer.concat([original, Buffer.from([0])]));
  await assert.rejects(() => verifyStoreRender({ root, render: async () => { renders += 1; } }), (error) => error instanceof ScreenshotContractError && error.code === "INVALID_CAPTURE_RECORD");
  assert.equal(renders, 0);
  await writeFile(png, original);
  await assert.rejects(
    () => verifyStoreRender({ root, render: async () => { await writeFile(png, Buffer.concat([original, Buffer.from([0])])); } }),
    (error) => error instanceof ScreenshotContractError && error.code === "INVALID_CAPTURE_RECORD",
  );
});

test("render gate launches only the pinned capture worker in verify mode", async () => {
  const calls = [];
  const expected = { sourceDigest: "a".repeat(64), contractDigest: "b".repeat(64), manifestDigest: "c".repeat(64) };
  const config = JSON.parse(await readFile(resolve(projectRoot, CAPTURE_CONFIG_PATH), "utf8"));
  await renderInCaptureContainer({ root: projectRoot, config, expected }, async (executable, args, cwd) => { calls.push({ executable, args, cwd }); });
  assert.equal(calls.length, 1);
  const [{ executable, args, cwd }] = calls;
  assert.equal(executable, "docker");
  assert.equal(cwd, projectRoot);
  assert.equal(args[0], "run");
  assert(args.includes(CAPTURE_IMAGE));
  assert.equal(config.browser.containerImage, CAPTURE_IMAGE);
  for (const [name, value] of [["SOURCE", expected.sourceDigest], ["CONTRACT", expected.contractDigest], ["MANIFEST", expected.manifestDigest]]) {
    assert(args.includes(`ZUULI_STORE_EXPECTED_${name}_DIGEST=${value}`));
  }
  assert(args.includes(`${resolve(projectRoot, "..")}:/work`));
  const script = args.at(-1);
  assert.match(script, /node scripts\/store-screenshot-capture\.mjs --verify-reproducible &&/);
  assert.doesNotMatch(script, /--write/);
  assert.match(script, /\/usr\/local\/bin\/verify-zuuli-store-capture-image/);
});
