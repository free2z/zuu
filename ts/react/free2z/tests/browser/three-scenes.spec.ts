import { expect, test, type Locator, type Page } from "@playwright/test";

// Headless Linux has no hardware GPU. Opt in to Chromium's documented WebGL
// software renderer for these local fixture pages, without changing other tests.
// https://chromium.googlesource.com/chromium/src/+/main/docs/gpu/swiftshader.md
test.use({
  screenshot: "only-on-failure",
  trace: "retain-on-failure",
  launchOptions: {
    ...(process.env.PLAYWRIGHT_EXECUTABLE_PATH
      ? { executablePath: process.env.PLAYWRIGHT_EXECUTABLE_PATH }
      : {}),
    args: [
      "--use-gl=angle",
      "--use-angle=swiftshader-webgl",
      "--enable-unsafe-swiftshader",
    ],
  },
});

async function capture(page: Page, canvas: Locator) {
  const png = await canvas.screenshot();
  const pixels = await page.evaluate(async (data) => {
    const image = new Image();
    image.src = `data:image/png;base64,${data}`;
    await image.decode();
    const sample = document.createElement("canvas");
    sample.width = sample.height = 64;
    const context = sample.getContext("2d")!;
    context.drawImage(image, 0, 0, 64, 64);
    return Array.from(context.getImageData(0, 0, 64, 64).data);
  }, png.toString("base64"));
  const colors = new Set<number>();
  let lit = 0;
  for (let i = 0; i < pixels.length; i += 4) {
    if (Math.max(pixels[i], pixels[i + 1], pixels[i + 2]) > 20) lit++;
    colors.add(
      (pixels[i] >> 4) * 256 + (pixels[i + 1] >> 4) * 16 + (pixels[i + 2] >> 4)
    );
  }
  return { png, pixels, colors: colors.size, lit: lit / (64 * 64) };
}

function changed(left: number[], right: number[]) {
  let count = 0;
  for (let i = 0; i < left.length; i += 4) {
    if (
      Math.abs(left[i] - right[i]) +
        Math.abs(left[i + 1] - right[i + 1]) +
        Math.abs(left[i + 2] - right[i + 2]) >
      45
    )
      count++;
  }
  return count / (64 * 64);
}

function matrixDifference(left: number[], right: number[]) {
  return Math.max(
    ...left.map((value, index) => Math.abs(value - right[index]))
  );
}

async function observeErrors(page: Page) {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (
      /WebGL.*(error|failed)|Error creating WebGL context|shader.*error/i.test(
        message.text()
      )
    )
      errors.push(message.text());
  });
  await page.route("**/api/**", (route) =>
    route.fulfill({
      status:
        new URL(route.request().url()).pathname === "/api/auth/user/"
          ? 401
          : 404,
      contentType: "application/json",
      body: "{}",
    })
  );
  return errors;
}

async function navigateWithinApp(page: Page, path: string) {
  await page.evaluate((pathname) => {
    history.pushState({}, "", pathname);
    dispatchEvent(new PopStateEvent("popstate"));
  }, path);
}

type PlaneProbe = {
  matrix: number[] | null;
  frames: number;
  blockPointer: boolean;
};
type AudioProbe = { maximum: number; setAmplitude: (value: number) => void };

declare global {
  interface Window {
    threePlaneProbe: PlaneProbe;
    threeAudioProbe: AudioProbe;
  }
}

async function observePlaneCamera(page: Page) {
  await page.addInitScript(() => {
    const probe: PlaneProbe = { matrix: null, frames: 0, blockPointer: false };
    Object.assign(window, { threePlaneProbe: probe });
    for (const type of ["pointerdown", "pointermove", "pointerup"]) {
      document.addEventListener(
        type,
        (event) => {
          if (probe.blockPointer) event.stopImmediatePropagation();
        },
        true
      );
    }
    // Global404's static PlaneGeometry is the only indexed six-vertex draw.
    // Its model-view matrix changes with the camera, unlike the falling bodies.
    // Observe standard WebGL calls; do not access Three/Fiber private state.
    const programs = new WeakMap<WebGLUniformLocation, WebGLProgram>();
    const matrices = new WeakMap<WebGLProgram, number[]>();
    for (const prototype of [
      WebGLRenderingContext.prototype,
      WebGL2RenderingContext.prototype,
    ]) {
      const getLocation = prototype.getUniformLocation;
      prototype.getUniformLocation = function (program, name) {
        const location = getLocation.call(this, program, name);
        if (location && name === "modelViewMatrix")
          programs.set(location, program);
        return location;
      };
      const setMatrix = prototype.uniformMatrix4fv;
      prototype.uniformMatrix4fv = function (
        location: WebGLUniformLocation | null,
        transpose: boolean,
        data: Float32List
      ) {
        const program = location && programs.get(location);
        if (program) {
          const offset = arguments[3] ?? 0;
          matrices.set(program, Array.from(data).slice(offset, offset + 16));
        }
        return Reflect.apply(setMatrix, this, arguments);
      };
      const draw = prototype.drawElements;
      prototype.drawElements = function (mode, count, type, offset) {
        if (mode === this.TRIANGLES && count === 6) {
          const matrix = matrices.get(this.getParameter(this.CURRENT_PROGRAM));
          if (matrix) {
            probe.matrix = [...matrix];
            probe.frames++;
          }
        }
        return draw.call(this, mode, count, type, offset);
      };
    }
  });
}

