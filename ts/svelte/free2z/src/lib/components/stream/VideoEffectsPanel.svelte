<script lang="ts">
  /**
   * Background effects + outgoing-video preview for the local participant
   * (#1416). Effects are off until the user picks one; the preview always
   * follows RealtimeKit's local output track, including raw fallback.
   */
  import { untrack } from "svelte";
  import { tStore as t } from "$lib/i18n";
  import { Button } from "$lib/components/ui/button";
  import {
    BACKGROUND_PRESETS,
    createVideoEffectsController,
    detectVideoEffectsSupport,
    readVideoEffectsEnvironment,
    type BackgroundPresetId,
    type MiddlewareHost,
    type VideoEffect,
    type VideoEffectsController,
    type VideoEffectsEnvironment,
    type VideoEffectsProcessor,
    type VideoEffectsStatus,
  } from "$lib/utils/video-effects";

  type SelfLike = MiddlewareHost & {
    on?(event: string, listener: (...args: any[]) => void): unknown;
    off?(event: string, listener: (...args: any[]) => void): unknown;
  };

  let {
    meeting,
    loadProcessor = async () =>
      (
        await import("$lib/utils/video-effects-processor")
      ).loadVideoEffectsProcessor(),
    environment,
  }: {
    meeting: { self: SelfLike };
    loadProcessor?: () => Promise<VideoEffectsProcessor>;
    /** Test seam; defaults to the live browser. */
    environment?: VideoEffectsEnvironment;
  } = $props();

  const MAX_IMAGE_BYTES = 15 * 1024 * 1024;
  type Choice = "none" | "blur" | BackgroundPresetId | "image";

  let open = $state(false);
  let status = $state<VideoEffectsStatus>({ state: "off" });
  let choice = $state<Choice | null>("none");
  let imageError = $state(false);
  let bitmap = $state.raw<ImageBitmap | null>(null);
  let imageRequest = 0;
  let videoEnabled = $state(false);
  let track = $state<MediaStreamTrack | null>(null);
  let video = $state<HTMLVideoElement | null>(null);
  let controller: VideoEffectsController | null = null;
  const panelId = `video-effects-${Math.random().toString(36).slice(2, 9)}`;

  $effect(() => {
    const self = meeting.self;
    const support = detectVideoEffectsSupport(
      environment ?? readVideoEffectsEnvironment(self),
    );
    const syncPreview = () => {
      videoEnabled = Boolean(self.videoEnabled);
      const outgoing = self.videoTrack;
      track =
        self.videoEnabled && outgoing?.readyState === "live" ? outgoing : null;
    };
    const handle = createVideoEffectsController({
      host: self,
      support,
      loadProcessor,
      onStatus: (next) => {
        status = next;
        syncPreview();
        if (next.state === "failed") {
          if (next.stage === "load" || next.stage === "attach") choice = "none";
          // A failed removal leaves the provider's state uncertain. Allow
          // either radio (including No effect) to request a retry.
          if (next.stage === "remove") choice = null;
        }
      },
    });
    controller = handle;
    status = handle.status;
    choice = "none";
    imageError = false;
    const sync = () => {
      if (controller !== handle) return;
      syncPreview();
      handle.refresh();
    };
    untrack(sync);
    self.on?.("videoUpdate", sync);
    // SDK 2.2 can fall back to raw video without a videoUpdate (e.g. a
    // failed constraints update). Check even when the panel is collapsed.
    const timer = setInterval(sync, 500);
    return () => {
      clearInterval(timer);
      self.off?.("videoUpdate", sync);
      controller = null;
      imageRequest++;
      const previous = bitmap;
      bitmap = null;
      void handle.dispose().finally(() => previous?.close());
    };
  });

  $effect(() => {
    const preview = video;
    if (!preview) return;
    preview.srcObject = track ? new MediaStream([track]) : null;
    return () => {
      preview.srcObject = null;
    };
  });

  function effectFor(next: Choice): VideoEffect | null {
    if (next === "none") return { kind: "none" };
    if (next === "blur") return { kind: "blur" };
    if (next === "image")
      return bitmap
        ? {
            kind: "image",
            image: bitmap,
            width: bitmap.width,
            height: bitmap.height,
          }
        : null;
    return { kind: "preset", id: next };
  }

  function pick(next: Choice) {
    const effect = effectFor(next);
    if (!effect) return;
    imageRequest++;
    imageError = false;
    choice = next;
    return controller?.setEffect(effect);
  }

  async function onImage(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    input.value = "";
    if (!file) return;
    const request = ++imageRequest;
    imageError = false;
    if (
      !/^image\/(png|jpeg|webp)$/.test(file.type) ||
      file.size > MAX_IMAGE_BYTES
    ) {
      imageError = true;
      return;
    }
    let decoded: ImageBitmap;
    try {
      decoded = await createImageBitmap(file);
    } catch {
      if (request === imageRequest) imageError = true;
      return;
    }
    if (request !== imageRequest) {
      decoded.close();
      return;
    }
    const previous = bitmap;
    bitmap = decoded;
    await pick("image");
    previous?.close();
  }

  let unsupported = $derived(status.state === "unsupported");
  let presetLabels = $derived<Record<BackgroundPresetId, string>>({
    studio: $t("dashboard.stream.videoEffects.presetStudio", "Studio"),
    dusk: $t("dashboard.stream.videoEffects.presetDusk", "Dusk"),
    forest: $t("dashboard.stream.videoEffects.presetForest", "Forest"),
  });
