import { expect, test } from "@playwright/test";
import {
  installSettingsAccountFixture,
  openHydratedSettings,
} from "./settings-account-fixture";

// Include cold dev-module hydration as well as the deliberate toast-lifetime wait.
test.setTimeout(60_000);

const USER = "fixtureowner";
const SETTINGS = `/${USER}/dashboard/settings`;
const CHALLENGE = {
  code: "insufficient_user_authentication",
  detail: "Sign in again before linking a sign-in method.",
  max_age: 300,
};

test("recovery email step-up requires re-entering the draft after sign-in", async ({
  page,
}) => {
  let recent = false;
  const writes: string[] = [];
  await page.context().addCookies([
    {
      name: "sessionid",
      value: "billing-fixture-session",
      domain: "127.0.0.1",
      path: "/",
    },
  ]);
  await page.route("**/api/emails/status", (route) =>
    route.fulfill({
      json: {
        email: null,
        confirmed: false,
        pending: false,
        is_public: false,
        get_notifications: false,
      },
    }),
  );
  await page.route("**/api/auth/login/", (route) => {
    recent = true;
    return route.fulfill({ json: { key: "session" } });
  });
  await page.route("**/api/auth/user/", (route) =>
    route.fulfill({
      json: {
        id: 8106,
        username: USER,
        full_name: "Fixture Owner",
      },
    }),
  );
  await page.route("**/api/emails/add", (route) => {
    writes.push(route.request().postDataJSON().email);
    return route.fulfill({
      status: recent ? 201 : 401,
      json: recent ? {} : CHALLENGE,
    });
  });
  await page.setViewportSize({ width: 1280, height: 900 });
  const recoveryReads = await installSettingsAccountFixture(page);
  await openHydratedSettings(page, SETTINGS, recoveryReads, "Account");
  const email = page.getByLabel("Email Address", { exact: true });
  await email.fill("pending@example.com");
  await page.getByRole("button", { name: "Update", exact: true }).click();
  const notice = page.getByTestId("email-reauthentication");
  await expect(notice).toContainText("Sign in again");
  await notice.getByRole("button", { name: "Sign in again" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Re-enter the address after signing in");
  await dialog.locator("#username").fill(USER);
  await dialog.locator("#password").fill("correct-password");
  await dialog.getByRole("button", { name: "Log in", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page).toHaveURL(SETTINGS);
  await expect(email).toHaveValue("");
  expect(writes).toEqual(["pending@example.com"]);
  await email.fill("pending@example.com");
  await page.getByRole("button", { name: "Update", exact: true }).click();
  await expect.poll(() => writes.length).toBe(2);
  await expect(
    page.getByText("Email update requested.", { exact: true }),
  ).toBeVisible();
  await expect(page.locator("[data-sonner-toast]")).toHaveCount(2);
  await page.waitForTimeout(4500);
  const acknowledgement = page
    .locator("[data-sonner-toast]")
    .filter({ hasText: "Email update requested." });
  await expect(acknowledgement).toBeVisible();
  await acknowledgement
    .getByRole("button", { name: "Close notification" })
    .click();
  await expect(acknowledgement).toHaveCount(0);
});

test("removing the recovery email asks for a fresh sign-in, then succeeds", async ({
  page,
}) => {
  let recent = false;
  let onFile: string | null = null;
  let attempts = 0;
  await page.context().addCookies([
    {
      name: "sessionid",
      value: "billing-fixture-session",
      domain: "127.0.0.1",
      path: "/",
    },
  ]);
  await page.route("**/api/auth/login/", (route) => {
    recent = true;
    return route.fulfill({ json: { key: "session" } });
  });
  await page.route("**/api/auth/user/", (route) =>
    route.fulfill({
      json: { id: 8106, username: USER, full_name: "Fixture Owner" },
    }),
  );
  await page.route("**/api/emails/delete", (route) => {
    attempts++;
    if (!recent) return route.fulfill({ status: 401, json: CHALLENGE });
    onFile = null;
    return route.fulfill({ status: 204 });
  });
  await page.route("**/api/emails/add", (route) => {
    onFile = route.request().postDataJSON().email;
    return route.fulfill({ status: 201, json: {} });
  });
  await page.setViewportSize({ width: 1280, height: 900 });
  const recoveryReads = await installSettingsAccountFixture(page);
  // Registered last, so it answers instead of the empty fixture.
  await page.route("**/api/emails/status", (route) =>
    route.fulfill({
      json: {
        email: onFile,
        confirmed: false,
        pending: onFile !== null,
        is_public: false,
        get_notifications: false,
      },
    }),
  );
  await openHydratedSettings(page, SETTINGS, recoveryReads, "Account");
  await page
    .getByLabel("Email Address", { exact: true })
    .fill("pending@example.com");
  await page.getByRole("button", { name: "Update", exact: true }).click();
  const cancel = page
    .getByRole("tabpanel", { name: "Account" })
    .getByRole("button", { name: "Cancel", exact: true });
  await cancel.click();
  const notice = page.getByTestId("email-reauthentication");
  await expect(notice).toContainText(
    "Sign in again to remove your recovery email.",
  );
  expect(attempts).toBe(1);
  await notice.getByRole("button", { name: "Sign in again" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("remove your recovery email");
  await dialog.locator("#username").fill(USER);
  await dialog.locator("#password").fill("correct-password");
  await dialog.getByRole("button", { name: "Log in", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await cancel.click();
  await expect.poll(() => attempts).toBe(2);
  await expect(cancel).toHaveCount(0);
  await expect(notice).toHaveCount(0);
  await expect(page).toHaveURL(SETTINGS);
});

test("turning MFA on asks for a fresh sign-in, and both ways say what was signed out", async ({
  page,
}) => {
  let recent = false;
  let enabled = false;
  const removals: unknown[] = [];
  const ended = { message: "ok", other_sessions_ended: true };
  let resent = 0;
  await page.route("**/api/emails/resend", (route) => {
    resent += 1;
    return resent === 1
      ? route.fulfill({
          status: 429,
          json: { detail: "Please try again in a few minutes." },
        })
      : route.fulfill({ status: 204 });
  });
  await page.context().addCookies([
    {
      name: "sessionid",
      value: "billing-fixture-session",
      domain: "127.0.0.1",
      path: "/",
    },
  ]);
  await page.route("**/api/auth/login/", (route) => {
    recent = true;
    return route.fulfill({ json: { key: "session" } });
  });
  await page.route("**/api/auth/user/", (route) =>
    route.fulfill({
      json: { id: 8106, username: USER, full_name: "Fixture Owner" },
    }),
  );
  await page.route("**/api/emails/password-is-set", (route) =>
    route.fulfill({ json: { password_set: true } }),
  );
  await page.route("**/api/otp/status/", (route) =>
    route.fulfill({ json: { enabled } }),
  );
  await page.route("**/api/otp/setup/", (route) =>
    recent
      ? route.fulfill({
          status: 201,
          json: {
            otp_uri: "otpauth://totp/Free2Z:fixture?secret=FIXTURE",
            secret: "FIXTURE",
          },
        })
      : route.fulfill({ status: 401, json: CHALLENGE }),
  );
  await page.route("**/api/otp/enable/", (route) => {
    enabled = true;
    return route.fulfill({
      json: { ...ended, email_confirmation_ended: true },
    });
  });
  await page.route("**/api/otp/disable/", (route) => {
    removals.push(route.request().postDataJSON());
    enabled = false;
    return route.fulfill({ json: ended });
  });
  await page.setViewportSize({ width: 1280, height: 900 });
  const recoveryReads = await installSettingsAccountFixture(page);
  await openHydratedSettings(page, SETTINGS, recoveryReads, "Security");

  await page.getByRole("button", { name: "Activate MFA" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Turning on MFA needs a recent sign-in");
  await dialog.locator("#username").fill(USER);
  await dialog.locator("#password").fill("correct-password");
  await dialog.getByRole("button", { name: "Log in", exact: true }).click();

  // The sign-in carries straight on to the setup.
  await expect(dialog.locator("#mfaSecret")).toHaveValue("FIXTURE");
  await expect(dialog.getByTestId("mfa-signs-out-elsewhere")).toContainText(
    "signs you out on your other devices",
  );
  await dialog.locator("#mfaToken").fill("123456");
  const signedOut = page.locator("[data-sonner-toast]").filter({
    hasText: "You were signed out on your other devices.",
  });
  await expect(signedOut.filter({ hasText: "MFA enabled." })).toContainText(
    "Connected apps must ask for access again.",
  );

  // A pending email confirmation ended too, and a new link is one click away.
  const emailLink = page.getByTestId("mfa-email-link-ended");
  await expect(emailLink).toContainText("no longer works");
  const resend = emailLink.getByRole("button", { name: "Resend Confirmation" });
  await resend.click();
  await expect(
    page.getByText("Please try again in a few minutes."),
  ).toBeVisible();
  // Notices like these stay until they are closed, two at a time.
  for (const text of ["MFA enabled.", "Please try again in a few minutes."]) {
    await page
      .locator("[data-sonner-toast]")
      .filter({ hasText: text })
      .getByRole("button", { name: "Close notification" })
      .click();
  }

  await page.getByRole("button", { name: "Manage Settings" }).click();
  const disable = dialog.getByRole("button", { name: "Disable MFA" });
  await expect(disable).toBeDisabled();
  await dialog
    .getByRole("button", { name: "Use your password instead" })
    .click();
  await dialog.locator("#mfaPassword").fill("correct-password");
  await disable.click();
  await expect(signedOut.filter({ hasText: "MFA disabled." })).toBeVisible();
  // The offer stays through a second change, until a new link is sent.
  await expect(emailLink).toBeVisible();
  await resend.click();
  await expect(emailLink).toHaveCount(0);
  expect(resent).toBe(2);
  expect(removals).toEqual([{ password: "correct-password" }]);
});

for (const method of [
  "wallet",
  "google",
  "x",
  "x-not-ready",
  "x-unconfigured",
  "x-reconnect",
  "x-invalid-provider",
  "legacy-x",
  "legacy-x-cancelled",
  "bad-state",
  "bad-otp",
  "expired-submit",
] as const) {
  test(`passwordless recovery-email reauthentication through ${method} fences the draft`, async ({
    page,
    context,
  }) => {
    const provider = method.startsWith("x") ? "x" : "google";
    const hiddenX = ["x-not-ready", "x-unconfigured", "x-reconnect"].includes(
      method,
    );
    let recent = false;
    let proofs = 0;
    const writes: string[] = [];
    await context.addCookies([
      {
        name: "sessionid",
        value: "billing-fixture-session",
        domain: "127.0.0.1",
        path: "/",
      },
    ]);
    await context.route("**/api/emails/status", (route) =>
      route.fulfill({
        json: {
          email: null,
          confirmed: false,
          pending: false,
          is_public: false,
          get_notifications: false,
        },
      }),
    );
    await context.route("**/api/auth/user/", (route) =>
      route.fulfill({
        json: { id: 8106, username: USER, full_name: "Fixture Owner" },
      }),
    );
    await context.route("**/api/auth/social/", (route) =>
      route.fulfill({
        json: [
          { provider, needs_reconnect: method === "x-reconnect" },
          ...(hiddenX ? [{ provider: "google", needs_reconnect: false }] : []),
        ],
      }),
    );
    await context.route("**/api/auth/social/providers/", (route) =>
      route.fulfill({
        json: {
          providers: [
            {
              provider,
              configured: method !== "x-unconfigured",
              web_reauthentication: method !== "x-not-ready",
            },
            ...(hiddenX
              ? [
                  {
                    provider: "google",
                    configured: true,
                    web_reauthentication: true,
                  },
                ]
              : []),
          ],
        },
      }),
    );
    await context.route("**/api/auth/recent/", (route) =>
      route.fulfill({
        status: recent ? 200 : 401,
        json: recent ? { username: USER } : CHALLENGE,
      }),
    );
    await context.route("**/api/emails/add", (route) => {
      writes.push(route.request().postDataJSON().email);
      return route.fulfill({
        status: recent ? 201 : 401,
        json: recent ? {} : CHALLENGE,
      });
    });
    await context.route("**/api/auth/zcash/challenge/", (route) =>
      route.fulfill({
        json: { challenge: "Free2Z sign-in fixture challenge" },
      }),
    );
    await context.route("**/api/auth/zcash/login/", (route) => {
      expect(route.request().postDataJSON()).toMatchObject({
        address: "t1existing",
        challenge: "Free2Z sign-in fixture challenge",
        signature: "wallet-signed-proof",
      });
      recent = true;
      return route.fulfill({ json: { token: "discarded-native-token" } });
    });
    let starts = 0;
    await context.route(`**/api/auth/social/${provider}/start?*`, (route) => {
      starts++;
      const redirect = new URL(route.request().url()).searchParams.get(
        "redirect_uri",
      )!;
      return route.fulfill({
        json: {
          state: "provider-state",
          authorize_url: `${redirect}?state=${method === "bad-state" ? "wrong-state" : "provider-state"}&code=one-time-code`,
        },
      });
    });
    await context.route("**/api/twitter/start", (route) =>
      route.fulfill({
        json: {
          authorize_url: "https://x.com/i/oauth2/authorize?state=legacy",
        },
      }),
    );
    await context.route("https://x.com/i/oauth2/authorize?*", async (route) => {
      if (method === "legacy-x-cancelled") {
        return route.fulfill({ contentType: "text/html", body: "Sign in" });
      }
      recent = true;
      const origin = new URL(page.url()).origin;
      await route.fulfill({
        status: 302,
        headers: { location: `${origin}/${USER}/dashboard/profile` },
      });
    });
    await context.route(`**/api/auth/social/${provider}/`, (route) => {
      proofs++;
      expect(route.request().postDataJSON()).toMatchObject({
        state: "provider-state",
        code: "one-time-code",
        otp_token: "654321",
      });
      if (method === "bad-otp")
        return route.fulfill({
          status: 401,
          json: { detail: "Invalid two-factor code." },
        });
      recent = true;
      return route.fulfill({ json: { token: "discarded-native-token" } });
    });
    if (method === "x-invalid-provider") {
      await context.addInitScript(() => {
        if (location.pathname !== "/oauth/reauth-callback") return;
        const attempt = JSON.parse(sessionStorage.getItem("free2z-reauth")!);
        attempt.provider = "twitter";
        sessionStorage.setItem("free2z-reauth", JSON.stringify(attempt));
      });
    }
    await page.setViewportSize({ width: 1280, height: 900 });
    const recoveryReads = await installSettingsAccountFixture(page);
    await openHydratedSettings(page, SETTINGS, recoveryReads, "Account");
    const email = page.getByLabel("Email Address", { exact: true });
    await email.fill("pending@example.com");
    await page.getByRole("button", { name: "Update", exact: true }).click();
    await page
      .getByTestId("email-reauthentication")
      .getByRole("button", { name: "Sign in again" })
      .click();
    const dialog = page.getByRole("dialog");
    if (hiddenX) {
      // Wait for both discovery responses to render before asserting absence.
      await expect(
        dialog.getByRole("button", { name: "Continue with Google" }),
      ).toBeVisible();
      await expect(
        dialog.getByRole("button", { name: "Continue with X", exact: true }),
      ).toHaveCount(0);
      // The independently configured legacy-X path stays available.
      await expect(
        dialog.getByRole("button", { name: "Continue with linked X account" }),
      ).toBeVisible();
      expect(starts).toBe(0);
      expect(proofs).toBe(0);
      expect(recent).toBe(false);
      await page.keyboard.press("Escape");
      await expect(email).toHaveValue("pending@example.com");
      expect(writes).toEqual(["pending@example.com"]);
      return;
    }
    if (method === "wallet") {
      await dialog
        .getByText("Sign in with an existing Zcash wallet", { exact: true })
        .click();
      await dialog
        .getByLabel("Zcash address", { exact: true })
        .fill("t1existing");
      await dialog
        .getByRole("button", { name: "Get sign-in challenge" })
        .click();
      await expect(dialog.getByLabel("Free2Z sign-in challenge")).toHaveValue(
        "Free2Z sign-in fixture challenge",
      );
      await dialog.getByLabel("Wallet signature").fill("wallet-signed-proof");
      await dialog
        .getByRole("button", { name: "Verify wallet signature" })
        .click();
    } else if (method === "legacy-x" || method === "legacy-x-cancelled") {
      const opened = context.waitForEvent("page");
      await dialog
        .getByRole("button", { name: "Continue with linked X account" })
        .click();
      const popup = await opened;
      if (method === "legacy-x-cancelled") {
        await expect(popup).toHaveURL(/x\.com\/i\/oauth2\/authorize/);
        await popup.close();
        await expect(dialog.getByRole("alert")).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(email).toHaveValue("pending@example.com");
        expect(writes).toEqual(["pending@example.com"]);
        return;
      }
    } else {
      const opened = context.waitForEvent("page");
      await dialog
        .getByRole("button", {
          name: provider === "x" ? "Continue with X" : "Continue with Google",
          exact: true,
        })
        .click();
      const popup = await opened;
      if (method === "bad-state" || method === "x-invalid-provider") {
        await expect(popup.getByTestId("reauth-callback-status")).toContainText(
          "invalid or expired",
          { timeout: 30_000 },
        );
        expect(proofs).toBe(0);
        expect(recent).toBe(false);
        await popup.close();
        await expect(dialog.getByRole("alert")).toContainText("cancelled");
        await page.keyboard.press("Escape");
        await expect(email).toHaveValue("pending@example.com");
        expect(writes).toEqual(["pending@example.com"]);
        return;
      }
      // Provider MFA is entered only AFTER OAuth returns, so a code cannot
      // expire while the user is still signing in at the provider.
      await expect(popup).toHaveURL(/\/oauth\/reauth-callback$/);
      await popup
        .getByLabel("Current two-factor code (if enabled)")
        .fill("654321");
      if (method === "expired-submit") {
        await popup.evaluate(() => {
          const now = Date.now();
          Date.now = () => now + 301000;
        });
      }
      // Two same-turn submit events must redeem the one-time proof only once.
      await popup.locator("form").evaluate((form) => {
        form.dispatchEvent(
          new Event("submit", { bubbles: true, cancelable: true }),
        );
        form.dispatchEvent(
          new Event("submit", { bubbles: true, cancelable: true }),
        );
      });
      if (method === "bad-otp" || method === "expired-submit") {
        await expect(popup.getByTestId("reauth-callback-status")).toContainText(
          "start again from settings",
        );
        await expect(
          popup.getByRole("button", { name: "Finish signing in" }),
        ).toHaveCount(0);
        expect(proofs).toBe(method === "bad-otp" ? 1 : 0);
        expect(recent).toBe(false);
        await popup.close();
        await page.keyboard.press("Escape");
        await expect(email).toHaveValue("pending@example.com");
        expect(writes).toEqual(["pending@example.com"]);
        return;
      }
      await expect.poll(() => proofs).toBe(1);
    }
    await expect(dialog).toHaveCount(0);
    await expect(page).toHaveURL(SETTINGS);
    await expect(email).toHaveValue("pending@example.com");
    expect(writes).toEqual(["pending@example.com"]);
    await page.getByRole("button", { name: "Update", exact: true }).click();
    await expect.poll(() => writes.length).toBe(2);
    await expect(
      page.getByText("Email update requested.", { exact: true }),
    ).toBeVisible();
    expect(
      await page.evaluate(() =>
        JSON.stringify({ ...localStorage, ...sessionStorage }),
      ),
    ).not.toContain("discarded-native-token");
  });
}
