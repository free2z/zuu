import { expect, test, type Page } from "@playwright/test";

import { EMBED_FRAME_ORIGINS } from "../../src/lib/csp-policy.js";
import { enforceDeployedPolicy } from "./document-policy";
import { browserMockApiOrigin } from "./ports";
import {
  installSettingsAccountFixture,
  openHydratedSettings,
} from "./settings-account-fixture";

// The pages people use most, under the policies a deployment enforces. A page
// passes when it works and the browser refused nothing on it.

// A cold development server compiles each page's modules on its first visit.
test.describe.configure({ timeout: 120_000 });
test.use({
  viewport: { width: 1280, height: 900 },
  permissions: ["camera", "microphone"],
  launchOptions: {
    args: [
      "--use-fake-ui-for-media-stream",
      "--use-fake-device-for-media-stream",
    ],
  },
});

const OWNER = "fixtureowner";
const PHOTO = "/brand/apple-touch-icon.png";
const AUTHOR = {
  id: 1274,
  username: "caption-owner",
  full_name: "Author",
  avatar_image: { url: PHOTO, thumbnail: PHOTO },
};

let refused: string[];

test.beforeEach(async ({ page }) => {
  // No test contacts a provider. A request the policy allows ends here; one it
  // refuses never leaves the page and is recorded instead.
  await page.route(
    (url) => url.protocol === "https:",
    (route) => route.abort(),
  );
  refused = await enforceDeployedPolicy(page);
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

async function expectNothingRefused(page: Page) {
  // A refusal arrives as an event after the request it stops.
  await page.waitForTimeout(500);
  expect(refused).toEqual([]);
}

async function signIn(page: Page, session = "billing-fixture-session") {
  await page
    .context()
    .addCookies([
      { name: "sessionid", value: session, domain: "127.0.0.1", path: "/" },
    ]);
}

async function publishArticle(content: string) {
  const response = await fetch(`${browserMockApiOrigin()}/__caption-fixture`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      id: 1274,
      free2zaddr: "media-fixture",
      vanity: "media-fixture",
      title: "Policy fixture",
      description: "",
      content,
      creator: AUTHOR,
      tags: [],
      category: "TECHNOLOGY",
      is_published: true,
      variant_is_published: true,
      is_subscriber_only: false,
      source_language: "en",
      requested_language: "en",
      actual_language: "en",
      available_languages: ["en"],
      updated_at: "2026-10-01T00:00:00Z",
      featured_image: { url: PHOTO, thumbnail: PHOTO, title: "Cover" },
      comments: [],
      total: "0",
      f2z_score: "0",
      get_url: "/caption-owner/media-fixture",
    }),
  });
  expect(response.ok).toBe(true);
}

test("the policies refuse what neither lists, and the page reports it", async ({
  page,
}) => {
  await page.goto("/login");
  await page.evaluate(() => {
    const frame = document.createElement("iframe");
    frame.src = "https://player.example/video";
    const image = document.createElement("div");
    image.innerHTML = '<img src="/missing.png" onerror="window.ran = true">';
    document.body.append(frame, image);
    void fetch("https://api.example/data").catch(() => {});
  });
  await expect
    .poll(() => refused.map((entry) => entry.split(" ")[0]).sort())
    .toEqual(["connect-src", "frame-src", "script-src-attr"]);
});

test("home, search and a missing page", async ({ page }) => {
  for (const path of ["/", "/search", "/no-such-user-1/no-such-page"]) {
    await page.goto(path);
    await expect(page.getByRole("contentinfo")).toBeVisible();
    await page.waitForLoadState("load");
  }
  await expectNothingRefused(page);
});

test("sign-in, sign-up and password reset", async ({ page }) => {
  await page.goto("/login?view=signup");
  await expect(
    page.getByRole("dialog").locator("#signup-username"),
  ).toBeEditable();
  await page.goto("/reset-password#token=fixture-token");
  await expect(page.locator("input[type=password]").first()).toBeEditable();
  await expectNothingRefused(page);
});

