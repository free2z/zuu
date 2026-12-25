<script lang="ts">
  import { onMount } from "svelte";
  import VideoEffectsPanel from "$lib/components/stream/VideoEffectsPanel.svelte";
  import type { FrameMiddleware } from "$lib/utils/video-effects";
  import {
    createProcessorWith,
    loadVideoEffectsProcessor,
    type Segmenter,
  } from "$lib/utils/video-effects-processor";

  const W = 64;
  const H = 36;
  const calls: string[] = [];
  let broken = false;
  let fixtureReady = $state(false);

  // Synthetic segmenter: the left half of the frame is "the person".
  const segmenter: Segmenter = {
    segment(input) {
      if (broken) throw new Error("segmenter lost its GPU context");
      const { width, height } = input;
      const mask = new Float32Array(width * height);
      for (let y = 0; y < height; y++)
        for (let x = 0; x < width / 2; x++) mask[y * width + x] = 1;
      return { mask, width, height };
    },
    close: () => calls.push("segmenter:close"),
  };

  const camera = document.createElement("canvas");
  camera.width = W;
  camera.height = H;
  const processed = camera.cloneNode() as HTMLCanvasElement;
  const processedTrack = processed.captureStream(5).getVideoTracks()[0];
  const listeners = new Set<(...args: any[]) => void>();
  let middleware: FrameMiddleware | null = null;
  let middlewareFrame: Awaited<ReturnType<FrameMiddleware>> | null = null;
  let failTransform = false;
  let failStop = false;
  let removal: ReturnType<typeof delay> | null = null;
  let rejectedAdd: ReturnType<typeof delay> | null = null;
  let decoded: ImageBitmap | null = null;
  const decode = delay();

  function delay() {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => (release = resolve));
    return { pending, release };
  }

  async function rebuildTrack() {
    middlewareFrame =
      self.videoEnabled && middleware ? await middleware() : null;
    // RealtimeKit can acknowledge registration but publish the raw track
    // when the video transformer fails to start, including on camera restart.
    if (failTransform) middlewareFrame = null;
    self.videoTrack = middlewareFrame ? processedTrack : self.rawVideoTrack;
    const { videoEnabled, videoTrack } = self;
    listeners.forEach((fn) => fn({ videoEnabled, videoTrack }));
  }

  function cameraOn() {
    self.videoEnabled = true;
    self.rawVideoTrack = camera.captureStream(5).getVideoTracks()[0];
    return rebuildTrack();
  }

  function cameraOff() {
    self.videoEnabled = false;
    self.rawVideoTrack?.stop();
    self.rawVideoTrack = undefined;
    return rebuildTrack();
  }

  const self = {
    videoEnabled: false,
    videoTrack: undefined as MediaStreamTrack | undefined,
    rawVideoTrack: undefined as MediaStreamTrack | undefined,
    on: (event: string, fn: (...args: any[]) => void) => {
      if (event === "videoUpdate") listeners.add(fn);
    },
    off: (event: string, fn: (...args: any[]) => void) => {
      if (event === "videoUpdate") listeners.delete(fn);
    },
    async disableVideo() {
      calls.push("disableVideo");
      if (failStop) throw new Error("camera did not stop");
      await cameraOff();
    },
    async enableVideo() {
      calls.push("enableVideo");
      await cameraOn();
    },
    async addVideoMiddleware(next: FrameMiddleware) {
      calls.push("add");
      if (rejectedAdd) {
        await rejectedAdd.pending;
        rejectedAdd = null;
        return { success: false, message: "registration rejected" };
      }
      middleware = next;
      await rebuildTrack();
      return { success: true, message: "ok" };
    },
    async removeVideoMiddleware() {
      calls.push("remove");
      if (removal) {
        await removal.pending;
        removal = null;
        calls.push("remove:released");
      }
      middleware = null;
      await rebuildTrack();
      return { success: true, message: "ok" };
    },
  };
  const meeting = { self };

  const unsupportedMeeting = {
    self: {
      addVideoMiddleware: async () => {
        calls.push("unsupported:add");
        return { success: true };
      },
      removeVideoMiddleware: async () => ({ success: true }),
    },
  };
  const lowPower = {
    hasMiddlewareApi: true,
    userAgent: navigator.userAgent,
    hardwareConcurrency: 2,
    wasmSimd: true,
    canvasCaptureStream: true,
  };
  const capable = { ...lowPower, hardwareConcurrency: 8, deviceMemory: 8 };

  /** Do what RealtimeKit does per tick: raw frame in, middleware, read back. */
  async function runFrame() {
    if (!self.videoTrack) throw new Error("no outgoing track");
    const canvas = self.videoTrack === processedTrack ? processed : camera;
    const ctx = canvas.getContext("2d")!;
    ctx.fillStyle = "rgb(255,0,0)"; // person
    ctx.fillRect(0, 0, W / 2, H);
    ctx.fillStyle = "rgb(0,255,0)"; // background
    ctx.fillRect(W / 2, 0, W / 2, H);
    // A stripe next to the green sample makes a blur distinguishable from raw.
    ctx.fillStyle = "#000";
    ctx.fillRect(W - 7, 0, 2, H);
    if (middlewareFrame) await middlewareFrame(canvas, ctx);
    const px = (x: number, y: number) =>
      Array.from(ctx.getImageData(x, y, 1, 1).data.slice(0, 3));
    return {
      person: px(4, H / 2),
      edge: px(W / 2 - 1, H / 2),
      background: px(W - 4, H / 2),
    };
  }

  onMount(() => {
    (window as any).__effectsFixture = {
      calls,
      cameraOn,
      cameraOff,
      fallbackToRaw({ stopFails = false } = {}) {
        // A running transformer can also be lost without a videoUpdate.
        failTransform = true;
        failStop = stopFails;
        middlewareFrame = null;
        self.videoTrack = self.rawVideoTrack;
      },
      holdRemoval() {
        removal = delay();
      },
      releaseRemoval: () => removal!.release(),
      holdAdd() {
        rejectedAdd = delay();
      },
      rejectAdd: () => rejectedAdd!.release(),
      holdImageDecode() {
        // Decode a real PNG but delay delivery of its bitmap to the panel.
        const original = window.createImageBitmap;
        window.createImageBitmap = async (source: ImageBitmapSource) => {
          window.createImageBitmap = original;
          decoded = await window.createImageBitmap(source);
          await decode.pending;
          return decoded;
        };
        return camera.toDataURL("image/png").split(",")[1];
      },
      releaseImage: decode.release,
      bitmapWidth: () => decoded?.width,
      previewTrackId() {
        const video = document.querySelector(
          "[data-testid=supported] [data-testid=video-effects-preview]",
        ) as HTMLVideoElement | null;
        const stream = video?.srcObject;
        return stream instanceof MediaStream
          ? (stream.getVideoTracks()[0]?.id ?? null)
          : null;
      },
      get cameraTrackId() {
        return self.rawVideoTrack?.id;
      },
      processedTrackId: processedTrack.id,
      runFrame,
      breakSegmenter: () => (broken = true),
      async realSegmenterFrame() {
        // The production loader: same-origin loader script, wasm and
        // integrity-pinned model, then one frame through the real model.
        const processor = await loadVideoEffectsProcessor();
        let failure: unknown = null;
        processor.onFailure((error) => (failure = String(error)));
        processor.setEffect({ kind: "preset", id: "studio" });
        const frame = await processor.middleware();
        const canvas = document.createElement("canvas");
        canvas.width = 320;
        canvas.height = 180;
        const ctx = canvas.getContext("2d")!;
        ctx.fillStyle = "#808080";
        ctx.fillRect(0, 0, 320, 180);
        await frame(canvas, ctx);
        processor.close();
        return { failure };
      },
    };
    fixtureReady = true;
  });
</script>

<main
  class="bg-black p-4"
  data-testid="effects-fixture-ready"
  data-ready={fixtureReady}
>
  <div class="flex flex-wrap gap-2" data-testid="supported">
    <VideoEffectsPanel
      {meeting}
      environment={capable}
      loadProcessor={async () => createProcessorWith(segmenter)}
    />
  </div>
  <div class="flex flex-wrap gap-2" data-testid="unsupported">
    <VideoEffectsPanel meeting={unsupportedMeeting} environment={lowPower} />
  </div>
</main>
