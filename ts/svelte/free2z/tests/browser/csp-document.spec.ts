import { expect, test } from "@playwright/test";

test("the document policy admits the theme and hydrates the sign-up form", async ({
  page,
}) => {
  test.setTimeout(90_000);
  const violations: string[] = [];
  // Some libraries catch a refused script operation without a console error.
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/csp-report") {
      violations.push("Browser sent a policy report");
    }
  });
  page.on("console", (message) => {
    if (/Content Security Policy/i.test(message.text()))
      violations.push(message.text());
  });
  await page.route("https://**/*", (route) => route.abort());
  await page.emulateMedia({ colorScheme: "light" });
  await page.addInitScript(() => {
    localStorage.setItem("global", JSON.stringify({ darkmode: true }));
    document.addEventListener("DOMContentLoaded", () => {
      document.documentElement.dataset.initialColor =
        document.documentElement.style.colorScheme;
    });
  });
  const response = await page.goto("/login?view=signup");
  const headers = response!.headers();
  expect(headers["cross-origin-opener-policy"]).toBe(
    "same-origin-allow-popups",
  );
  expect(headers["referrer-policy"]).toBe("strict-origin-when-cross-origin");
  const policy = headers["content-security-policy"];
  expect(policy).toContain("report-uri /csp-report");
  const scripts = policy.match(/(?:^|;\s*)script-src ([^;]+)/)?.[1] ?? "";
  expect(scripts).not.toContain("'unsafe-inline'");
  expect(scripts).not.toContain("'unsafe-eval'");
  const nonce = scripts.match(/'nonce-([^']+)'/)?.[1];
  expect(nonce).toBeTruthy();
  const documentNonces = await page
    .locator("script[nonce]")
    .evaluateAll((nodes) =>
      nodes.map((node) => (node as HTMLScriptElement).nonce),
    );
  expect(documentNonces.length).toBeGreaterThanOrEqual(3);
  expect(new Set(documentNonces)).toEqual(new Set([nonce]));
  await expect(page.locator("html")).toHaveAttribute(
    "data-initial-color",
    "dark",
  );
  await expect(
    page.getByRole("dialog").locator("#signup-username"),
  ).toBeEditable();
  await expect(page.locator("html")).toHaveClass(/\bdark\b/);
  const second = await page.request.get("/login?view=signup");
  const nextNonce = second
    .headers()
    ["content-security-policy"].match(/'nonce-([^']+)'/)?.[1];
  expect(nextNonce).toBeTruthy();
  expect(nextNonce).not.toEqual(nonce);
  expect(violations).toEqual([]);
});

test("password reset documents keep referrers and browser caching off", async ({
  request,
}) => {
  for (const path of ["/reset-password", "/reset-password/"]) {
    const response = await request.get(path);
    expect(response.headers()["referrer-policy"]).toBe("no-referrer");
    expect(response.headers()["cache-control"]).toContain("no-store");
  }
});

test("the private room page sends only the site's origin as referrer", async ({
  request,
}) => {
  const room = await request.get(
    "/alice/private/0f8fad5b-d9cb-469f-a165-70867728950e",
  );
  expect(room.headers()["content-type"]).toContain("text/html");
  expect(room.headers()["referrer-policy"]).toBe("strict-origin");
  const ordinary = await request.get("/login");
  expect(ordinary.headers()["referrer-policy"]).toBe(
    "strict-origin-when-cross-origin",
  );
});

test("only the popup callback preserves the returning window relationship", async ({
  request,
}) => {
  const callback = await request.get("/oauth/reauth-callback");
  const headers = callback.headers();
  expect(headers["cross-origin-opener-policy"]).toBe("unsafe-none");
  expect(headers["cache-control"]).toContain("no-store");
  expect(headers["referrer-policy"]).toBe("no-referrer");
  expect(headers["content-security-policy"]).toContain("'nonce-");
  const login = await request.get("/login");
  expect(login.headers()["cross-origin-opener-policy"]).toBe(
    "same-origin-allow-popups",
  );
});

test("the report sink accepts a report and refuses a large body", async ({
  request,
}) => {
  const accepted = await request.post("/csp-report", {
    headers: { "content-type": "application/csp-report" },
    data: JSON.stringify({
      "csp-report": {
        "document-uri": "https://free2z.cash/",
        "blocked-uri": "inline",
        "effective-directive": "script-src-elem",
      },
    }),
  });
  expect(accepted.status()).toBe(204);

  // The other two wire formats a browser may pick. These are here for the
  // CSRF interaction rather than the parsing: SvelteKit 403s a cross-origin
  // POST carrying a FORM content type before this handler ever runs, so which
  // content types reach the code is a property worth pinning.
  for (const contentType of ["application/reports+json", "application/json"]) {
    const response = await request.post("/csp-report", {
      headers: { "content-type": contentType },
      data: JSON.stringify([
        {
          type: "csp-violation",
          body: { blockedURL: "inline", effectiveDirective: "script-src-elem" },
        },
      ]),
    });
    expect(response.status(), contentType).toBe(204);
  }

  // Malformed input must not become a 500: a 500 is a log line whose rate an
  // unauthenticated caller controls.
  const garbage = await request.post("/csp-report", {
    headers: { "content-type": "application/csp-report" },
    data: "not json at all",
  });
  expect(garbage.status()).toBe(204);

  // The application-level cap. nginx enforces its own 16k bound in front of
  // this in production, but nothing guarantees a request reached the pod
  // through that nginx.
  const oversized = await request.post("/csp-report", {
    headers: { "content-type": "application/csp-report" },
    data: "a".repeat(9000),
  });
  expect(oversized.status()).toBe(413);

  // Not a page: a scanner should get 405, not an HTML document.
  const wrongMethod = await request.get("/csp-report");
  expect(wrongMethod.status()).toBe(405);
});
