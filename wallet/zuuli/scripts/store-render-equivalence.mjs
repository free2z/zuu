#!/usr/bin/env node

// Pull-request gate for the committed ZUULI store screenshots (#1782).
//
// The capture record binds the 20 PNGs to a source digest over every render
// input. Almost every product change moves that digest, yet most of them leave
// the four synthetic store scenes pixel-identical (#1749, #1760). Requiring an
// exact source match on every PR therefore forced a recapture that produced the
// same bytes and serialised parallel PRs on the regenerated record.
//
// This gate asks the question that matters instead: do the committed
// screenshots still show what the current code renders?
//
//   1. The record must satisfy every non-provenance check: capture contract
//      digest, plan and matrix; on the render path every committed PNG must
//      also hash to its record entry, before and after the render. A changed capture contract still needs
//      `store-screenshot-capture.mjs --write`; that is never skipped here.
//   2. If the record's source digest and commit still match the current tree,
//      the capture is current by construction and nothing is rendered.
//   3. Otherwise the current tree is rendered in the pinned capture container
//      (`store-screenshot-capture.mjs --verify-reproducible`, worker side: two
//      clean passes, then exact PNG and rendered-text digests against the
//      committed record and files). Any pixel or text difference fails, so a
//      render-affecting change still requires a recapture.
//
// Listing review (`--current-source`) and publication (`--publish`) keep the
// strict source-provenance rule; this gate does not relax them.

