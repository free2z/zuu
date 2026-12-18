import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import {
  createVideoEffectsController,
  detectVideoEffectsSupport,
} from "../src/lib/utils/video-effects.ts";

const CHROME =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36";
const desktop = {
  hasMiddlewareApi: true,
  userAgent: CHROME,
  maxTouchPoints: 0,
  hardwareConcurrency: 8,
  deviceMemory: 8,
  wasmSimd: true,
  canvasCaptureStream: true,
};

test("supports a capable desktop browser", () => {
  assert.deepEqual(detectVideoEffectsSupport(desktop), { supported: true });
  assert.deepEqual(
    detectVideoEffectsSupport({
      ...desktop,
      userAgent:
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Safari/605.1.15",
      deviceMemory: undefined,
    }),
    { supported: true },
  );
});

test("falls back on iOS, iPadOS, old Safari, missing APIs and low-power devices", () => {
  const reason = (env) =>
    detectVideoEffectsSupport({ ...desktop, ...env }).reason;
  assert.equal(reason({ hasMiddlewareApi: false }), "sdk");
  assert.equal(
    reason({
      userAgent:
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1",
    }),
    "mobile-webkit",
  );
  assert.equal(
    reason({
      userAgent:
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15",
      maxTouchPoints: 5,
    }),
    "mobile-webkit",
  );
  assert.equal(
    reason({
      userAgent:
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Safari/605.1.15",
    }),
    "old-safari",
  );
  assert.equal(reason({ wasmSimd: false }), "wasm");
  assert.equal(reason({ canvasCaptureStream: false }), "canvas");
  assert.equal(reason({ hardwareConcurrency: 2 }), "low-power");
  assert.equal(reason({ deviceMemory: 2 }), "low-power");
});

function harness({ attachResult = { success: true }, loadFails = false } = {}) {
  const calls = [];
  const statuses = [];
  let failure;
  let loads = 0;
  const makeProcessor = () => {
    const processor = {
      effects: [],
      closed: false,
      middleware: async () => async () => {},
      setEffect: (effect) => processor.effects.push(effect),
      onFailure: (listener) => (failure = listener),
      close: () => (processor.closed = true),
    };
    return processor;
  };
  const processors = [];
  const host = {
    addVideoMiddleware: async (mw) => {
      calls.push(["add", processors.findIndex((p) => p.middleware === mw)]);
      return attachResult;
    },
    removeVideoMiddleware: async (mw) => {
      calls.push(["remove", processors.findIndex((p) => p.middleware === mw)]);
      return { success: true };
    },
  };
  const controller = createVideoEffectsController({
    host,
    support: { supported: true },
    loadProcessor: async () => {
      loads++;
      if (loadFails) throw new Error("wasm blocked");
      const processor = makeProcessor();
      processors.push(processor);
      return processor;
    },
    onStatus: (status) => statuses.push(status),
  });
  return {
    controller,
    calls,
    statuses,
    processors,
    fail: () => failure(new Error("gpu lost")),
    loads: () => loads,
  };
}

test("effects start off and attach one middleware only when chosen", async () => {
  const h = harness();
  assert.deepEqual(h.controller.status, { state: "off" });
  assert.equal(
    h.loads(),
    0,
    "nothing is downloaded until a user picks an effect",
  );
  await h.controller.setEffect({ kind: "blur" });
  await h.controller.setEffect({ kind: "preset", id: "dusk" });
  assert.deepEqual(h.calls, [["add", 0]]);
  assert.deepEqual(h.processors[0].effects, [
    { kind: "blur" },
    { kind: "preset", id: "dusk" },
  ]);
  assert.deepEqual(h.controller.status, {
    state: "active",
    effect: { kind: "preset", id: "dusk" },
  });
  await h.controller.setEffect({ kind: "none" });
  assert.deepEqual(h.calls, [
    ["add", 0],
    ["remove", 0],
  ]);
  assert.deepEqual(h.controller.status, { state: "off" });
  await h.controller.dispose();
  assert.equal(h.processors[0].closed, true);
});