test("an article with images, math, a diagram, code and media", async ({
  page,
}) => {
  await publishArticle(
    [
      `![A photo](${PHOTO})`,
      "![Gone](/uploadz/public/media-owner/gone.png)",
      "$$x^2 + y^2$$",
      "```mermaid\ngraph TD; A-->B;\n```",
      "```js\nconst a = 1;\n```",
      "::embed[/uploadz/public/media-owner/clip.mp4]",
      "::embed[/uploadz/public/media-owner/clip.mp3]",
      "::qrcode[https://free2z.cash]",
    ].join("\n\n"),
  );
  const response = await page.goto("/caption-owner/media-fixture");
  const markup = await response!.text();
  expect(markup).toMatch(/<img\b[^>]*apple-touch-icon/);
  expect(markup).not.toMatch(/<[^>]*\son(?:load|error)=/);
  await expect(page.locator(".katex").first()).toBeVisible();
  await expect(page.locator(".markdown-content svg").first()).toBeVisible();
  await expect(page.getByAltText("A photo")).toBeVisible();
  await expect(page.locator(".markdown-content video")).toHaveCount(1);
  await expectNothingRefused(page);
});

test("an article plays every listed embed", async ({ page }) => {
  await publishArticle(
    [
      "https://www.youtube.com/watch?v=q2fIWB8o-bs",
      "https://vimeo.com/76979871",
      "https://soundcloud.com/artist/track",
      "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC",
      "https://x.com/tweetfixture/status/1234567890123456789",
    ]
      .map((url) => `::embed[${url}]`)
      .join("\n\n"),
  );
  const loaded: string[] = [];
  await page.route(
    (url) => (EMBED_FRAME_ORIGINS as string[]).includes(url.origin),
    (route) => {
      loaded.push(new URL(route.request().url()).origin);
      return route.fulfill({ contentType: "text/html", body: "<p>player</p>" });
    },
  );
  await page.goto("/caption-owner/media-fixture");
  const allow = page.getByRole("button", { name: "Always allow this site" });
  await expect(allow.first()).toBeVisible();
  for (let left = await allow.count(); left > 0; left -= 1) {
    await allow.first().scrollIntoViewIfNeeded();
    await allow.first().click();
    await expect(allow).toHaveCount(left - 1);
  }
  await expect
    .poll(() => [...new Set(loaded)].sort())
    .toEqual([
      "https://open.spotify.com",
      "https://platform.twitter.com",
      "https://player.vimeo.com",
      "https://w.soundcloud.com",
      "https://www.youtube.com",
    ]);
  await expectNothingRefused(page);
});

test("an Iframely frame moves on to every listed player and to no other", async ({
  page,
}) => {
  await publishArticle("::embed[https://kick.com/channel]");
  await page.route("https://cdn.iframe.ly/api/iframely*", (route) =>
    route.fulfill({
      headers: { "access-control-allow-origin": "*" },
      json: {
        html: '<div style="position:relative;padding-bottom:56.25%"><iframe src="https://iframely.net/api/iframe?url=x" allowfullscreen></iframe></div>',
      },
    }),
  );
  await page.route(
    (url) =>
      (EMBED_FRAME_ORIGINS as string[]).includes(url.origin) &&
      !url.pathname.startsWith("/api/iframely"),
    (route) => {
      const { origin } = new URL(route.request().url());
      return route.fulfill({
        contentType: "text/html",
        body: `<p>${origin}</p>`,
      });
    },
  );
  await page.goto("/caption-owner/media-fixture");
  await page.getByRole("button", { name: "Load once" }).click();
  const frame = page.locator(".iframely-embed-target iframe");
  await expect(frame.contentFrame().getByText("iframely.net")).toBeVisible();
  const move = async (url: string) => {
    const handle = await frame.elementHandle();
    const content = await handle!.contentFrame();
    await content!.evaluate((next) => {
      setTimeout(() => location.replace(next));
    }, url);
  };
  for (const origin of EMBED_FRAME_ORIGINS) {
    await move(`${origin}/player`);
    await expect(
      frame.contentFrame().getByText(origin, { exact: true }),
    ).toBeVisible();
  }
  await expectNothingRefused(page);

  await move("https://player.example/video");
  await expect
    .poll(() => refused)
    .toEqual(["frame-src https://player.example"]);
});

