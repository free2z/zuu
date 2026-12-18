/**
 * Outgoing-camera background effects (#1416).
 *
 * The effect runs as a RealtimeKit *video middleware* (`meeting.self
 * .addVideoMiddleware`, pinned SDK 2.1.0): RealtimeKit draws each raw camera
 * frame onto a canvas, calls the middleware, and publishes the canvas. So the
 * preview, the local tile and every viewer all see the same processed track.
 *
 * Cloudflare's own `@cloudflare/realtimekit-virtual-background` was rejected:
 * it fetches its WebAssembly and model from a hard-coded Cloudflare CDN with no
 * integrity check and no way to point it elsewhere. The processor here
 * (`video-effects-processor.ts`) uses MediaPipe's selfie segmenter instead,
 * and every byte it loads (loader script, wasm, model) is served from our own
 * origin as a build asset. Nothing new crosses the CSP.
 *
 * This module is the policy half: support detection and the controller that
 * attaches/detaches the middleware. It has no DOM or MediaPipe imports so it
 * can be unit-tested under `node --test`.
 */

export type BackgroundPresetId = "studio" | "dusk" | "forest";

export type VideoEffect =
  | { kind: "none" }
  | { kind: "blur" }
  | { kind: "preset"; id: BackgroundPresetId }
  | { kind: "image"; image: CanvasImageSource; width: number; height: number };

export const BACKGROUND_PRESETS: readonly BackgroundPresetId[] = [
  "studio",
  "dusk",
  "forest",
];

export type UnsupportedReason =
  "sdk" | "mobile-webkit" | "old-safari" | "wasm" | "canvas" | "low-power";

export type VideoEffectsSupport =
  { supported: true } | { supported: false; reason: UnsupportedReason };

export interface VideoEffectsEnvironment {
  /** `meeting.self.addVideoMiddleware` exists. */
  hasMiddlewareApi: boolean;
  userAgent: string;
  /** `navigator.maxTouchPoints` (iPadOS reports a Mac user agent). */
  maxTouchPoints?: number;
  hardwareConcurrency?: number;
  /** `navigator.deviceMemory` in GiB (Chromium only). */
  deviceMemory?: number;
  /** WebAssembly with fixed-width SIMD is available. */
  wasmSimd: boolean;
  /** `HTMLCanvasElement.prototype.captureStream` exists. */
  canvasCaptureStream: boolean;
}

/** Below this the segmenter starves the encoder; leave the camera alone. */
const MIN_CORES = 4;
const MIN_MEMORY_GIB = 4;

function isIosLike(userAgent: string, maxTouchPoints = 0): boolean {
  if (/iPhone|iPad|iPod/i.test(userAgent)) return true;
  // iPadOS 13+ requests the desktop site with a Macintosh user agent.
  return /Macintosh/i.test(userAgent) && maxTouchPoints > 1;
}

