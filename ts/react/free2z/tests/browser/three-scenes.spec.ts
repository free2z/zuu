import { expect, test, type Locator, type Page } from "@playwright/test";

// Headless Linux has no hardware GPU. Opt in to Chromium's documented WebGL
// software renderer for these local fixture pages, without changing other tests.
// https://chromium.googlesource.com/chromium/src/+/main/docs/gpu/swiftshader.md
test.use({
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

test("Three renders the animated 404 scene and responds to orbit input on a phone", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const errors = await observeErrors(page);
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
  await page.mouse.move(box!.x + box!.width * 0.5, box!.y + box!.height * 0.5);
  await page.mouse.down();
  await page.mouse.move(
    box!.x + box!.width * 0.8,
    box!.y + box!.height * 0.65,
    { steps: 8 }
  );
  await page.mouse.up();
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
  });
  expect(errors).toEqual([]);
});

test("Three microphone visualization responds to real analyser input and remounts", async ({
  page,
}, info) => {
  const errors = await observeErrors(page);
  await page.addInitScript(() => {
    let gain: GainNode | undefined;
    // The fixture supplies media, while the production AudioContext, analyser,
    // meshes, materials and renderer execute without replacements.
    Object.defineProperty(navigator.mediaDevices, "getUserMedia", {
      value: async () => {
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
    Object.assign(window, {
      setThreeTestAmplitude: (value: number) => {
        gain!.gain.value = value;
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
  const silent = await capture(page, canvas);
  await page.evaluate(() =>
    (
      window as unknown as { setThreeTestAmplitude: (value: number) => void }
    ).setThreeTestAmplitude(0.8)
  );
  let audible = silent;
  await expect
    .poll(async () => {
      audible = await capture(page, canvas);
      return changed(silent.pixels, audible.pixels);
    })
    .toBeGreaterThan(0.005);
  expect(audible.colors).toBeGreaterThan(4);
  expect(audible.lit).toBeGreaterThan(0.005);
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
  await navigateWithinApp(page, "/three-render-check/not-a-page/missing");
  await expect(start).toHaveCount(0);
  await expect(canvas).toBeVisible();
  await navigateWithinApp(page, "/micvizz");
  await expect(canvas).toHaveCount(0);
  await expect(start).toBeEnabled();
  await start.click();
  await expect(canvas).toBeVisible();
  await page.evaluate(() =>
    (
      window as unknown as { setThreeTestAmplitude: (value: number) => void }
    ).setThreeTestAmplitude(0.8)
  );
  let remounted = silent;
  await expect
    .poll(async () => {
      remounted = await capture(page, canvas);
      return remounted.lit;
    })
    .toBeGreaterThan(0.005);
  await info.attach("audio-remounted", {
    body: remounted.png,
    contentType: "image/png",
  });
  console.log("Three analyser render", {
    colors: audible.colors,
    lit: audible.lit,
    amplitudeChange: changed(silent.pixels, audible.pixels),
    remountedLit: remounted.lit,
  });
  expect(errors).toEqual([]);
});
