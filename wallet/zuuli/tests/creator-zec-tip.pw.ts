import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { MESSAGE_KEYS, type MessageKey } from "../src/i18n/messages";

type ReceiptLocale = "en" | "es" | "fr";

function catalogMessage(locale: ReceiptLocale, key: MessageKey): string {
  let value: unknown = JSON.parse(
    readFileSync(
      new URL(`../src/i18n/locales/${locale}.json`, import.meta.url),
      "utf8",
    ),
  );
  for (const segment of key.split("."))
    value = (value as Record<string, unknown>)[segment];
  if (typeof value !== "string")
    throw new Error(`missing test catalog value: ${locale} ${key}`);
  return value;
}

const PHONE = { width: 320, height: 568 };

/**
 * The wallet side of the creator ZEC tip — `/wallet/send/creator-tip`,
 * `src/lib/wallet/creator-tip.ts` and `Send.tsx`'s locked-destination branch —
 * survives #904 phase 4 as the landing point the intent bridge (#905) will
 * drive. Its *issuer* did not: the tip dialog lived in `features/creator`,
 * which moved to `wallet/free2z`.
 *
 * `createCreatorTipRouteState` keeps its issued snapshot in module memory and
 * hands out only a lookup nonce, precisely so a route state cannot authenticate
 * itself. Nothing in this app can mint one any more, so the six tests that
 * entered through the dialog cannot be driven from a browser at all — the
 * route now always fails closed, which is what remains testable here and is
 * exactly the property that matters until #905 lands an authenticated issuer.
 *
 * The validation contract those tests exercised is unit-covered in
 * `src/lib/wallet/creator-tip.test.ts`, which is untouched.
 */

test("an unissued creator-tip route fails closed without an editable recipient", async ({
  page,
}) => {
  await page.setViewportSize(PHONE);
  await page.goto("/wallet/send/creator-tip");

  await expect(page.getByRole("alert")).toContainText(
    "payment details could not be verified",
  );
  await expect(page.getByLabel("Recipient address")).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Review payment" }),
  ).toHaveCount(0);
});

test("a forged creator-tip route state cannot unlock the destination", async ({
  page,
}) => {
  // The negative control the deleted tests can no longer supply: a caller that
  // fabricates a well-formed route state — the shape a compromised renderer
  // would produce under #367 — must still be refused, because the nonce is a
  // capability into an in-process map, not a claim the state carries.
  await page.setViewportSize(PHONE);
  await page.goto("/wallet/send");
  await page.evaluate(() => {
    const forged = {
      creatorTip: {
        version: 1,
        nonce: "00000000-0000-4000-8000-000000000000",
        username: "zooko",
        label: "Zooko",
        recipient: "u1attackercontrolleddestination",
      },
    };
    const current = window.history.state as Record<string, unknown> | null;
    window.history.pushState(
      { ...current, usr: forged, key: "forged", idx: 1 },
      "",
      "/wallet/send/creator-tip",
    );
    window.dispatchEvent(
      new PopStateEvent("popstate", { state: window.history.state }),
    );
  });

  await expect(page).toHaveURL(/\/wallet\/send\/creator-tip$/);
  await expect(page.getByRole("alert")).toContainText(
    "payment details could not be verified",
  );
  await expect(page.getByLabel("Recipient address")).toHaveCount(0);
  await expect(page.getByText("u1attackercontrolleddestination")).toHaveCount(
    0,
  );
});

// Read-only receipt navigation uses the native wallet history adapter, never
// transaction values supplied by the link. These are controlled browser fixtures,
// not evidence of a signed mobile App Link or a real payment.
for (const locale of ["en", "es", "fr"] as const) {
  test(`a receipt selects exact durable-history state and an unknown id stays unknown (${locale})`, async ({
    page,
  }) => {
    await page.addInitScript(
      ({ language }) => {
        localStorage.setItem("zuuli.knox.token", "mock-knox-token");
        localStorage.setItem("free2z-locale", language);
      },
      { language: locale },
    );
    const copyTransactionId = catalogMessage(
      locale,
      MESSAGE_KEYS.featuresWalletHistoryCopyTransactionID,
    );
    const missingTitle = catalogMessage(
      locale,
      MESSAGE_KEYS.walletHistoryMissingTitle,
    );
    const txid =
      "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d8e9f0a1b2";
    await page.goto(`/wallet/history?txid=${txid}`);
    const transaction = page.locator("[data-wallet-transaction]");
    await expect(transaction).toBeVisible({ timeout: 15_000 });
    await expect(transaction.getByText(txid, { exact: true })).toBeVisible();
    await expect(
      transaction.getByRole("button", { name: copyTransactionId, exact: true }),
    ).toHaveCount(1);
    await page.reload();
    await expect(transaction.getByText(txid, { exact: true })).toBeVisible();
    await page.goto(
      `/wallet/history?txid=${"ff".repeat(32)}&creator=Mallory&amount=999`,
    );
    await expect(transaction).toBeVisible();
    await expect(
      transaction.getByRole("button", { name: copyTransactionId, exact: true }),
    ).toHaveCount(0);
    await expect(transaction).not.toContainText("Mallory");
    await expect(transaction).not.toContainText("999");
    await expect(transaction.getByRole("button")).toHaveCount(2);
    await expect(transaction).toContainText(missingTitle);
  });
}
