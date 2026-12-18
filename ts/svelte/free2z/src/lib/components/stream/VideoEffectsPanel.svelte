<script lang="ts">
  /**
   * Background effects + outgoing-video preview for the local participant
   * (#1416). Effects are off until the user picks one; the preview always
   * shows `meeting.self.videoTrack`, the exact track RealtimeKit publishes
   * (middleware output included), not the raw camera.
   */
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
    videoEnabled?: boolean;
    videoTrack?: MediaStreamTrack;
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
  let choice = $state<Choice>("none");
  let imageError = $state(false);
  let imageEffect = $state<Extract<VideoEffect, { kind: "image" }> | null>(
    null,
  );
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
    const handle = createVideoEffectsController({
      host: self,
      support,
      loadProcessor,
      onStatus: (next) => {
        status = next;
        // Nothing was applied: don't leave an effect looking selected.
        if (next.state === "failed" && !next.failClosed) choice = "none";
      },
    });
    controller = handle;
    status = handle.status;
    choice = "none";
    const sync = () => {
      videoEnabled = Boolean(self.videoEnabled);
      track = self.videoEnabled ? (self.videoTrack ?? null) : null;
    };
    sync();
    self.on?.("videoUpdate", sync);
    return () => {
      self.off?.("videoUpdate", sync);
      controller = null;
      void handle.dispose();
    };
  });

  $effect(() => {
    if (!video) return;
    const current = track;
    video.srcObject = current ? new MediaStream([current]) : null;
    return () => {
      if (video) video.srcObject = null;
    };
  });

  function effectFor(next: Choice): VideoEffect | null {
    if (next === "none") return { kind: "none" };
    if (next === "blur") return { kind: "blur" };
    if (next === "image") return imageEffect;
    return { kind: "preset", id: next };
  }

  function pick(next: Choice) {
    const effect = effectFor(next);
    if (!effect) return;
    choice = next;
    void controller?.setEffect(effect);
  }

  async function onImage(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    input.value = "";
    imageError = false;
    if (!file) return;
    if (
      !/^image\/(png|jpeg|webp)$/.test(file.type) ||
      file.size > MAX_IMAGE_BYTES
    ) {
      imageError = true;
      return;
    }
    try {
      // Decoded locally; the file is never uploaded.
      const bitmap = await createImageBitmap(file);
      imageEffect = {
        kind: "image",
        image: bitmap,
        width: bitmap.width,
        height: bitmap.height,
      };
      pick("image");
    } catch {
      imageError = true;
    }
  }

  let unsupported = $derived(status.state === "unsupported");
  let busy = $derived(status.state === "loading");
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
          <!-- Muted: this is the outgoing picture only. Not mirrored, so it
               matches what viewers see. -->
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
                    "Your camera is off. Turn it on to preview what viewers see.",
                  )}
            </p>
          {/if}
        </div>
        <figcaption class="mt-1 text-xs text-zinc-300">
          {$t(
            "dashboard.stream.videoEffects.previewCaption",
            "Preview of the video you are sending",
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
              onchange={() => pick("none")}
            />
            {$t("dashboard.stream.videoEffects.off", "No effect")}
          </label>
          <label class="effect-option">
            <input
              type="radio"
              name={`${panelId}-effect`}
              checked={choice === "blur"}
              disabled={busy}
              onchange={() => pick("blur")}
            />
            {$t("dashboard.stream.videoEffects.blur", "Blur background")}
          </label>
          {#each BACKGROUND_PRESETS as preset (preset)}
            <label class="effect-option">
              <input
                type="radio"
                name={`${panelId}-effect`}
                checked={choice === preset}
                disabled={busy}
                onchange={() => pick(preset)}
              />
              {presetLabels[preset]}
            </label>
          {/each}
          {#if imageEffect}
            <label class="effect-option">
              <input
                type="radio"
                name={`${panelId}-effect`}
                checked={choice === "image"}
                disabled={busy}
                onchange={() => pick("image")}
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
            disabled={busy}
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
          "Loading background effects. The first time downloads about 11 MB.",
        )}
      {:else if status.state === "active"}
        {$t(
          "dashboard.stream.videoEffects.active",
          "Background effect is on for the video you send.",
        )}
      {:else if status.state === "off"}
        {$t(
          "dashboard.stream.videoEffects.inactive",
          "No background effect. Viewers see your camera as it is.",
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
    {:else if status.state === "failed"}
      <div
        role="alert"
        class="mt-1 text-red-300"
        data-testid="video-effects-error"
      >
        {#if status.failClosed}
          {$t(
            "dashboard.stream.videoEffects.failedClosed",
            "The background effect stopped working. To keep your background hidden, your whole picture is blurred. Choose No effect to send your camera as it is.",
          )}
        {:else}
          {$t(
            "dashboard.stream.videoEffects.failedOpen",
            "The background effect could not start. Your camera is being sent without an effect.",
          )}
        {/if}
      </div>
    {/if}
  </section>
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
