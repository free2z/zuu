import { expect, test, type Page } from "@playwright/test";
import { ignoredBrowserNoise } from "./browser-noise.mjs";

async function mountFixture(page: Page) {
  await page.goto("/");
  await page.evaluate(async () => {
    const target = document.createElement("div");
    document.body.append(target);
    // Vite serves these source modules to the browser; TypeScript cannot resolve absolute dev-server URLs.
    const runtimeUrl = "/tests/browser/svelte-runtime.ts";
    const fixtureUrl = "/tests/browser/video-effects-fixture.svelte";
    const [{ mount }, { default: Fixture }] = await Promise.all([
      import(runtimeUrl),
      import(fixtureUrl),
    ]);
    (window as any).__mountedEffects = mount(Fixture, { target });
  });
  await expect(page.getByTestId("effects-fixture-ready")).toHaveAttribute(
    "data-ready",
    "true",
  );
}

function collectErrors(page: Page) {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.stack ?? error.message));
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    const text = message.text();
    if (ignoredBrowserNoise("console", text)) return;
    errors.push(text);
  });
  return errors;
}

test("previews the outgoing track and applies opt-in effects, failing closed", async ({
  page,
}) => {
  await mountFixture(page);
  const errors = collectErrors(page);
  const supported = page.getByTestId("supported");

  await supported.getByTestId("video-effects-toggle").click();
  await expect(supported.getByTestId("video-effects-toggle")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  const panel = supported.getByTestId("video-effects-panel");
  await expect(panel).toBeVisible();

  // Camera off: an explanation instead of a black box, effects still off.
  await expect(panel.getByTestId("video-effects-camera-off")).toBeVisible();
  await expect(panel.getByRole("radio", { name: "No effect" })).toBeChecked();
  await expect(panel.getByRole("status")).toContainText("No background effect");

  // Camera on: the preview is bound to meeting.self.videoTrack, i.e. the
  // track RealtimeKit actually publishes.
  await page.evaluate(() => window.__effectsFixture.cameraOn());
  await expect(panel.getByTestId("video-effects-camera-off")).toHaveCount(0);
  const cameraTrackId = await page.evaluate(
    () => window.__effectsFixture.cameraTrackId,
  );
  await expect
    .poll(() => page.evaluate(() => window.__effectsFixture.previewTrackId()))
    .toBe(cameraTrackId);
  expect(await page.evaluate(() => window.__effectsFixture.calls)).toEqual([]);

  // Raw frame before any effect.
  const raw = await page.evaluate(() => window.__effectsFixture.runFrame());
  expect(raw).toEqual({
    person: [255, 0, 0],
    edge: [255, 0, 0],
    background: [0, 255, 0],
  });

  // Pick a replacement background: person kept, background replaced.
  await panel.getByRole("radio", { name: "Dusk" }).check();
  await expect(panel.getByRole("status")).toContainText(
    "Background effect is on",
  );
  const replaced = await page.evaluate(() =>
    window.__effectsFixture.runFrame(),
  );
  expect(replaced.person[0]).toBeGreaterThan(200);
  expect(replaced.person[1]).toBeLessThan(40);
  expect(replaced.background).not.toEqual([0, 255, 0]);
  expect(replaced.background[1]).toBeLessThan(200);

  // Blur reuses the same middleware rather than stacking a second one.
  await panel.getByRole("radio", { name: "Blur background" }).check();
  await expect(
    panel.getByRole("radio", { name: "Blur background" }),
  ).toBeChecked();
  expect(await page.evaluate(() => window.__effectsFixture.calls)).toEqual([
    "add",
  ]);

  // A processing failure never falls back to the raw background.
  await page.evaluate(() => window.__effectsFixture.breakSegmenter());
  const failed = await page.evaluate(() => window.__effectsFixture.runFrame());
  expect(failed).not.toEqual(raw);
  // The whole frame is blurred: background bleeds into the person's edge.
  expect(failed.edge[1]).toBeGreaterThan(0);
  await expect(panel.getByTestId("video-effects-error")).toContainText(
    "whole picture is blurred",
  );

  // "No effect" detaches the middleware and discards the broken segmenter.
  await panel.getByRole("radio", { name: "No effect" }).check();
  await expect(panel.getByRole("status")).toContainText("No background effect");
  await expect(panel.getByTestId("video-effects-error")).toHaveCount(0);
  expect(await page.evaluate(() => window.__effectsFixture.calls)).toEqual([
    "add",
    "remove",
    "segmenter:close",
  ]);
  expect(await page.evaluate(() => window.__effectsFixture.runFrame())).toEqual(
    raw,
  );

  // A rejected upload explains itself and changes nothing.
  await panel.getByTestId("video-effects-upload").setInputFiles({
    name: "notes.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("not an image"),
  });
  await expect(panel.getByRole("alert")).toContainText("could not be used");
  await expect(panel.getByRole("radio", { name: "No effect" })).toBeChecked();

  expect(errors).toEqual([]);
});

test("unsupported or low-power devices keep the preview and disable effects", async ({
  page,
}) => {
  await mountFixture(page);
  const unsupported = page.getByTestId("unsupported");
  await unsupported.getByTestId("video-effects-toggle").click();
  const panel = unsupported.getByTestId("video-effects-panel");
  await expect(panel.getByTestId("video-effects-unsupported")).toContainText(
    "not have enough processing power",
  );
  await expect(
    panel.getByRole("radio", { name: "Blur background" }),
  ).toBeDisabled();
  await expect(panel.getByTestId("video-effects-preview")).toBeAttached();
  expect(await page.evaluate(() => window.__effectsFixture.calls)).toEqual([]);
});

test("the real segmenter loads from same-origin assets and processes a frame", async ({
  page,
}) => {
  test.setTimeout(90_000);
  const offOrigin: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (
      ["http:", "https:"].includes(url.protocol) &&
      url.origin !== new URL(page.url() || request.url()).origin
    )
      offOrigin.push(request.url());
  });
  await mountFixture(page);
  offOrigin.length = 0;
  const result = await page.evaluate(() =>
    window.__effectsFixture.realSegmenterFrame(),
  );
  expect(result).toEqual({ failure: null });
  expect(offOrigin).toEqual([]);
});

declare global {
  interface Window {
    __effectsFixture: {
      calls: string[];
      cameraOn: () => void;
      previewTrackId: () => string | null;
      cameraTrackId: string;
      runFrame: () => Promise<{
        person: number[];
        edge: number[];
        background: number[];
      }>;
      breakSegmenter: () => void;
      realSegmenterFrame: () => Promise<{ failure: string | null }>;
    };
  }
}
