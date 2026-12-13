import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";
import * as stateHelpers from "../src/lib/kyc/state.js";
import { readErrorDetail } from "../src/lib/kyc/uploads.js";

const client = await readFile(
  new URL("../src/lib/kyc/client.js", import.meta.url),
  "utf8",
);
const page = await readFile(
  new URL(
    "../src/routes/[username]/dashboard/kyc/+page.svelte",
    import.meta.url,
  ),
  "utf8",
);
const stripImports = (source) =>
  source.replace(/^\s*import\s[\s\S]*?from\s+["'][^"']+["'];/gm, "");

function intake(profile, respond) {
  const seen = [];
  const mounts = [];
  const context = vm.createContext({
    ...stateHelpers,
    data: { profile, documents: { id_front: true, live_photo: true } },
    FormData,
    File,
    readErrorDetail,
    onMount(callback) {
      mounts.push(callback);
    },
    tick: async () => {},
    $t: (_key, fallback) => fallback,
    preflightUpload: () => null,
    TAX_FORM_EXTENSIONS: ["pdf"],
    apiFetch: async (url, init = {}) => {
      const payload =
        init.body instanceof FormData
          ? Object.fromEntries(init.body)
          : init.body
            ? JSON.parse(init.body)
            : null;
      seen.push({ url, method: init.method, payload });
      const [body, status = 200] = await respond(url, payload, init.method);
      return new Response(status === 204 ? null : JSON.stringify(body), {
        status,
      });
    },
  });
  // Execute the shipping request module and page handlers, replacing only
  // imports/framework mounting. No test-only copy of payload construction.
  const script = page.slice(
    page.indexOf("<script>") + 8,
    page.indexOf("</script>"),
  );
  vm.runInContext(
    stripImports(client).replace(/\bexport /g, "") +
      "\n" +
      stripImports(script).replace("export let data;", "") +
      `
    globalThis.flow = { submitBasicInfo, handleTaxFormFile, removeTaxForm,
      submitSignature, submitApplication, reopenApplication,
      signAs(value) { signatureDraft = value; },
      snapshot() { return { ...state, taxFormUrl, pageError, activeStep, signatureConsent, consentAccepted }; }
    };`,
    context,
  );
  return {
    flow: context.flow,
    seen,
    mount: () => Promise.all(mounts.map((callback) => callback())),
  };
}

for (const [is_us, is_individual, kind] of [
  [true, true, "W-9"],
  [false, true, "W-8BEN"],
  [false, false, "W-8BEN-E"],
]) {
  test(`shipping Svelte handlers upload, sign and submit ${kind} at the returned version`, async () => {
    const profile = {
      is_us,
      is_individual,
      tax_form_version: 7,
      tax_form_signature: "Old signature",
    };
    const { flow, seen } = intake(profile, (url) => {
      if (url.endsWith("user-profile"))
        return [{ ...profile, tax_form_signature: "", tax_form_version: 8 }];
      if (url.endsWith("get-tax-form-file")) return [{ file: null }];
      if (url.endsWith("upload-tax-form"))
        return [{ file_url: "/private/form.pdf", tax_form_version: 9 }, 201];
      if (url.endsWith("tax-form-signature"))
        return [{ tax_form_signature: "Ada" }];
      return [{ status: "PENDING" }];
    });
    await flow.submitBasicInfo();
    assert.equal(flow.snapshot().signature, "");
    await flow.handleTaxFormFile({
      currentTarget: { files: [new File(["pdf"], "tax.pdf")] },
    });
    flow.signAs("Ada");
    await flow.submitSignature();
    await flow.submitApplication();
    const writes = seen.filter(({ url }) =>
      /upload-tax-form|tax-form-signature|change-status/.test(url),
    );
    assert.equal(writes.length, 3);
    assert.equal(writes[0].payload.file.name, "tax.pdf");
    assert.equal(writes[0].payload.tax_form_version, "8");
    assert.equal(writes[0].payload.tax_form_classification, kind);
    assert.deepEqual(writes[1].payload, {
      tax_form_signature: "Ada",
      tax_form_version: 9,
      tax_form_classification: kind,
    });
    assert.deepEqual(writes[2].payload, {
      tax_form_version: 9,
      tax_form_classification: kind,
    });
    assert.equal(flow.snapshot().applicationStatus, "PENDING");
  });
}