async function silence(page: Page, canvas: Locator) {
  await page.evaluate(() => window.threeAudioProbe.setAmplitude(0));
  await expect
    .poll(() => page.evaluate(() => window.threeAudioProbe.maximum))
    .toBe(0);
  let frame = await capture(page, canvas);
  await expect
    .poll(async () => {
      frame = await capture(page, canvas);
      return frame.lit;
    })
    .toBeLessThan(0.001);
  return frame;
}

async function exerciseAnalyser(page: Page, canvas: Locator) {
  const silent = await silence(page, canvas);
  await page.evaluate(() => window.threeAudioProbe.setAmplitude(0.8));
  await expect
    .poll(() => page.evaluate(() => window.threeAudioProbe.maximum))
    .toBeGreaterThan(10);
  let audible = silent;
  await expect
    .poll(async () => {
      audible = await capture(page, canvas);
      return changed(silent.pixels, audible.pixels);
    })
    .toBeGreaterThan(0.005);
  expect(audible.colors).toBeGreaterThan(4);
  expect(audible.lit).toBeGreaterThan(0.005);
  const signalMaximum = await page.evaluate(
    () => window.threeAudioProbe.maximum
  );
  const silentAgain = await silence(page, canvas);
  expect(changed(silent.pixels, silentAgain.pixels)).toBeLessThan(0.005);
  return { silent, audible, silentAgain, signalMaximum };
}

test("Three renders the animated 404 scene and responds to orbit input on a phone", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const errors = await observeErrors(page);
  await observePlaneCamera(page);
  const font = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/Roboto_Regular.json"
  );
  await page.goto("/three-render-check/not-a-page/missing");
  expect((await font).ok()).toBe(true);
  const canvas = page.locator("canvas");
  await expect(canvas).toBeVisible();
  let first = await capture(page, canvas);
  await expect
    .poll(async () => {
      first = await capture(page, canvas);
      return first.colors;
    })
    .toBeGreaterThan(12);
  expect(first.lit).toBeGreaterThan(0.02);
  const box = await canvas.boundingBox();
  expect(box!.width).toBeGreaterThan(300);
  expect(box!.height).toBeGreaterThan(600);
  let animated = first;
  await expect
    .poll(async () => {
      animated = await capture(page, canvas);
      return changed(first.pixels, animated.pixels);
    })
    .toBeGreaterThan(0.005);
  const drag = async () => {
    await page.mouse.move(
      box!.x + box!.width * 0.5,
      box!.y + box!.height * 0.5
    );
    await page.mouse.down();
    await page.mouse.move(
      box!.x + box!.width * 0.8,
      box!.y + box!.height * 0.65,
      { steps: 8 }
    );
    await page.mouse.up();
  };
  await expect
    .poll(() => page.evaluate(() => window.threePlaneProbe.matrix?.length))
    .toBe(16);
  const beforeDrag = await page.evaluate(() => {
    const probe = window.threePlaneProbe;
    probe.blockPointer = true;
    return { matrix: probe.matrix, frames: probe.frames };
  });
  // Negative control: animation continues, but undelivered pointer input cannot
  // move the static plane relative to the camera.
  await drag();
  await expect
    .poll(() => page.evaluate(() => window.threePlaneProbe.frames))
    .toBeGreaterThan(beforeDrag.frames + 1);
  const blockedDelta = matrixDifference(
    (await page.evaluate(() => window.threePlaneProbe.matrix))!,
    beforeDrag.matrix!
  );
  expect(blockedDelta).toBeLessThan(0.00001);
  await page.evaluate(() => {
    window.threePlaneProbe.blockPointer = false;
  });
  await drag();
  let cameraDelta = 0;
  await expect
    .poll(async () => {
      const matrix = await page.evaluate(() => window.threePlaneProbe.matrix!);
      cameraDelta = matrixDifference(matrix, beforeDrag.matrix!);
      return cameraDelta;
    })
    .toBeGreaterThan(0.01);
  let orbited = animated;
  await expect
    .poll(async () => {
      orbited = await capture(page, canvas);
      return changed(animated.pixels, orbited.pixels);
    })
    .toBeGreaterThan(0.02);
  await info.attach("404-before", {
    body: first.png,
    contentType: "image/png",
  });
  await info.attach("404-animated", {
    body: animated.png,
    contentType: "image/png",
  });
  await info.attach("404-orbited", {
    body: orbited.png,
    contentType: "image/png",
  });
  console.log("Three 404 render", {
    colors: first.colors,
    lit: first.lit,
    animation: changed(first.pixels, animated.pixels),
    orbit: changed(animated.pixels, orbited.pixels),
    blockedDelta,
    cameraDelta,
  });
  expect(errors).toEqual([]);
});

