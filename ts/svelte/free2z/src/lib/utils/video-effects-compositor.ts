/**
 * Canvas compositing for outgoing-camera background effects (#1416).
 *
 * Kept apart from the MediaPipe loader so the drawing can be exercised in a
 * browser test with a synthetic mask, without downloading the segmenter.
 */
import type { BackgroundPresetId, VideoEffect } from "$lib/utils/video-effects";

type Canvas2D = CanvasRenderingContext2D;
export type ActiveEffect = Exclude<VideoEffect, { kind: "none" }>;

const PRESET_STOPS: Record<BackgroundPresetId, [string, string, string]> = {
  studio: ["#2b3440", "#161b22", "#05070a"],
  dusk: ["#3b1d5c", "#a23b5f", "#f08a4b"],
  forest: ["#0f2e1d", "#1f5a3a", "#5d8f4e"],
};

function makeCanvas(width = 1, height = 1): HTMLCanvasElement {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  return canvas;
}

function context(canvas: HTMLCanvasElement): Canvas2D {
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("2D canvas context unavailable");
  return ctx;
}

function resize(canvas: HTMLCanvasElement, width: number, height: number) {
  if (canvas.width !== width) canvas.width = width;
  if (canvas.height !== height) canvas.height = height;
}

/**
 * A soft blur that works everywhere: halve the frame repeatedly (each step
 * is a cheap bilinear average) and stretch the tiny result back up. Unlike
 * `ctx.filter = "blur()"` this needs no Safari support and stays cheap at
 * 720p, because the expensive part runs on a frame a fraction of the width.
 */
export class Blur {
  #steps: HTMLCanvasElement[] = [];

  /**
   * `divisor` sets the strength: the frame is reduced to about 1/divisor of
   * its width. Scaling back up one doubling at a time keeps the result
   * smooth instead of blocky.
   */
  draw(
    source: CanvasImageSource,
    target: Canvas2D,
    width: number,
    height: number,
    divisor = 32,
  ) {
    let current: CanvasImageSource = source;
    let w = width;
    let h = height;
    let index = 0;
    while (w > width / divisor && w > 8 && h > 4) {
      w = Math.max(1, Math.round(w / 2));
      h = Math.max(1, Math.round(h / 2));
      const step = (this.#steps[index] ??= makeCanvas());
      resize(step, w, h);
      current = drawInto(step, current);
      index++;
    }
    for (let i = index - 2; i >= 0; i--)
      current = drawInto(this.#steps[i], current);
    target.save();
    target.globalCompositeOperation = "copy";
    target.imageSmoothingEnabled = true;
    target.imageSmoothingQuality = "high";
    target.drawImage(current, 0, 0, width, height);
    target.restore();
  }
}

function drawInto(
  step: HTMLCanvasElement,
  source: CanvasImageSource,
): HTMLCanvasElement {
  const ctx = context(step);
  ctx.globalCompositeOperation = "copy";
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(source, 0, 0, step.width, step.height);
  return step;
}

/** Draw `image` to fill `width`x`height`, cropping like `object-fit: cover`. */
export function drawCover(
  ctx: Canvas2D,
  image: CanvasImageSource,
  imageWidth: number,
  imageHeight: number,
  width: number,
  height: number,
) {
  const scale = Math.max(width / imageWidth, height / imageHeight);
  const drawWidth = imageWidth * scale;
  const drawHeight = imageHeight * scale;
  ctx.drawImage(
    image,
    (width - drawWidth) / 2,
    (height - drawHeight) / 2,
    drawWidth,
    drawHeight,
  );
}

export function paintPreset(
  ctx: Canvas2D,
  id: BackgroundPresetId,
  width: number,
  height: number,
) {
  const [a, b, c] = PRESET_STOPS[id];
  const gradient = ctx.createLinearGradient(0, 0, width * 0.35, height);
  gradient.addColorStop(0, a);
  gradient.addColorStop(0.55, b);
  gradient.addColorStop(1, c);
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, width, height);
}

/**
 * Turns a person-probability mask plus the raw frame (already drawn on the
 * middleware canvas by RealtimeKit) into the processed frame, in place.
 */
export class Compositor {
  #foreground = makeCanvas();
  #background = makeCanvas();
  #backgroundKey = "";
  #blur = new Blur();

  /** Replace the whole frame with a blur: the fail-closed fallback. */
  blurAll(canvas: HTMLCanvasElement, ctx: Canvas2D) {
    this.#blur.draw(canvas, ctx, canvas.width, canvas.height, 64);
  }

  composite(
    canvas: HTMLCanvasElement,
    ctx: Canvas2D,
    mask: CanvasImageSource,
    effect: ActiveEffect,
  ) {
    const { width, height } = canvas;
    // 1. Person cut-out: the mask's alpha (scaled up smoothly, which softens
    //    the edge) keeps only the frame pixels inside the person.
    resize(this.#foreground, width, height);
    const fg = context(this.#foreground);
    fg.save();
    fg.globalCompositeOperation = "copy";
    fg.imageSmoothingEnabled = true;
    fg.imageSmoothingQuality = "high";
    fg.drawImage(mask, 0, 0, width, height);
    fg.globalCompositeOperation = "source-in";
    fg.drawImage(canvas, 0, 0, width, height);
    fg.restore();

    // 2. Background, replacing the raw frame on the published canvas.
    if (effect.kind === "blur") {
      this.#blur.draw(canvas, ctx, width, height);
    } else {
      ctx.save();
      ctx.globalCompositeOperation = "copy";
      ctx.drawImage(this.#cachedBackground(effect, width, height), 0, 0);
      ctx.restore();
    }

    // 3. Person on top.
    ctx.drawImage(this.#foreground, 0, 0);
  }

  #cachedBackground(
    effect: Exclude<ActiveEffect, { kind: "blur" }>,
    width: number,
    height: number,
  ): HTMLCanvasElement {
    // Presets are keyed by name and size; images also by identity, so a new
    // upload repaints even when the frame size is unchanged.
    const key =
      effect.kind === "preset"
        ? `preset:${effect.id}:${width}x${height}`
        : `image:${width}x${height}`;
    const image = effect.kind === "image" ? effect.image : null;
    if (key === this.#backgroundKey && image === this.#image)
      return this.#background;
    resize(this.#background, width, height);
    const bg = context(this.#background);
    if (effect.kind === "preset") paintPreset(bg, effect.id, width, height);
    else {
      bg.fillStyle = "#000";
      bg.fillRect(0, 0, width, height);
      drawCover(bg, effect.image, effect.width, effect.height, width, height);
    }
    this.#backgroundKey = key;
    this.#image = image;
    return this.#background;
  }

  #image: CanvasImageSource | null = null;
}

/**
 * Write a Float32 person-probability mask into the alpha channel of an
 * ImageData-sized RGBA buffer. Colour channels stay 0; only alpha is read.
 */
export function maskToAlpha(mask: Float32Array, rgba: Uint8ClampedArray) {
  const n = Math.min(mask.length, rgba.length >> 2);
  for (let i = 0; i < n; i++) rgba[i * 4 + 3] = mask[i] * 255;
}