for (const action of ["upload", "sign", "submit"]) {
  test(`${action} conflict refreshes the viewed form without retrying the write`, async () => {
    const profile = {
      is_us: true,
      is_individual: true,
      tax_form_version: 2,
      tax_form_signature: "Old",
    };
    const { flow, seen } = intake(profile, (url, _payload, method) => {
      if (url.endsWith("tax-form-signature") && method === "GET")
        return [{ tax_form_signature: "" }];
      if (url.endsWith("user-profile"))
        return [
          {
            ...profile,
            is_us: false,
            tax_form_version: 3,
            tax_form_signature: "",
          },
        ];
      if (url.endsWith("get-tax-form-file")) return [{ file: null }];
      return [{ message: "Refresh the current form." }, 409];
    });
    if (action === "upload")
      await flow.handleTaxFormFile({
        currentTarget: { files: [new File(["pdf"], "tax.pdf")] },
      });
    if (action === "sign") {
      flow.signAs("Ada");
      await flow.submitSignature();
    }
    if (action === "submit") await flow.submitApplication();
    assert.equal(seen.filter(({ method }) => method === "POST").length, 1);
    assert.equal(flow.snapshot().taxFormVersion, 3);
    assert.equal(flow.snapshot().isUs, false);
    assert.equal(flow.snapshot().signature, "");
    assert.equal(flow.snapshot().signatureConsent, false);
    assert.equal(
      flow.snapshot().activeStep,
      stateHelpers.KYC_STEPS.indexOf("taxForm"),
    );
    assert.equal(flow.snapshot().pageError, "Refresh the current form.");
  });
}

test("successful deletion clears local signature without an invalid post-delete signing request", async () => {
  const { flow, seen } = intake(
    {
      is_us: true,
      is_individual: true,
      tax_form_version: 4,
      tax_form_signature: "Ada",
    },
    () => [null, 204],
  );
  await flow.removeTaxForm();
  assert.equal(seen.length, 1);
  assert.equal(seen[0].method, "DELETE");
  assert.equal(flow.snapshot().signature, "");
});

test("an unknown server version cannot be guessed as zero", () => {
  assert.throws(
    () =>
      stateHelpers.taxFormPrecondition(
        stateHelpers.toServerState({
          profile: { is_us: true, is_individual: true },
        }),
      ),
    /Reload/,
  );
});

test("an older mount preview cannot replace the document returned by a completed upload", async () => {
  let resolvePreview;
  const oldPreview = new Promise((resolve) => {
    resolvePreview = resolve;
  });
  const { flow, seen, mount } = intake(
    { is_us: true, is_individual: true, tax_form_version: 4 },
    (url) => {
      if (url.endsWith("get-tax-form-file")) return oldPreview;
      if (url.endsWith("upload-tax-form"))
        return [{ file_url: "/private/B.pdf", tax_form_version: 5 }, 201];
      if (url.endsWith("tax-form-signature"))
        return [{ tax_form_signature: "Ada" }];
      return [{}];
    },
  );
  const loading = mount();
  await flow.handleTaxFormFile({
    currentTarget: { files: [new File(["B"], "B.pdf")] },
  });
  resolvePreview([{ file: "/private/A.pdf" }]);
  await loading;
  assert.equal(flow.snapshot().taxFormUrl, "/private/B.pdf");
  flow.signAs("Ada");
  await flow.submitSignature();
  assert.equal(
    seen.find(
      ({ url, method }) =>
        url.endsWith("tax-form-signature") && method === "POST",
    ).payload.tax_form_version,
    5,
  );
});
