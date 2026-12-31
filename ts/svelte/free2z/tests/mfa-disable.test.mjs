// Turning two-factor off sends one proof in the shape
// `DELETE /api/otp/disable/` reads, and words a refusal so the reader knows
// what to do next. Wording runs through the real catalogs, so a key that
// resolves to the wrong entry fails here.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

import { readApiError } from "../src/lib/api/api-errors.js";
import { retryAfterSeconds } from "../src/lib/api/retry-after.ts";
import {
  codeDigits,
  describeMfaDisableFailure,
  mfaDisableRequest,
  mfaProofComplete,
} from "../src/lib/mfa-disable.ts";

const APP_ROOT = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const CATALOGS = Object.fromEntries(
  ["en", "es", "fr", "pt-BR"].map((locale) => [
    locale,
    JSON.parse(
      fs.readFileSync(
        path.join(APP_ROOT, "src", "lib", "locales", `${locale}.json`),
        "utf8",
      ),
    ),
  ]),
);

/** Same resolution as `translate()`: the catalog entry wins over the fallback. */
function translator(locale) {
  return (key, fallback, params) => {
    const found = key
      .split(".")
      .reduce((node, part) => node?.[part], CATALOGS[locale]);
    return String(found ?? fallback).replace(/\{([^{}]+)\}/g, (whole, name) =>
      params && Object.hasOwn(params, name) ? String(params[name]) : whole,
    );
  };
}

function describe(failure, locale = "en") {
  return describeMfaDisableFailure(
    { message: "", retryAfter: null, ...failure },
    translator(locale),
    locale,
  );
}

test("a code is sent as `token` and a password as `password`, in a JSON body", () => {
  const code = mfaDisableRequest("code", "123456");
  assert.equal(code.method, "DELETE");
  assert.equal(code.headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(code.body), { token: "123456" });

  const password = mfaDisableRequest("password", " pass phrase ");
  assert.deepEqual(JSON.parse(password.body), { password: " pass phrase " });
});

test("a code is six digits however it was typed or pasted", () => {
  assert.equal(codeDigits("123 456"), "123456");
  assert.equal(codeDigits("123-456\n"), "123456");
  assert.equal(codeDigits("12a"), "12");

  assert.equal(mfaProofComplete("code", "123456"), true);
  for (const value of ["", "12345", "1234567"]) {
    assert.equal(mfaProofComplete("code", value), false, value);
  }
  assert.equal(mfaProofComplete("password", ""), false);
  assert.equal(mfaProofComplete("password", " "), true);
});

test("a wrong proof shows the server's own sentence", async () => {
  const sentence =
    "A valid current TOTP token or your account password is required to disable MFA.";
  const { status, message } = await readApiError(
    Response.json({ message: sentence }, { status: 403 }),
  );
  assert.equal(describe({ status, message }), sentence);
});

test("a refusal without a reason still says what failed", () => {
  assert.equal(describe({ status: 500 }), "Failed to disable MFA.");
});

test("an attempt limit says how long to wait", () => {
  const limited = (retryAfter, locale) =>
    describe(
      { status: 429, message: "Too many two-factor attempts.", retryAfter },
      locale,
    );
  assert.equal(
    limited("300"),
    "Too many attempts. Wait 5 minutes and try again.",
  );
  // The password's own limit is longer.
  assert.equal(
    limited("900"),
    "Too many attempts. Wait 15 minutes and try again.",
  );
  // The one-per-second pacer answers 429 too.
  assert.equal(limited("1"), "Too many attempts. Wait 1 second and try again.");
  // Never shorter than the server asked for.
  assert.equal(
    limited("61"),
    "Too many attempts. Wait 2 minutes and try again.",
  );
  assert.equal(
    limited(null),
    "Too many attempts. Wait a few minutes and try again.",
  );
  assert.equal(
    limited("300", "es"),
    "Demasiados intentos. Espera 5 minutos e inténtalo de nuevo.",
  );
  assert.equal(
    limited("300", "fr"),
    "Trop de tentatives. Patientez 5 minutes puis réessayez.",
  );
  assert.equal(
    limited("300", "pt-BR"),
    "Muitas tentativas. Aguarde 5 minutos e tente novamente.",
  );
});

test("Retry-After is read as seconds or as a date", () => {
  assert.equal(retryAfterSeconds("300"), 300);
  assert.equal(retryAfterSeconds("0.4"), 1);
  for (const value of [null, undefined, "", "0", "soon"]) {
    assert.equal(retryAfterSeconds(value), null, String(value));
  }
  const inAMinute = retryAfterSeconds(
    new Date(Date.now() + 60_000).toUTCString(),
  );
  assert.ok(inAMinute > 55 && inAMinute <= 60, String(inAMinute));
});