</script>

<div class="contents">
  <Button
    size="sm"
    variant="secondary"
    class="border border-white/10 bg-black/50 text-white hover:bg-black/70"
    aria-expanded={open}
    aria-controls={panelId}
    data-testid="video-effects-toggle"
    onclick={() => (open = !open)}
  >
    {$t("dashboard.stream.videoEffects.toggle", "Camera preview & background")}
  </Button>

  <section
    id={panelId}
    hidden={!open}
    data-testid="video-effects-panel"
    aria-label={$t(
      "dashboard.stream.videoEffects.title",
      "Camera preview and background",
    )}
    class="w-full basis-full rounded-lg border border-white/10 bg-black/60 p-3 text-sm text-white"
  >
    <div class="flex flex-wrap items-start gap-4">
      <figure class="m-0 w-full max-w-xs">
        <div
          class="relative aspect-video w-full overflow-hidden rounded-md bg-zinc-900"
        >
          <!-- Show the local output muted and without mirroring. -->
          <video
            bind:this={video}
            data-testid="video-effects-preview"
            class="h-full w-full object-contain"
            class:invisible={!track}
            autoplay
            muted
            playsinline
          ></video>
          {#if !track}
            <p
              class="absolute inset-0 m-0 flex items-center justify-center p-2 text-center text-zinc-300"
              data-testid="video-effects-camera-off"
            >
              {videoEnabled
                ? $t(
                    "dashboard.stream.videoEffects.previewStarting",
                    "Waiting for your camera…",
                  )
                : $t(
                    "dashboard.stream.videoEffects.cameraOff",
                    "Your camera is off. Turn it on to check your preview.",
                  )}
            </p>
          {/if}
        </div>
        <figcaption class="mt-1 text-xs text-zinc-300">
          {$t(
            "dashboard.stream.videoEffects.previewCaption",
            "Outgoing camera preview",
          )}
        </figcaption>
      </figure>

      <fieldset class="min-w-0 flex-1" disabled={unsupported}>
        <legend class="mb-2 font-semibold">
          {$t("dashboard.stream.videoEffects.legend", "Background")}
        </legend>
        <div class="flex flex-wrap gap-2">
          <label class="effect-option">
            <input
              type="radio"
              name={`${panelId}-effect`}
              checked={choice === "none"}
              onclick={() => pick("none")}
            />
            {$t("dashboard.stream.videoEffects.off", "No effect")}
          </label>
          <label class="effect-option">
            <input
              type="radio"
              name={`${panelId}-effect`}
              checked={choice === "blur"}
              onclick={() => pick("blur")}
            />
            {$t("dashboard.stream.videoEffects.blur", "Blur background")}
          </label>
          {#each BACKGROUND_PRESETS as preset (preset)}
            <label class="effect-option">
              <input
                type="radio"
                name={`${panelId}-effect`}
                checked={choice === preset}
                onclick={() => pick(preset)}
              />
              {presetLabels[preset]}
            </label>
          {/each}
          {#if bitmap}
            <label class="effect-option">
              <input
                type="radio"
                name={`${panelId}-effect`}
                checked={choice === "image"}
                onclick={() => pick("image")}
              />
              {$t("dashboard.stream.videoEffects.image", "Your image")}
            </label>
          {/if}
        </div>
        <label class="mt-3 block text-xs text-zinc-300">
          {$t(
            "dashboard.stream.videoEffects.upload",
            "Use your own image (PNG, JPEG or WebP, up to 15 MB). It stays on this device.",
          )}
          <input
            type="file"
            accept="image/png,image/jpeg,image/webp"
            class="mt-1 block w-full text-xs"
            data-testid="video-effects-upload"
            onchange={onImage}
          />
        </label>
        {#if imageError}
          <p role="alert" class="mt-2 text-red-300">
            {$t(
              "dashboard.stream.videoEffects.imageError",
              "That image could not be used. Choose a PNG, JPEG or WebP file under 15 MB.",
            )}
          </p>
        {/if}
      </fieldset>
    </div>

    <p role="status" class="mt-3" data-testid="video-effects-status">
      {#if status.state === "loading"}
        {$t(
          "dashboard.stream.videoEffects.loading",
          "Changing background. Your camera may be sent without an effect.",
        )}
      {:else if status.state === "waiting"}
        {$t(
          "dashboard.stream.videoEffects.waiting",
          "Effect selected. Check the preview when you turn on your camera.",
        )}
      {:else if status.state === "active"}
        {$t(
          "dashboard.stream.videoEffects.active",
          "Background effect is on in your camera preview.",
        )}
      {:else if status.state === "off"}
        {$t(
          "dashboard.stream.videoEffects.inactive",
          "No background effect. When the camera is on, viewers can see your surroundings.",
        )}
      {/if}
    </p>

    {#if status.state === "unsupported"}
      <p
        role="note"
        class="mt-1 text-amber-200"
        data-testid="video-effects-unsupported"
      >
        {#if status.reason === "low-power"}
          {$t(
            "dashboard.stream.videoEffects.unsupportedLowPower",
            "Background effects are not available on this device because it may not have enough processing power. Your preview still works.",
          )}
        {:else}
          {$t(
            "dashboard.stream.videoEffects.unsupportedBrowser",
            "Background effects are not available in this browser. Try a recent desktop Chrome, Edge or Firefox. Your preview still works.",
          )}
        {/if}
      </p>
    {/if}
  </section>

  {#if status.state === "failed" || status.state === "stopped"}
    <div
      role="alert"
      class="w-full basis-full rounded-md bg-black/80 p-2 text-sm text-red-200"
      data-testid="video-effects-error"
    >
      {#if status.state === "stopped"}
        {$t(
          "dashboard.stream.videoEffects.stopped",
          "Camera turned off because the background effect failed. Choose No effect to clear it. Turn your camera on again only when ready.",
        )}
      {:else if status.failClosed}
        {$t(
          "dashboard.stream.videoEffects.failedClosed",
          "The effect stopped. Your whole picture is blurred or hidden. Choose No effect to send your camera as it is.",
        )}
      {:else if status.stage === "remove"}
        {$t(
          "dashboard.stream.videoEffects.removeFailed",
          "Could not confirm removal. Your camera may be sent without an effect. Choose No effect to retry.",
        )}
      {:else}
        {$t(
          "dashboard.stream.videoEffects.failedOpen",
          "Could not confirm the background effect. Your camera may be sent without an effect. Check the preview before continuing.",
        )}
      {/if}
    </div>
  {:else if !open && videoEnabled && status.state === "loading"}
    <p
      role="status"
      class="m-0 w-full basis-full rounded-md bg-black/80 p-2 text-sm text-white"
    >
      {$t(
        "dashboard.stream.videoEffects.loading",
        "Changing background. Your camera may be sent without an effect.",
      )}
    </p>
  {/if}
</div>

<style>
  .effect-option {
    display: inline-flex;
    align-items: center;
    gap: 0.375rem;
    min-height: 2.25rem;
    padding: 0.25rem 0.75rem;
    border: 1px solid rgb(255 255 255 / 0.15);
    border-radius: 999px;
    cursor: pointer;
  }
  .effect-option:has(input:checked) {
    border-color: rgb(255 255 255 / 0.7);
    background: rgb(255 255 255 / 0.12);
  }
  .effect-option:has(input:disabled) {
    cursor: not-allowed;
    opacity: 0.6;
  }
  .effect-option input:focus-visible {
    outline: 2px solid white;
    outline-offset: 2px;
  }
</style>
