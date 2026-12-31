import { expect, test, type Page, type Route } from "@playwright/test";
import {
  installSettingsAccountFixture,
  openHydratedSettings,
} from "./settings-account-fixture";

/**
 * Settings, Security, Manage Settings, Disable MFA.
 *
 * The dialog asks for a current authenticator code or the account password,
 * sends it in the request body, and says what to do when the server refuses.
 */

// Fixture literals are duplicated in tests/browser/mock-api.mjs; keep in sync.
const SESSION = "billing-fixture-session";
const USER = "fixtureowner";

const REFUSED =
  "A valid current TOTP token or your account password is required to disable MFA.";

type Reply = {
  status: number;
  json: unknown;
  headers?: Record<string, string>;
};

const OK: Reply = {
  status: 200,
  json: { message: "OTP deleted successfully." },
};

/** Signs in, serves `replies` in order, and opens the manage dialog. */
async function openManageDialog(
  page: Page,
  replies: Reply[],
  { passwordSet = true, enabledAfter = false } = {},
) {
  await page.context().clearCookies();
  await page
    .context()
    .addCookies([
      { name: "sessionid", value: SESSION, domain: "127.0.0.1", path: "/" },
    ]);
  await page.route("**/api/emails/password-is-set", (route) =>
    route.fulfill({ json: { password_set: passwordSet } }),
  );
  let enabled = true;
  let statusReads = 0;
  await page.route("**/api/otp/status/", (route) => {
    statusReads += 1;
    return route.fulfill({ json: { enabled } });
  });
  const requests: { method: string; url: string; body: unknown }[] = [];
  await page.route("**/api/otp/disable/**", (route: Route) => {
    const request = route.request();
    requests.push({
      method: request.method(),
      url: request.url(),
      body: request.postDataJSON(),
    });
    const reply = replies[requests.length - 1];
    if (!reply) return route.abort();
    if (reply.status === 200 || reply.status === 400) enabled = enabledAfter;
    return route.fulfill(reply);
  });

  const recoveryReads = await installSettingsAccountFixture(page);
  await openHydratedSettings(
    page,
    `/${USER}/dashboard/settings`,
    recoveryReads,
    "Security",
  );
  const manage = page.getByRole("button", { name: "Manage Settings" });
  await expect(manage).toBeEnabled();
  await manage.click();
  const dialog = page.getByRole("dialog", { name: "Manage MFA" });
  await expect(dialog).toBeVisible();
  return {
    dialog,
    requests,
    statusReads: () => statusReads,
    code: dialog.getByLabel("Verification Code"),
    password: dialog.getByLabel("Current Password"),
    submit: dialog.getByRole("button", { name: "Disable MFA" }),
    error: dialog.getByRole("alert"),
  };
}

test("a current code turns two-factor off and the page shows it", async ({
  page,
}) => {
  const { dialog, requests, statusReads, code, submit } =
    await openManageDialog(page, [OK]);

  await expect(code).toBeFocused();
  await expect(submit).toBeDisabled();
  await code.pressSequentially("123 45");
  await expect(submit).toBeDisabled();
  await code.pressSequentially("6");
  await expect(code).toHaveValue("123456");
  // A complete code waits for the button.
  await expect(submit).toBeEnabled();
  expect(requests).toEqual([]);

  const readsBefore = statusReads();
  await submit.click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText("MFA Disabled", { exact: true })).toBeVisible();
  const activate = page.getByRole("button", { name: "Activate MFA" });
  await expect(activate).toBeEnabled();
  await expect(activate).toBeFocused();
  expect(statusReads()).toBe(readsBefore + 1);

  expect(requests).toHaveLength(1);
  expect(requests[0].method).toBe("DELETE");
  expect(requests[0].body).toEqual({ token: "123456" });
  expect(new URL(requests[0].url).pathname).toBe("/api/otp/disable/");
  expect(new URL(requests[0].url).search).toBe("");
  expect(page.url()).not.toContain("123456");
});