test("a rejected middleware is reported and nothing stays attached", async () => {
  const h = harness({
    attachResult: { success: false, message: "Middlewares are not supported" },
  });
  await h.controller.setEffect({ kind: "blur" });
  assert.deepEqual(h.controller.status, {
    state: "failed",
    stage: "attach",
    failClosed: false,
  });
  await h.controller.dispose();
  assert.deepEqual(
    h.calls,
    [["add", 0]],
    "no remove for a never-attached middleware",
  );
});

test("a load failure is reported without touching the track", async () => {
  const h = harness({ loadFails: true });
  await h.controller.setEffect({ kind: "blur" });
  assert.deepEqual(h.controller.status, {
    state: "failed",
    stage: "load",
    failClosed: false,
  });
  assert.deepEqual(h.calls, []);
});

test("a processing failure stays fail-closed until the user turns effects off", async () => {
  const h = harness();
  await h.controller.setEffect({ kind: "blur" });
  h.fail();
  assert.deepEqual(h.controller.status, {
    state: "failed",
    stage: "process",
    failClosed: true,
  });
  await h.controller.setEffect({ kind: "preset", id: "forest" });
  assert.equal(h.controller.status.state, "failed", "no false 'active' claim");
  await h.controller.setEffect({ kind: "none" });
  assert.deepEqual(h.controller.status, { state: "off" });
  assert.equal(
    h.processors[0].closed,
    true,
    "the broken segmenter is discarded",
  );
  await h.controller.setEffect({ kind: "blur" });
  assert.equal(h.processors.length, 2, "a fresh segmenter is loaded");
  assert.equal(h.controller.status.state, "active");
});

test("a newer choice wins over a slower earlier one", async () => {
  const h = harness();
  const first = h.controller.setEffect({ kind: "blur" });
  const second = h.controller.setEffect({ kind: "none" });
  await Promise.all([first, second]);
  assert.deepEqual(h.controller.status, { state: "off" });
  assert.deepEqual(h.calls, [], "the superseded blur never attached");
});

test("unsupported environments never load or attach", async () => {
  const statuses = [];
  let loaded = false;
  const controller = createVideoEffectsController({
    host: {
      addVideoMiddleware: async () => assert.fail("must not attach"),
      removeVideoMiddleware: async () => assert.fail("must not detach"),
    },
    support: { supported: false, reason: "mobile-webkit" },
    loadProcessor: async () => {
      loaded = true;
      throw new Error("unreachable");
    },
    onStatus: (status) => statuses.push(status),
  });
  await controller.setEffect({ kind: "blur" });
  assert.equal(loaded, false);
  assert.deepEqual(controller.status, {
    state: "unsupported",
    reason: "mobile-webkit",
  });
});

test("the processor loads only same-origin assets and pins the model bytes", () => {
  const source = readFileSync(
    new URL("../src/lib/utils/video-effects-processor.ts", import.meta.url),
    "utf8",
  );
  const code = source.replace(/\/\*[\s\S]*?\*\/|\/\/.*$/gm, "");
  assert.doesNotMatch(code, /https?:\/\//, "no remote URL in executable code");
  assert.match(code, /integrity: MODEL_INTEGRITY/);
  const model = readFileSync(
    new URL(
      "../src/lib/assets/video-effects/selfie_segmenter.tflite",
      import.meta.url,
    ),
  );
  const expected = source.match(/MODEL_INTEGRITY = "sha256-([^"]+)"/)[1];
  assert.equal(createHash("sha256").update(model).digest("base64"), expected);
});

test("the MediaPipe runtime is a version without the usage beacon", () => {
  const pkg = JSON.parse(
    readFileSync(new URL("../package.json", import.meta.url), "utf8"),
  );
  // 1.0.0+ posts usage telemetry to odml.pa.googleapis.com with no opt-out.
  assert.match(pkg.dependencies["@mediapipe/tasks-vision"], /^0\.10\.\d+$/);
  const bundle = readFileSync(
    new URL(
      "../node_modules/@mediapipe/tasks-vision/vision_bundle.mjs",
      import.meta.url,
    ),
    "utf8",
  );
  assert.doesNotMatch(bundle, /odml\.pa\.googleapis\.com/);
});