import { createHash } from "node:crypto";
import { spawn } from "node:child_process";
import { readFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { CAPTURE_TLS_BOOTSTRAP, captureTlsDockerArguments } from "./capture-tls.mjs";
import {
  CAPTURE_NPM_CI_ARGUMENTS,
  CAPTURE_RECORD_PATH,
  CAPTURE_NPM_ENVIRONMENT,
  ScreenshotContractError,
  assertNoLocalCaptureOverrides,
  computeCaptureContractDigest,
  computeCaptureSourceDigest,
  readCanonicalJson,
  validateCaptureRecord,
} from "./store-screenshot-contract.mjs";

const projectRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");

// Only provenance failures may fall through to a render. Everything else
// (invalid plan, contract drift reported by the non-enforcing pass, missing
// files) has already failed before this is consulted.
const PROVENANCE_CODES = new Set(["STALE_CAPTURE", "INVALID_CAPTURE_SOURCE"]);

function sha256(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

async function inputDigests(root) {
  return {
    sourceDigest: await computeCaptureSourceDigest(root),
    contractDigest: await computeCaptureContractDigest(root),
    manifestDigest: sha256(await readFile(resolve(root, "store/manifest.json"))),
  };
}

// The committed artifact set the render is compared against: every recorded
// PNG must hash to its record entry, and nothing in the set may change while
// the container runs. The worker compares the fresh render to these files; the
// host independently pins them so a passing render cannot vouch for bytes it
// was not shown.
async function committedArtifacts(root, record) {
  const artifacts = new Map();
  for (const path of [CAPTURE_RECORD_PATH, "store/manifest.json"]) artifacts.set(path, sha256(await readFile(resolve(root, path))));
  for (const entry of record.entries) {
    let bytes;
    try {
      bytes = await readFile(resolve(root, entry.path));
    } catch {
      throw new ScreenshotContractError("MISSING_CAPTURE_FILE", `committed screenshot is missing: ${entry.path}`);
    }
    const digest = sha256(bytes);
    if (digest !== entry.sha256) throw new ScreenshotContractError("INVALID_CAPTURE_RECORD", `committed screenshot differs from its capture record: ${entry.path}`);
    artifacts.set(entry.path, digest);
  }
  return artifacts;
}

function command(executable, args, cwd) {
  return new Promise((accept, reject) => {
    const child = spawn(executable, args, { cwd, stdio: "inherit" });
    child.on("error", reject);
    child.on("exit", (code, signal) => {
      if (code === 0) accept();
      else reject(new Error(`${executable} ${args[0] ?? ""} failed (${signal ?? code})`));
    });
  });
}

// Mirrors store-screenshot-capture.mjs's container launch exactly, with the
// mode fixed to --verify-reproducible. That script is a capture-contract input,
// so it is reused unmodified rather than edited (editing it would invalidate
// every committed capture record that hashes it).
export async function renderInCaptureContainer({ root, config, expected }, run = command) {
  if (process.platform === "win32" || typeof process.getuid !== "function" || typeof process.getgid !== "function") {
    throw new Error("render verification requires Docker on Linux or macOS");
  }
  const npmEnvironment = Object.entries(CAPTURE_NPM_ENVIRONMENT).flatMap(([name, value]) => ["--env", `${name}=${value}`]);
  const npmCommand = ["npm", ...CAPTURE_NPM_CI_ARGUMENTS].join(" ");
  await run("docker", [
    "run", "--rm", "--label", "cash.free2z.capture=zuuli-956", "--platform", config.browser.platform, "--ipc=host",
    "--env", "CI=1", "--env", "ZUULI_STORE_CAPTURE_CONTAINER=1",
    ...npmEnvironment,
    ...await captureTlsDockerArguments(),
    "--env", `ZUULI_STORE_EXPECTED_SOURCE_DIGEST=${expected.sourceDigest}`,
    "--env", `ZUULI_STORE_EXPECTED_CONTRACT_DIGEST=${expected.contractDigest}`,
    "--env", `ZUULI_STORE_EXPECTED_MANIFEST_DIGEST=${expected.manifestDigest}`,
    "--env", `HOST_UID=${process.getuid()}`, "--env", `HOST_GID=${process.getgid()}`,
    "--volume", `${resolve(root, "..")}:/work`, "--volume", "/work/zuuli/node_modules", "--workdir", "/work/zuuli",
    config.browser.containerImage,
    "bash", "-lc", `${CAPTURE_TLS_BOOTSTRAP} && /usr/local/bin/verify-zuuli-store-capture-image && node scripts/capture-tls.mjs --verify-runtime && : > "$NPM_CONFIG_USERCONFIG" && : > "$NPM_CONFIG_GLOBALCONFIG" && node scripts/store-screenshot-preflight.mjs && ${npmCommand} && node scripts/store-screenshot-preflight.mjs && node scripts/store-screenshot-capture.mjs --verify-reproducible && chown -R "$HOST_UID:$HOST_GID" store/media store/capture-record.json store/manifest.json dist`,
  ], root);
}

export async function verifyStoreRender({ root = projectRoot, render = renderInCaptureContainer } = {}) {
  const manifest = await readCanonicalJson(resolve(root, "store/manifest.json"), "store manifest");
  const { screenshotSets } = manifest;
  const { config, record } = await validateCaptureRecord({ root, screenshotSets });
  try {
    await validateCaptureRecord({ root, screenshotSets, enforceCurrentSource: true });
    return { verdict: "current-source", sourceSha: config.sourceSha };
  } catch (error) {
    if (!(error instanceof ScreenshotContractError) || !PROVENANCE_CODES.has(error.code)) throw error;
  }
  await assertNoLocalCaptureOverrides(root);
  const expected = await inputDigests(root);
  const artifacts = await committedArtifacts(root, record);
  await render({ root, config, expected });
  const after = await inputDigests(root);
  if (after.sourceDigest !== expected.sourceDigest || after.contractDigest !== expected.contractDigest || after.manifestDigest !== expected.manifestDigest) {
    throw new ScreenshotContractError("STALE_CAPTURE", "capture inputs or the store manifest changed while the current render was verified");
  }
  // The record, manifest and PNGs must be exactly the ones the render matched.
  const afterArtifacts = await committedArtifacts(root, record);
  if ([...artifacts].some(([path, digest]) => afterArtifacts.get(path) !== digest)) {
    throw new ScreenshotContractError("STALE_CAPTURE", "committed store artifacts changed while the current render was verified");
  }
  await assertNoLocalCaptureOverrides(root);
  await validateCaptureRecord({ root, screenshotSets });
  return { verdict: "render-equivalent", sourceSha: config.sourceSha };
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  verifyStoreRender().then(
    ({ verdict, sourceSha }) => {
      const detail = verdict === "current-source"
        ? `capture provenance matches the current source (${sourceSha})`
        : `current render is byte-identical to the committed screenshots captured at ${sourceSha}`;
      process.stdout.write(`store render verified: ${detail}\n`);
    },
    (error) => {
      process.stderr.write(`STORE_RENDER_STALE: ${error.code ? `${error.code}: ` : ""}${error.message}\n`);
      if (error?.code === "STALE_CAPTURE" || /differs from deterministic capture|different pixels or rendered text/.test(error?.message ?? "")) {
        process.stderr.write("The committed store screenshots no longer match the rendered app. Point store/capture.json sourceSha at a commit with this source, run the \"ZUULI store capture once\" workflow, and commit its store/ artifact.\n");
      }
      process.exitCode = 1;
    },
  );
}
