/**
 * Outgoing-camera background effects (#1416).
 *
 * The effect runs as a RealtimeKit *video middleware* (`meeting.self
 * .addVideoMiddleware`, pinned SDK 2.2.0): RealtimeKit draws each raw camera
 * frame onto a canvas, calls the middleware, and publishes the canvas. So the
 * preview can show the local output track. Remote delivery may lag behind.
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
  readonly videoEnabled?: boolean;
  readonly videoTrack?: MediaStreamTrack;
  readonly rawVideoTrack?: MediaStreamTrack;
  disableVideo?(): Promise<void>;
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
  | { state: "waiting"; effect: VideoEffect }
  | { state: "stopped" }
  | { state: "active"; effect: VideoEffect }
  | { state: "unsupported"; reason: UnsupportedReason }
  /**
   * `failClosed` means the middleware is still attached and is sending a fully
   * blurred frame, so the background the user chose to hide is not exposed by
   * the failure. Choosing "off" detaches it and sends the raw camera.
   */
  | {
      state: "failed";
      stage: "load" | "attach" | "remove" | "process" | "track";
      failClosed: boolean;
    };

export interface VideoEffectsController {
  readonly status: VideoEffectsStatus;
  setEffect(effect: VideoEffect): Promise<void>;
  refresh(): void;
  dispose(): Promise<void>;
}

// RealtimeKit mutates its middleware list before awaiting track replacement.
// A second mutation cannot safely overtake the first, even across a remount.
const operations = new WeakMap<MiddlewareHost, Promise<void>>();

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
  let registration: "absent" | "confirmed" | "uncertain" = "absent";
  let applied: VideoEffect | null = null;
  let processorFailed = false;
  let stopAttempt: MediaStreamTrack | undefined;
  let generation = 0;
  let closing: Promise<void> | undefined;

  const enqueue = (work: () => Promise<void>) => {
    const previous = operations.get(host) ?? Promise.resolve();
    const next = previous.then(work, work);
    operations.set(host, next);
    return next;
  };

  const set = (next: VideoEffectsStatus) => {
    if (closing) return;
    status = next;
    onStatus(next);
  };

  const live = (track?: MediaStreamTrack): track is MediaStreamTrack =>
    track?.readyState === "live" &&
    typeof track.id === "string" &&
    track.id.length > 0;

  const rawOutput = () => {
    const track = host.videoTrack;
    return host.videoEnabled && live(track) && track === host.rawVideoTrack
      ? track
      : undefined;
  };

  // Stop only a positively identified live raw camera. A queued stop must
  // not affect a different device or override an explicit "No effect".
  const stopRawCamera = () => {
    const track = rawOutput();
    if (!track || !host.disableVideo || stopAttempt === track) return;
    const mine = generation;
    void enqueue(async () => {
      if (mine !== generation || rawOutput() !== track || stopAttempt === track)
        return;
      stopAttempt = track;
      try {
        await host.disableVideo?.();
      } catch {
        // The current camera state determines the warning, even on failure.
      }
      if (mine === generation) refresh();
    });
  };

  // An acknowledged registration can be dormant with the camera off. SDK
  // 2.2 also catches some transformation errors and returns the raw track.
  const refresh = () => {
    if (closing || !applied) return;
    const { videoEnabled, videoTrack, rawVideoTrack } = host;
    if (videoEnabled === false) {
      if (stopAttempt) {
        if (status.state !== "stopped") set({ state: "stopped" });
      } else if (status.state !== "waiting") {
        set({ state: "waiting", effect: applied });
      }
      return;
    }
    if (
      !videoEnabled ||
      !live(videoTrack) ||
      !live(rawVideoTrack) ||
      videoTrack.id === rawVideoTrack.id
    ) {
      if (status.state !== "failed" || status.stage !== "track")
        set({ state: "failed", stage: "track", failClosed: false });
      stopRawCamera();
      return;
    }
    stopAttempt = undefined;
    if (processorFailed) {
      if (status.state !== "failed" || status.stage !== "process")
        set({ state: "failed", stage: "process", failClosed: true });
    } else if (status.state !== "active") {
      set({ state: "active", effect: applied });
    }
  };

  const closeProcessor = () => {
    const previous = processor;
    processor = null;
    processorFailed = false;
    stopAttempt = undefined;
    previous?.close();
  };

  const detach = async () => {
    if (registration === "absent" || !processor) return true;
    // A failed removal can leave the registration and the track out of sync.
    // Don't assume either success or an intact effect until a retry confirms.
    registration = "uncertain";
    try {
      const result = await host.removeVideoMiddleware(processor.middleware);
      if (result?.success !== true) return false;
      registration = "absent";
      return true;
    } catch {
      return false;
    }
  };

  return {
    get status() {
      return status;
    },
    refresh,
    setEffect(effect) {
      if (closing || !support.supported) return Promise.resolve();
      const mine = ++generation;
      applied = null;
      set({ state: "loading", effect });
      return enqueue(async () => {
        if (mine !== generation) return;
        if (effect.kind === "none" || registration === "uncertain") {
          if (!(await detach())) {
            if (mine === generation)
              set({ state: "failed", stage: "remove", failClosed: false });
            return;
          }
          closeProcessor();
          if (mine !== generation) return;
          if (effect.kind === "none") {
            set({ state: "off" });
            return;
          }
        }
        if (!processor) {
          try {
            const loaded = await loadProcessor();
            processor = loaded;
            loaded.onFailure(() => {
              if (processor !== loaded || closing) return;
              processorFailed = true;
              refresh();
            });
          } catch {
            if (mine === generation)
              set({ state: "failed", stage: "load", failClosed: false });
            return;
          }
          if (mine !== generation) return;
        }
        if (!processorFailed) processor.setEffect(effect);
        if (registration !== "confirmed") {
          registration = "uncertain";
          try {
            const result = await host.addVideoMiddleware(processor.middleware);
            if (result?.success === true) registration = "confirmed";
            else if (result?.success === false) registration = "absent";
          } catch {
            // The provider may have registered the middleware before throwing.
          }
          if (registration !== "confirmed") {
            if (registration === "absent") closeProcessor();
            if (mine === generation)
              set({ state: "failed", stage: "attach", failClosed: false });
            return;
          }
        }
        if (mine !== generation) return;
        applied = effect;
        refresh();
      });
    },
    dispose() {
      if (closing) return closing;
      generation++;
      applied = null;
      closing = enqueue(async () => {
        // Unmount can precede meeting.leave(). Only an explicit "No effect"
        // should switch a live, protected camera back to an unfiltered track.
        try {
          if (registration !== "absent" && host.videoEnabled) {
            await host.disableVideo?.();
            if (host.videoEnabled) return;
          }
          await detach();
        } catch {
          // Leave protection registered if the camera did not stop.
        } finally {
          // A closed processor obscures any further frames it receives.
          closeProcessor();
        }
      });
      return closing;
    },
  };
}