test("Three microphone visualization responds to real analyser input and remounts", async ({
  page,
}, info) => {
  const errors = await observeErrors(page);
  await page.addInitScript(() => {
    let gain: GainNode | undefined;
    const probe: AudioProbe = {
      maximum: -1,
      setAmplitude: (value) => {
        gain!.gain.value = value;
      },
    };
    Object.assign(window, { threeAudioProbe: probe });
    const read = AnalyserNode.prototype.getByteFrequencyData;
    AnalyserNode.prototype.getByteFrequencyData = function (data) {
      read.call(this, data);
      probe.maximum = data.reduce(
        (maximum, value) => Math.max(maximum, value),
        0
      );
    };
    // Supply media and observe the native analyser. The production AudioContext,
    // analyser processing, meshes, materials and renderer execute unchanged.
    Object.defineProperty(navigator.mediaDevices, "getUserMedia", {
      value: async () => {
        probe.maximum = -1;
        const context = new AudioContext();
        const oscillator = context.createOscillator();
        gain = context.createGain();
        gain.gain.value = 0;
        oscillator.frequency.value = 440;
        oscillator.type = "square";
        const output = context.createMediaStreamDestination();
        oscillator.connect(gain).connect(output);
        oscillator.start();
        await context.resume();
        return output.stream;
      },
    });
  });
  await page.goto("/micvizz");
  const start = page
    .locator("button")
    .filter({ has: page.locator('[data-testid="MicIcon"]') });
  await start.click();
  const canvas = page.locator("canvas");
  await expect(canvas).toBeVisible();
  const { silent, audible, silentAgain, signalMaximum } =
    await exerciseAnalyser(page, canvas);
  await canvas.click();
  await expect
    .poll(() =>
      page.evaluate(() =>
        Boolean(
          document.fullscreenElement?.querySelector("canvas") ||
            document.fullscreenElement?.tagName === "CANVAS"
        )
      )
    )
    .toBe(true);
  await page.evaluate(() => document.exitFullscreen());
  await info.attach("audio-silent", {
    body: silent.png,
    contentType: "image/png",
  });
  await info.attach("audio-signal", {
    body: audible.png,
    contentType: "image/png",
  });
  await info.attach("audio-returned-to-silence", {
    body: silentAgain.png,
    contentType: "image/png",
  });
  await navigateWithinApp(page, "/three-render-check/not-a-page/missing");
  await expect(start).toHaveCount(0);
  await expect(canvas).toBeVisible();
  await navigateWithinApp(page, "/micvizz");
  await expect(canvas).toHaveCount(0);
  await expect(start).toBeEnabled();
  await start.click();
  await expect(canvas).toBeVisible();
  const remount = await exerciseAnalyser(page, canvas);
  await info.attach("audio-remounted", {
    body: remount.audible.png,
    contentType: "image/png",
  });
  console.log("Three analyser render", {
    colors: audible.colors,
    lit: audible.lit,
    amplitudeChange: changed(silent.pixels, audible.pixels),
    remountedLit: remount.audible.lit,
    signalMaximum,
    remountedSignalMaximum: remount.signalMaximum,
  });
  expect(errors).toEqual([]);
});
