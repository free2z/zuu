/**
 * Playwright passes the loader URL into a serialized page callback. Import
 * the fixture as a module so a real document can keep its script policy.
 *
 *     await page.evaluate(async (url) => {
 *       const { privacyStore } = (await import(url)).source;
 *       privacyStore.trustDomain("video.example");
 *     }, PRIVACY_STORE_LOADER);
 *
 * App modules using $app/environment need Vite's global defines. A reload
 * can land between page.goto() and page.evaluate(). Wait in the document
 * doing the import. If the client never starts, let the import report the
 * missing global at a bounded deadline.
 */
export const DEV_DEFINES_TIMEOUT_MS = 10_000;

export async function waitForDevDefines(
  timeoutMs = DEV_DEFINES_TIMEOUT_MS,
  now = Date.now,
  pause = (ms: number) =>
    new Promise<void>((resolve) => setTimeout(resolve, ms)),
) {
  const deadline = now() + timeoutMs;
  while (
    Reflect.get(globalThis, "__SVELTEKIT_APP_VERSION__") === undefined &&
    now() < deadline
  ) {
    await pause(10);
  }
}

export function devSourceModuleLoader(specifier: string): string {
  return `/tests/browser/dev-source-loader.mjs?specifier=${encodeURIComponent(specifier)}`;
}

export const PRIVACY_STORE_LOADER = devSourceModuleLoader(
  "/src/lib/stores/privacy.ts",
);

export const AUTH_STORE_LOADER = devSourceModuleLoader(
  "/src/lib/stores/auth.ts",
);

export const EVENT_NOTIFICATIONS_LOADER = devSourceModuleLoader(
  "/src/lib/stores/eventNotifications.ts",
);

export const SONNER_LOADER = devSourceModuleLoader(
  "/src/lib/components/ui/sonner/index.ts",
);
