<script lang="ts">
  import { onMount } from "svelte";
  import VideoEffectsPanel from "$lib/components/stream/VideoEffectsPanel.svelte";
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
  const cameraTrack = camera.captureStream(5).getVideoTracks()[0];
  const listeners = new Set<(...args: any[]) => void>();
  let middlewareFrame:
    | ((
        canvas: HTMLCanvasElement,
        ctx: CanvasRenderingContext2D,
      ) => Promise<void>)
    | null = null;

  const self = {
    videoEnabled: false,
    videoTrack: undefined as MediaStreamTrack | undefined,
    on: (event: string, fn: (...args: any[]) => void) => {
      if (event === "videoUpdate") listeners.add(fn);
    },
    off: (event: string, fn: (...args: any[]) => void) => {
      if (event === "videoUpdate") listeners.delete(fn);
    },
    async addVideoMiddleware(middleware: any) {
      calls.push("add");
      middlewareFrame = await middleware();
      return { success: true, message: "ok" };
    },
    async removeVideoMiddleware() {
      calls.push("remove");
      middlewareFrame = null;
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
    const canvas = document.createElement("canvas");
    canvas.width = W;
    canvas.height = H;
    const ctx = canvas.getContext("2d")!;
    ctx.fillStyle = "rgb(255,0,0)"; // person
    ctx.fillRect(0, 0, W / 2, H);
    ctx.fillStyle = "rgb(0,255,0)"; // background
    ctx.fillRect(W / 2, 0, W / 2, H);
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
      cameraOn() {
        self.videoEnabled = true;
        self.videoTrack = cameraTrack;
        listeners.forEach((fn) =>
          fn({ videoEnabled: true, videoTrack: cameraTrack }),
        );
      },
      previewTrackId() {
        const video = document.querySelector(
          "[data-testid=supported] [data-testid=video-effects-preview]",
        ) as HTMLVideoElement | null;
        const stream = video?.srcObject;
        return stream instanceof MediaStream
          ? (stream.getVideoTracks()[0]?.id ?? null)
          : null;
      },
      cameraTrackId: cameraTrack.id,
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