test("the editor with its preview", async ({ page }) => {
  const article = {
    id: 1274,
    free2zaddr: "media-fixture",
    vanity: "media-fixture",
    title: "Policy fixture",
    description: "",
    content: "Words and $$x^2$$",
    creator: AUTHOR,
    tags: [],
    category: "TECHNOLOGY",
    is_published: false,
    variant_is_published: false,
    is_subscriber_only: false,
    source_language: "en",
    requested_language: "en",
    actual_language: "en",
    available_languages: ["en"],
    updated_at: "2026-10-01T00:00:00Z",
  };
  await page.route(
    (url) => url.pathname.startsWith("/api/"),
    (route) => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/auth/user/")
        return route.fulfill({ json: AUTHOR });
      if (pathname.endsWith("/variants/")) {
        return route.fulfill({
          json: [{ language: "en", origin: "source", is_published: false }],
        });
      }
      if (pathname.startsWith("/api/zpage/media-fixture/")) {
        return route.fulfill({ json: article, headers: { ETag: '"v1"' } });
      }
      if (pathname === "/api/uploads/limits/") {
        return route.fulfill({ json: { max_bytes: 5_000_000, tiers: [] } });
      }
      return route.fulfill({ json: { results: [], count: 0, next: null } });
    },
  );
  await page.goto("/edit?id=media-fixture");
  const body = page.locator("textarea.writing-area-textarea");
  await expect(body).toHaveValue(article.content, { timeout: 60_000 });
  await body.fill("More words");
  await expectNothingRefused(page);
});

test("security settings", async ({ page }) => {
  await signIn(page);
  const recoveryReads = await installSettingsAccountFixture(page);
  await openHydratedSettings(
    page,
    `/${OWNER}/dashboard/settings`,
    recoveryReads,
    "Security",
  );
  await expectNothingRefused(page);
});

test("billing with the card tab", async ({ page }) => {
  await signIn(page);
  await page.goto(`/${OWNER}/dashboard/billing?tab=stripe`);
  await expect(page.locator("#quantity")).toBeVisible();
  await page.getByRole("tab", { name: "Zcash", exact: true }).click();
  await expectNothingRefused(page);
});

test("OAuth consent", async ({ page }) => {
  await page.route(
    (url) => url.pathname === "/api/oauth/authorize",
    (route) =>
      route.fulfill({
        json: {
          action: "consent",
          request_id: "signed-request-id",
          authorization_request: {},
          consent: {
            application: {
              client_id: "tutor-client",
              name: "Corpora Tutor",
              developer: "corpora",
              logo_url: "",
              privacy_url: "https://tutor.example.test/privacy",
              terms_url: "",
              first_party: false,
              child_directed: false,
              markup_bps: 0,
              markup_approval: "approved",
            },
            scopes: ["openid"],
            scope_descriptions: { openid: "Sign you in" },
            already_granted: [],
            cap_required: false,
            spend_cap: null,
            is_raise_step_up_required: false,
          },
        },
      }),
  );
  await page.goto(
    `/oauth/authorize?${new URLSearchParams({
      response_type: "code",
      client_id: "tutor-client",
      redirect_uri: "https://tutor.example.test/oauth/callback",
      scope: "openid",
      state: "s".repeat(32),
      code_challenge: "c".repeat(43),
      code_challenge_method: "S256",
      nonce: "n".repeat(16),
    })}`,
  );
  await expect(page.getByTestId("oauth-consent")).toBeVisible();
  await expectNothingRefused(page);
});

test("a livestream starts the meeting SDK", async ({ page }) => {
  // The room and the token are made up; the provider's requests end here.
  const part = (value: object) =>
    Buffer.from(JSON.stringify(value)).toString("base64url");
  const token = [
    part({ alg: "RS256", typ: "JWT" }),
    part({
      orgId: "00000000-0000-4000-8000-000000000001",
      meetingId: "00000000-0000-4000-8000-000000000002",
      participantId: "00000000-0000-4000-8000-000000000003",
      presetId: "00000000-0000-4000-8000-000000000004",
      exp: 4102444800,
    }),
    "c2lnbmF0dXJl",
  ].join(".");
  await page.route("**/api/dyte/livefixture/broadcast", (route) =>
    route.fulfill({ json: { auth_token: token } }),
  );
  const provider: string[] = [];
  page.on("request", (request) => {
    const { hostname } = new URL(request.url());
    if (hostname.endsWith("cloudflare.com")) provider.push(hostname);
  });
  await page.goto("/livefixture/broadcast");
  await expect
    .poll(() => provider.length, { timeout: 60_000 })
    .toBeGreaterThan(0);
  await expectNothingRefused(page);
});