function safariMajor(userAgent: string): number | null {
  if (!/Safari\//.test(userAgent)) return null;
  if (
    /Chrome\/|Chromium\/|CriOS\/|Edg\/|OPR\/|Firefox\/|FxiOS\//.test(userAgent)
  )
    return null;
  const match = userAgent.match(/Version\/(\d+)/);
  return match ? Number(match[1]) : null;
}

/**
 * Decide whether to offer effects at all. RealtimeKit itself refuses
 * middleware on older WebKit and Cloudflare's own transformer excludes iOS;
 * mobile WebKit also throttles canvas capture hard enough that the outgoing
 * video would stutter. Low-core / low-memory devices are excluded because
 * per-frame segmentation competes with the encoder for the same CPU.
 */
export function detectVideoEffectsSupport(
  env: VideoEffectsEnvironment,
): VideoEffectsSupport {
  if (!env.hasMiddlewareApi) return { supported: false, reason: "sdk" };
  if (isIosLike(env.userAgent, env.maxTouchPoints))
    return { supported: false, reason: "mobile-webkit" };
  const safari = safariMajor(env.userAgent);
  if (safari !== null && safari < 17)
    return { supported: false, reason: "old-safari" };
  if (!env.wasmSimd) return { supported: false, reason: "wasm" };
  if (!env.canvasCaptureStream) return { supported: false, reason: "canvas" };
  if (
    (env.hardwareConcurrency !== undefined &&
      env.hardwareConcurrency < MIN_CORES) ||
    (env.deviceMemory !== undefined && env.deviceMemory < MIN_MEMORY_GIB)
  )
    return { supported: false, reason: "low-power" };
  return { supported: true };
}

/** Smallest valid module using a v128 instruction (wasm-feature-detect). */
const WASM_SIMD_PROBE = new Uint8Array([
  0, 97, 115, 109, 1, 0, 0, 0, 1, 5, 1, 96, 0, 1, 123, 3, 2, 1, 0, 10, 10, 1, 8,
  0, 65, 0, 253, 15, 253, 98, 11,
]);

/** Read the live browser environment. Safe to call during SSR (unsupported). */
export function readVideoEffectsEnvironment(
  self: unknown,
): VideoEffectsEnvironment {
  const nav: (Navigator & { deviceMemory?: number }) | undefined =
    typeof navigator === "undefined" ? undefined : navigator;
  let wasmSimd = false;
  try {
    wasmSimd =
      typeof WebAssembly === "object" && WebAssembly.validate(WASM_SIMD_PROBE);
  } catch {
    wasmSimd = false;
  }
  return {
    hasMiddlewareApi:
      typeof (self as { addVideoMiddleware?: unknown } | null)
        ?.addVideoMiddleware === "function" &&
      typeof (self as { removeVideoMiddleware?: unknown } | null)
        ?.removeVideoMiddleware === "function",
    userAgent: nav?.userAgent ?? "",
    maxTouchPoints: nav?.maxTouchPoints,
    hardwareConcurrency: nav?.hardwareConcurrency,
    deviceMemory: nav?.deviceMemory,
    wasmSimd,
    canvasCaptureStream:
      typeof HTMLCanvasElement !== "undefined" &&
      typeof HTMLCanvasElement.prototype.captureStream === "function",
  };
}

/** RealtimeKit's per-frame middleware shape (see `VideoMiddleware` in the SDK). */
export type FrameMiddleware = () => Promise<
  (canvas: HTMLCanvasElement, ctx: CanvasRenderingContext2D) => Promise<void>
>;

export interface VideoEffectsProcessor {
  middleware: FrameMiddleware;
  setEffect(effect: Exclude<VideoEffect, { kind: "none" }>): void;
  /** Called at most once, after the processor has switched to fail-closed. */
  onFailure(listener: (error: unknown) => void): void;
  close(): void;
}

/** The subset of `meeting.self` this feature touches. */
export interface MiddlewareHost {
  addVideoMiddleware(
    middleware: FrameMiddleware,
  ): Promise<{ success: boolean; message?: string } | void>;
  removeVideoMiddleware(
    middleware: FrameMiddleware,
  ): Promise<{ success: boolean; message?: string } | void>;
}

export type VideoEffectsStatus =
  | { state: "off" }
  | { state: "loading"; effect: VideoEffect }
  | { state: "active"; effect: VideoEffect }
  | { state: "unsupported"; reason: UnsupportedReason }
  /**
   * `failClosed` means the middleware is still attached and is sending a fully
   * blurred frame, so the background the user chose to hide is not exposed by
   * the failure. Choosing "off" detaches it and sends the raw camera.
   */
  | {
      state: "failed";
      stage: "load" | "attach" | "process";
      failClosed: boolean;
    };

export interface VideoEffectsController {
  readonly status: VideoEffectsStatus;
  setEffect(effect: VideoEffect): Promise<void>;
  dispose(): Promise<void>;
}

export function createVideoEffectsController(options: {
  host: MiddlewareHost;
  support: VideoEffectsSupport;
  loadProcessor: () => Promise<VideoEffectsProcessor>;
  onStatus: (status: VideoEffectsStatus) => void;
}): VideoEffectsController {
  const { host, support, loadProcessor, onStatus } = options;
  let status: VideoEffectsStatus = support.supported
    ? { state: "off" }
    : { state: "unsupported", reason: support.reason };
  let processor: VideoEffectsProcessor | null = null;
  let loading: Promise<VideoEffectsProcessor> | null = null;
  let attached = false;
  let processorFailed = false;
  let generation = 0;
  let disposed = false;

  const set = (next: VideoEffectsStatus) => {
    status = next;
    if (!disposed) onStatus(next);
  };

  const getProcessor = () => {
    if (processor) return Promise.resolve(processor);
    loading ??= loadProcessor().then(
      (loaded) => {
        if (disposed) {
          loaded.close();
          throw new Error("disposed");
        }
        processor = loaded;
        loaded.onFailure(() => {
          processorFailed = true;
          if (disposed || !attached) return;
          set({ state: "failed", stage: "process", failClosed: true });
        });
        return loaded;
      },
      (error) => {
        loading = null;
        throw error;
      },
    );
    return loading;
  };

  const detach = async () => {
    if (!attached || !processor) return;
    attached = false;
    try {
      await host.removeVideoMiddleware(processor.middleware);
    } catch {
      /* The track is being rebuilt or torn down; nothing else to undo. */
    }
  };

  return {
    get status() {
      return status;
    },
    async setEffect(effect) {
      if (disposed || status.state === "unsupported") return;
      const mine = ++generation;
      if (effect.kind === "none") {
        await detach();
        if (processorFailed && !attached) {
          // A failed segmenter stays fail-closed for good; the next effect
          // starts from a fresh one.
          processor?.close();
          processor = null;
          loading = null;
          processorFailed = false;
        }
        if (mine === generation) set({ state: "off" });
        return;
      }
      if (processorFailed && attached) {
        // Still sending the fail-closed blur. Changing the effect cannot
        // revive it; only "off" (raw camera) or a fresh start can.
        set({ state: "failed", stage: "process", failClosed: true });
        return;
      }
      set({ state: "loading", effect });
      let loaded: VideoEffectsProcessor;
      try {
        loaded = await getProcessor();
      } catch {
        if (mine === generation && !disposed)
          set({ state: "failed", stage: "load", failClosed: false });
        return;
      }
      if (mine !== generation || disposed) return;
      loaded.setEffect(effect);
      if (!attached) {
        attached = true;
        let result: { success: boolean; message?: string } | void;
        try {
          result = await host.addVideoMiddleware(loaded.middleware);
        } catch {
          result = { success: false };
        }
        if (result && result.success === false) {
          attached = false;
          if (mine === generation && !disposed)
            set({ state: "failed", stage: "attach", failClosed: false });
          return;
        }
        if (mine !== generation || disposed) return;
      }
      set({ state: "active", effect });
    },
    async dispose() {
      if (disposed) return;
      generation++;
      await detach();
      disposed = true;
      processor?.close();
      processor = null;
    },
  };
}
