import { defineConfig } from "@playwright/test";

const artifact = process.env.FREE2Z_PW_ANDROID_ASSETS === "1";
const port = Number(process.env.FREE2Z_PW_PORT ?? 1435);

export default defineConfig({
  testDir: "./tests",
  testMatch: "**/*.pw.ts",
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  workers: 2,
  reporter: process.env.CI ? "github" : "list",
  timeout: 60_000,
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    browserName: "chromium",
    channel: process.env.CI ? "chrome" : undefined,
    colorScheme: "dark",
    locale: "en-US",
    timezoneId: "UTC",
    trace: "retain-on-failure",
  },
  webServer: {
    command: `npm run ${artifact ? "preview" : "dev"} -- --host 127.0.0.1 --port ${port}`,
    env: { ...process.env, VITE_MOCK: "1", VITE_LOCAL_DRAFT_EVALUATION: "1" },
    reuseExistingServer: false,
    stderr: "pipe",
    stdout: "pipe",
    timeout: 30_000,
    url: `http://127.0.0.1:${port}`,
  },
});