test("the account password works in place of a code", async ({ page }) => {
  const { dialog, requests, code, password, submit } = await openManageDialog(
    page,
    [OK],
  );

  await dialog
    .getByRole("button", { name: "Use your password instead" })
    .click();
  await expect(code).toHaveCount(0);
  await expect(password).toBeFocused();
  await expect(password).toHaveAttribute("type", "password");
  await expect(password).toHaveAttribute("autocomplete", "current-password");
  await expect(submit).toBeDisabled();

  await password.fill(" a pass phrase ");
  await password.press("Enter");
  await expect(dialog).toBeHidden();
  expect(requests.map(({ body }) => body)).toEqual([
    { password: " a pass phrase " },
  ]);
  expect(page.url()).not.toContain("phrase");
});

test("a wrong code shows the server's reason and asks again", async ({
  page,
}) => {
  const { dialog, requests, code, submit, error } = await openManageDialog(
    page,
    [{ status: 403, json: { message: REFUSED } }, OK],
  );

  await code.fill("000000");
  await submit.click();
  await expect(error).toHaveText(REFUSED);
  await expect(code).toHaveValue("");
  await expect(code).toBeFocused();
  await expect(code).toHaveAttribute("aria-invalid", "true");
  await expect(code).toHaveAccessibleDescription(
    `${REFUSED} Enter the current 6-digit code from your authenticator app.`,
  );

  await code.fill("654321");
  await submit.click();
  await expect(dialog).toBeHidden();
  expect(requests.map(({ body }) => body)).toEqual([
    { token: "000000" },
    { token: "654321" },
  ]);
});

test("an attempt limit says how long to wait until the other proof is chosen", async ({
  page,
}) => {
  const { dialog, requests, code, password, submit, error } =
    await openManageDialog(page, [
      {
        status: 429,
        headers: { "Retry-After": "300" },
        json: { message: "Too many two-factor attempts." },
      },
      OK,
    ]);

  await code.fill("000000");
  await submit.click();
  await expect(error).toHaveText(
    "Too many attempts. Wait 5 minutes and try again.",
  );

  await dialog
    .getByRole("button", { name: "Use your password instead" })
    .click();
  await expect(error).toHaveCount(0);
  await password.fill("right-password");
  await submit.click();
  await expect(dialog).toBeHidden();
  expect(requests.map(({ body }) => body)).toEqual([
    { token: "000000" },
    { password: "right-password" },
  ]);
});

test("an account without a password is asked for a code only", async ({
  page,
}) => {
  const { dialog, code } = await openManageDialog(page, [], {
    passwordSet: false,
  });
  await expect(code).toBeVisible();
  await expect(
    dialog.getByRole("button", { name: "Use your password instead" }),
  ).toHaveCount(0);
});

test("two-factor already turned off elsewhere is shown as off", async ({
  page,
}) => {
  const { dialog, code, submit } = await openManageDialog(page, [
    { status: 400, json: { message: "OTP is not enabled." } },
  ]);
  await code.fill("123456");
  await submit.click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText("OTP is not enabled.")).toBeVisible();
  await expect(page.getByText("MFA Disabled", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Activate MFA" }),
  ).toBeFocused();
});

test("closing the dialog forgets what was typed", async ({ page }) => {
  const { dialog, code, password } = await openManageDialog(page, []);
  await dialog
    .getByRole("button", { name: "Use your password instead" })
    .click();
  await password.fill("half-typed");
  await dialog.getByRole("button", { name: "Close" }).first().click();
  await expect(dialog).toBeHidden();

  await page.getByRole("button", { name: "Manage Settings" }).click();
  await expect(code).toHaveValue("");
  await dialog
    .getByRole("button", { name: "Use your password instead" })
    .click();
  await expect(password).toHaveValue("");
});

test("every control stays reachable on a short screen", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 480 });
  const { dialog, code, submit, error } = await openManageDialog(page, [
    { status: 403, json: { message: REFUSED } },
  ]);
  await code.fill("000000");
  await submit.click();
  await expect(error).toBeVisible();
  for (const control of [
    dialog.getByRole("heading", { name: "Manage MFA" }),
    dialog.getByRole("button", { name: "Close" }).first(),
  ]) {
    await control.scrollIntoViewIfNeeded();
    await expect(control).toBeInViewport({ ratio: 1 });
  }
});
