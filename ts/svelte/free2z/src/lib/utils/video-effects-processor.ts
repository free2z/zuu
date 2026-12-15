/**
 * MediaPipe-backed processor for outgoing-camera background effects (#1416).
 *
 * Loaded only through a dynamic `import()` when the user first picks an
 * effect, so nobody downloads the ~11 MB segmenter runtime unless they ask
 * for it.
 *
 * Every asset is same-origin and content-addressed by the Vite build:
 *  - the MediaPipe loader script and its SIMD wasm come from the npm package
 *    pinned in package-lock.json (`@mediapipe/tasks-vision` 0.10.35 — the
 *    last release before 1.0 added a non-optional usage beacon to
 *    odml.pa.googleapis.com);
 *  - the model is vendored and its bytes are pinned with fetch `integrity`.
 * So `script-src 'self'`, `connect-src 'self'` and `worker-src` are enough;
 * compiling the wasm relies on the enforced policy's existing `'unsafe-eval'`.
 *
 * Model: MediaPipe Selfie Segmenter (float16, v1, Apache-2.0), from
 * https://storage.googleapis.com/mediapipe-models/image_segmenter/selfie_segmenter/float16/1/selfie_segmenter.tflite
 * sha256 191ac9529ae506ee0beefa6b2c945a172dab9d07d1e802a290a4e4038226658b.
 * Its single output channel ("selfie") is the person probability.
 */
import { ImageSegmenter } from "@mediapipe/tasks-vision";
import wasmLoaderUrl from "@mediapipe/tasks-vision/vision_wasm_internal.js?url";
import wasmBinaryUrl from "@mediapipe/tasks-vision/vision_wasm_internal.wasm?url";
import modelUrl from "$lib/assets/video-effects/selfie_segmenter.tflite?url";
import {
  Compositor,
  maskToAlpha,
  type ActiveEffect,
} from "$lib/utils/video-effects-compositor";
import type {
  FrameMiddleware,
  VideoEffectsProcessor,
} from "$lib/utils/video-effects";

const MODEL_INTEGRITY = "sha256-GRrJUprlBu4L7vprLJRaFy2rnQfR6AKikKTkA4ImZYs=";

/** Segment at this width: the model's native input is 256x256. */
const SEGMENT_WIDTH = 256;

async function createSegmenter(): Promise<ImageSegmenter> {
  const response = await fetch(modelUrl, {
    integrity: MODEL_INTEGRITY,
    credentials: "same-origin",
  });
  if (!response.ok) throw new Error(`model HTTP ${response.status}`);
  const model = new Uint8Array(await response.arrayBuffer());
  const fileset = {
    wasmLoaderPath: new URL(wasmLoaderUrl, location.href).href,
    wasmBinaryPath: new URL(wasmBinaryUrl, location.href).href,
  };
  let lastError: unknown;
  for (const delegate of ["GPU", "CPU"] as const) {
    try {
      return await ImageSegmenter.createFromOptions(fileset, {
        baseOptions: { modelAssetBuffer: model, delegate },
        runningMode: "VIDEO",
        outputConfidenceMasks: true,
        outputCategoryMask: false,
      });
    } catch (error) {
      lastError = error;
    }
  }
  throw lastError;
}

export interface Segmenter {
  /** Person-probability mask for `input`, row-major, `width`x`height`. */
  segment(
    input: HTMLCanvasElement,
    timestamp: number,
  ): { mask: Float32Array; width: number; height: number };
  close(): void;
}

function wrap(segmenter: ImageSegmenter): Segmenter {
  return {
    segment(input, timestamp) {
      const result = segmenter.segmentForVideo(input, timestamp);
      try {
        const mask = result.confidenceMasks?.[0];
        if (!mask) throw new Error("segmenter returned no mask");
        // Copy: the mask's storage is released by result.close().
        return {
          mask: mask.getAsFloat32Array().slice(),
          width: mask.width,
          height: mask.height,
        };
      } finally {
        result.close();
      }
    },
    close: () => segmenter.close(),
  };
}

/**
 * Build the processor around any segmenter. Exported so a browser test can
 * drive the real compositing and fail-closed path with a synthetic mask.
 */
export function createProcessorWith(
  segmenter: Segmenter,
): VideoEffectsProcessor {
  const compositor = new Compositor();
  const input = document.createElement("canvas");
  const maskCanvas = document.createElement("canvas");
  let effect: ActiveEffect = { kind: "blur" };
  let failed = false;
  let closed = false;
  let lastTimestamp = 0;
  let failureListener: ((error: unknown) => void) | null = null;

  const fail = (
    error: unknown,
    canvas: HTMLCanvasElement,
    ctx: CanvasRenderingContext2D,
  ) => {
    // Fail closed: the user asked to hide their background, so a broken
    // segmenter must never fall back to publishing the raw frame.
    try {
      compositor.blurAll(canvas, ctx);
    } catch {
      ctx.fillStyle = "#000";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
    }
    if (failed) return;
    failed = true;
    console.warn("Background effect stopped; sending a blurred frame", error);
    failureListener?.(error);
  };

  const frame = (canvas: HTMLCanvasElement, ctx: CanvasRenderingContext2D) => {
    const { width, height } = canvas;
    if (!width || !height) return;
    try {
      if (failed || closed) throw new Error("processor unavailable");
      const inputHeight = Math.max(
        1,
        Math.round((SEGMENT_WIDTH * height) / width),
      );
      if (input.width !== SEGMENT_WIDTH) input.width = SEGMENT_WIDTH;
      if (input.height !== inputHeight) input.height = inputHeight;
      const inputCtx = input.getContext("2d");
      if (!inputCtx) throw new Error("2D canvas context unavailable");
      inputCtx.drawImage(canvas, 0, 0, SEGMENT_WIDTH, inputHeight);
      // VIDEO mode requires strictly increasing timestamps.
      lastTimestamp = Math.max(performance.now(), lastTimestamp + 1);
      const {
        mask,
        width: mw,
        height: mh,
      } = segmenter.segment(input, lastTimestamp);
      if (maskCanvas.width !== mw) maskCanvas.width = mw;
      if (maskCanvas.height !== mh) maskCanvas.height = mh;
      const maskCtx = maskCanvas.getContext("2d");
      if (!maskCtx) throw new Error("2D canvas context unavailable");
      const pixels = maskCtx.createImageData(mw, mh);
      maskToAlpha(mask, pixels.data);
      maskCtx.putImageData(pixels, 0, 0);
      compositor.composite(canvas, ctx, maskCanvas, effect);
    } catch (error) {
      fail(error, canvas, ctx);
    }
  };

  // RealtimeKit awaits each per-frame call; keeping the body synchronous
  // means two ticks can never interleave on the shared canvas.
  const middleware: FrameMiddleware = async () => async (canvas, ctx) =>
    frame(canvas, ctx);

  return {
    middleware,
    setEffect(next) {
      effect = next;
    },
    onFailure(listener) {
      failureListener = listener;
    },
    close() {
      if (closed) return;
      closed = true;
      try {
        segmenter.close();
      } catch {
        /* Already torn down. */
      }
    },
  };
}

export async function loadVideoEffectsProcessor(): Promise<VideoEffectsProcessor> {
  return createProcessorWith(wrap(await createSegmenter()));
}
