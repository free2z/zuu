#!/usr/bin/env node

import fs from "node:fs";
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  compatibilityScopeIdentity,
  reviewedCompatibilityScope,
} from "./check-librustzcash-compat.mjs";

import { bootstrapStep } from "./ci-trust-bootstrap.mjs";

const FULL_COMMIT_SHA = /^[0-9a-f]{40}$/;
const POLICY_REPO_ROOT = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
);
const EXTERNAL_USES =
  /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+(?:\/[^@\s]+)?@([^@\s]+)$/;
const REQUIRED_WORKFLOW_PATH = ".github/workflows/zuuli.yml";
const REQUIRED_CLASSIC_WORKFLOW_PATH = ".github/workflows/zuuallet.yml";
const GATE_CHECKOUT_REFERENCE =
  "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1";
const GATE_POLICY_SELF_TEST_COMMAND =
  "node scripts/check-github-actions-pins.mjs --self-test";
const GATE_POLICY_COMMAND = "node scripts/check-github-actions-pins.mjs";
const CI_TRUST_SELF_TEST_COMMAND = "node scripts/check-ci-trust.mjs --self-test";
const CI_TRUST_COMMAND = "node scripts/check-ci-trust.mjs";
const WORKFLOW_GATES_SELF_TEST_COMMAND =
  "node scripts/check-workflow-gates.mjs --self-test";
const WORKFLOW_GATES_COMMAND = "node scripts/check-workflow-gates.mjs";
const LIBRUSTZCASH_POLICY_SELF_TEST_COMMAND =
  "node scripts/check-librustzcash-compat.mjs --self-test";
const LIBRUSTZCASH_POLICY_COMMAND =
  "node scripts/check-librustzcash-compat.mjs";
const POW_POLICY_SELF_TEST_COMMAND =
  "node scripts/free2z/check-pow-policy.mjs --self-test";
const POW_POLICY_COMMAND = "node scripts/free2z/check-pow-policy.mjs";
const REQUIRED_LIBRUSTZCASH_LOCKFILE_COUNT = 3;
const REQUIRED_LIBRUSTZCASH_PACKAGE_COUNT = 11;
const REQUIRED_LIBRUSTZCASH_SCOPE_DIGEST =
  "13c981f6266db17e68a925c54c230c6426f6b30274e985755482a02bb5a89330";
const GATE_VERDICT_COMMAND =
  "node scripts/check-github-actions-pins.mjs --verify-gate-results";
const WASM_POLICY_SELF_TEST_COMMAND =
  "node wallet/zuuli/scripts/wasm-boundary.mjs --self-test";
const WASM_POLICY_COMMAND = "node wallet/zuuli/scripts/wasm-boundary.mjs";
const FRONTEND_CHECKOUT_REFERENCE = GATE_CHECKOUT_REFERENCE;
const RUST_REQUIRED_JOB_IDS = new Set([
  "rust_fmt", "rust_deny", "rust_clippy", "rust_native_clippy", "rust_native_tests",
  "rust_plugin", "rust_msg_plugin", "rust_android_32", "rust_app", "rust_crypto_targets",
  "sdk_native", "sdk_mobile",
]);
// This package job intentionally runs on every PR, independently of the wallet
// selectors. Its success must never be mistaken for an illegitimate selected skip.
const ALWAYS_REQUIRED_JOB_IDS = new Set(["free2z_sdk_typescript", "svelte_advisory"]);
// Every dependency of the wallet gate must have an explicit selection authority.
const GATE_REQUIRED_JOB_IDS = new Set([
  "changes", "frontend", "surfaces", "zuuallet_schema",
  ...RUST_REQUIRED_JOB_IDS, ...ALWAYS_REQUIRED_JOB_IDS,
]);
const POLICED_RUST_ROOTS = ["wallet", "rs"];
const RUST_ROOT_CONTRACTS = [
  {
    root: "wallet",
    workflow: ".github/workflows/zuuli.yml",
    selectorStep: "Detect release-impacting ZUULI changes",
    selectorId: "filter",
    selectorOutput: "zuuli",
    jobSelectorOutput: "rust",
    selectorOutputs: [
      {
        name: "rust",
        probeRoot: "wallet",
        additionalProbePaths: [
          "wallet/zuuli/src-tauri/tauri.conf.json",
          "wallet/zuuli/src-tauri/capabilities/default.json",
          "wallet/zuuli/src-tauri/gen/android/app/src/main/AndroidManifest.xml",
          "wallet/zuuli/src-tauri/gen/apple/zuuli_iOS/zuuli_iOS.entitlements",
          "wallet/zuuli/src-tauri/build.rs",
          "wallet/zuuli/release.json",
          "wallet/e2e2z/src/lib/messaging/bridge.ts",
          "wallet/e2e2z/src/lib/messaging/handle-eligibility.fixtures.json",
          "wallet/shared/src/diagnostics/record.ts",
          "wallet/zuuli/scripts/status-freshness.mjs",
          "wallet/zuuli/src-tauri/unknown-input.bin",
          "z/openmls/openmls",
          "rs/crates/f2z-diagnostics/src/lib.rs",
          // Everything a macOS/Windows/iOS job builds from or executes must
          // keep selecting it; the #1785 CI-policy carve-out may not reach any
          // of these. The workflow itself, its cache action, the toolchain
          // pins, the submodules, and each script a Rust job runs.
          ".github/workflows/zuuli.yml",
          ".github/actions/zuuli-rust-cache/action.yml",
          "rust-toolchain.toml",
          "wallet/rust-toolchain.toml",
          "rs/rust-toolchain.toml",
          ".gitmodules",
          "z/zcash/librustzcash",
          "scripts/check-rust-toolchain.sh",
          "scripts/check-rust-clippy.sh",
          "scripts/check-rust-fmt.sh",
          "scripts/check-rust-deny.sh",
          "scripts/check-f2z-sdk-mobile.py",
          "scripts/check-tauri-plugin-permissions.mjs",
          "scripts/check-librustzcash-compat.mjs",
          "scripts/check-zuuli-android-gate.mjs",
          ".github/scripts/RemoveDistrustedRoots.java",
          "wallet/zuuli/src-tauri/gen/apple/project.yml",
          "wallet/plugins/tauri-plugin-notify/tests/check-mobile.py",
        ],
      },
      {
        name: "zuuli",
        probeRoot: "wallet",
        additionalProbePaths: [
          "wallet/nested/future/source.rs",
          "wallet/Cargo.toml",
          "wallet/nested/future/Cargo.toml",
          "docs/free2z/messaging/CLIENT-CONTRACT.md",
          "docs/free2z/messaging/WIRE.md",
          "z/openmls/openmls",
          "rs/crates/f2z-diagnostics/src/lib.rs",
          // The markdown-only guard must exclude prose and nothing else: source
          // under the same two prefixes still selects the full gate.
          "wallet/free2z/src/App.tsx",
          "wallet/e2e2z/src/App.tsx",
          // #949 carved the two delegated surfaces' frontend tests out of this
          // selector. wallet/zuuli's own tests are not carved out and must not
          // be: they run inside `zuuli / frontend`, which this output gates.
          "wallet/zuuli/tests/viewport.pw.ts",
          // Each surface's scripts/release-path.node-test.mjs reads its own
          // release workflow and runs inside the gate as part of that app's
          // `npm test`.
          ".github/workflows/e2e2z-release.yml",
          ".github/workflows/free2z-release.yml",
        ],
      },
      {
        name: "zuuallet_schema",
        probeRoot: "wallet/zuuallet/src-tauri",
      },
      // #915 put the two delegated surfaces' own suites inside the required
      // gate, as zuuli.yml's `surfaces` job. Its selector is a strict superset
      // of `zuuli`: everything that selects the full gate also changes what
      // free2z and e2e2z build against, and the frontend-test paths #949 carved
      // out of `zuuli` select it and nothing else.
      {
        name: "surfaces",
        probeRoot: "wallet",
        additionalProbePaths: [
          "wallet/free2z/src/App.tsx",
          "wallet/e2e2z/src/App.tsx",
          "z/openmls/openmls",
          "rs/crates/f2z-diagnostics/src/lib.rs",
          ".github/workflows/e2e2z-release.yml",
          ".github/workflows/free2z-release.yml",
        ],
      },
    ],
    // Paths whose whole point is that the outputs disagree: the #949 carve-out
    // exists precisely so a frontend test selects the surfaces suite that runs
    // it and not the ~40-minute native matrix that cannot see it. An entry here
    // must name every output, so widening the carve-out to swallow a path that
    // should still select ZUULI is red rather than merely different.
    mixedProbePaths: [
      ...["wallet/zuuli/src/App.tsx", "wallet/free2z/src/App.tsx",
        "wallet/e2e2z/src/App.tsx", "wallet/e2e2z/src/lib/ordinary.ts",
        "wallet/free2z/src/index.css"].map((file) => [file,
        { zuuli: "true", rust: "false", zuuallet_schema: "false", surfaces: "true" }]),

      // The Free2Z producer source is compiled by the content app as well as
      // the web dashboard. It selects surfaces without selecting native jobs.
      ...["src/client.ts", "src/panel.ts", "src/labels.ts", "src/nested/future.ts", "package.json"].map((file) => [
        `ts/free2z/producer/${file}`,
        { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "true" },
      ]),
      [
        "ts/free2z/producer/src/client.ts\0wallet/free2z/src/App.tsx",
        { zuuli: "true", rust: "false", zuuallet_schema: "false", surfaces: "true" },
      ],
      [
        "ts/free2z/producer/src/client.ts\0wallet/free2z/src-tauri/src/lib.rs",
        { zuuli: "true", rust: "true", zuuallet_schema: "true", surfaces: "true" },
      ],

      // The carve-out itself, at both depths a `*` that spans `/` reaches, and
      // for both surfaces.
      [
        "wallet/free2z/tests/search.pw.ts",
        { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "true" },
      ],
      [
        "wallet/free2z/tests/helpers/mock-capture.ts",
        { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "true" },
      ],
      [
        "wallet/e2e2z/tests/enrollment-gap.pw.ts",
        { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "true" },
      ],
      [
        "wallet/free2z/src/lib/markdown.test.ts",
        { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "true" },
      ],
      [
        "wallet/free2z/src/components/Article.test.tsx",
        { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "true" },
      ],
      [
        "wallet/e2e2z/src/lib/enrollment.test.ts",
        { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "true" },
      ],
      [
        "wallet/e2e2z/src/screens/Threads.test.tsx",
        { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "true" },
      ],
      // `zuuallet_schema` is "true" on the three `.rs` probes below because the
      // schema arm selects `wallet/*.rs` at any depth. That is pre-existing and
      // correct; it is stated here rather than asserted away.
      //
      // The trap. A Rust integration test lives under `src-tauri/tests/`
      // (wallet/free2z/src-tauri/tests/http_scope.rs, #942) and MUST run the
      // Rust jobs; a `wallet/<app>/*tests/*`-shaped carve-out would swallow it.
      // `wallet/<app>/src/*.test.ts` is the same trap one directory over:
      // `src-tauri` is not `src`, and a carve-out that treats it as one takes
      // the whole native matrix off a Rust source change.
      [
        "wallet/free2z/src-tauri/tests/http_scope.rs",
        { zuuli: "true", rust: "true", zuuallet_schema: "true", surfaces: "true" },
      ],
      [
        "wallet/e2e2z/src-tauri/tests/authority.rs",
        { zuuli: "true", rust: "true", zuuallet_schema: "true", surfaces: "true" },
      ],
      [
        "wallet/free2z/src-tauri/src/http.test.ts",
        { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" },
      ],
      // #1785: CI-policy inputs no Rust or native job reads. Each still runs
      // the frontend suites (zuuli/surfaces) but skips every macOS, Windows and
      // iOS job; their own checkers run unconditionally in `changes`/`gate`.
      ...["scripts/check-ci-trust.mjs", "scripts/ci-trust-bootstrap.mjs",
        "scripts/check-github-actions-pins.mjs",
        "scripts/check-zuuli-store-capture-image.mjs",
        ".github/containers/zuuli-store-capture/Dockerfile",
        "docs/zuuli/build/ZUULI-LINUX-BUILD-IMAGE.md",
        "docs/zuuli/build/ZUULI-STORE-CAPTURE-IMAGE.md",
        ".github/workflows/e2e2z-release.yml", ".github/workflows/free2z-release.yml",
        ".github/workflows/zuuli-store-capture-image.yml",
        ".github/workflows/zuuli-packaging.yml", ".github/workflows/zuuli-release.yml",
        ".github/workflows/zuuli-store-audit.yml", ".github/workflows/zuuli-store-publish.yml",
        ".github/workflows/zuuli-testflight-bootstrap.yml",
        ".github/workflows/zuuli-testflight-recovery.yml",
        ".github/workflows/cache-cleanup.yml"].map((file) => [file,
        { zuuli: "true", rust: "false", zuuallet_schema: "false", surfaces: "true" }]),
      // The carve-out is per-file: a policy file beside any real platform
      // input still selects the whole native matrix.
      [
        "scripts/check-ci-trust.mjs\0wallet/zuuli/src-tauri/src/lib.rs",
        { zuuli: "true", rust: "true", zuuallet_schema: "true", surfaces: "true" },
      ],
      [
        "scripts/check-github-actions-pins.mjs\0scripts/check-rust-clippy.sh",
        { zuuli: "true", rust: "true", zuuallet_schema: "true", surfaces: "true" },
      ],
      [
        ".github/workflows/zuuli-release.yml\0wallet/zuuli/src-tauri/tauri.conf.json",
        { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" },
      ],
      [
        ".github/workflows/zuuli-release.yml\0.github/workflows/zuuli.yml",
        { zuuli: "true", rust: "true", zuuallet_schema: "true", surfaces: "true" },
      ],
      // Exact paths, not prefixes: a sibling of an excused name selects nothing,
      // and the policy checkers the carve-out deliberately omits still select.
      [
        "scripts/check-ci-trust.mjs.orig",
        { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" },
      ],
      [
        "scripts/check-zuuli-android-gate.mjs",
        { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" },
      ],
      // A test *and* a source file in one commit still selects the full gate:
      // the guard is per-file, so the source file decides.
      [
        "wallet/free2z/tests/search.pw.ts\0wallet/free2z/src/App.tsx",
        { zuuli: "true", rust: "false", zuuallet_schema: "false", surfaces: "true" },
      ],
      [
        "wallet/free2z/tests/search.pw.ts\0wallet/free2z/src-tauri/src/lib.rs",
        { zuuli: "true", rust: "true", zuuallet_schema: "true", surfaces: "true" },
      ],
    ],
    excludedProbePaths: [
      // The shared producer exception must not select unrelated web inputs.
      "ts/free2z/producer-sibling.ts",
      "ts/free2z/producer-sibling/nested.ts",
      "ts/svelte/free2z/tests/browser/producer-v1.spec.ts",
      "wallet/README.md",
      "wallet/docs/free2z/app-suite/architecture.md",
      "rs/crates/f2z-relay/src/lib.rs",
      // Markdown under wallet/zuuli/ is prose about the app, not an input to
      // any job the gate awaits, and `wallet/zuuli/*` would otherwise select
      // the whole native matrix for a STATUS re-derivation. Probed at the root
      // and at depth because the guard is a glob whose `*` spans `/`.
      "wallet/zuuli/STATUS.md",
      "wallet/zuuli/CLAUDE.md",
      "wallet/zuuli/docs/e2ee/notes.md",
      // The same property for the two delegated surfaces of the three-app
      // split (#904/#906). `wallet/free2z/*` and `wallet/e2e2z/*` joined the
      // selector in #909 so the required gate covers them; without the guard a
      // README edit on either drags the whole native matrix in behind it.
      "wallet/free2z/README.md",
      "wallet/free2z/docs/notes.md",
      "wallet/e2e2z/README.md",
      "wallet/e2e2z/docs/notes.md",
    ],
    jobs: [
      [
        "rust_fmt",
        "Check formatting of every Rust crate under wallet/",
        "scripts/check-rust-fmt.sh --root wallet",
      ],
      [
        "rust_clippy",
        "Lint every Rust crate under wallet/ at -D warnings",
        "scripts/check-rust-clippy.sh --root wallet",
      ],
      [
        "rust_deny",
        "Check advisories, licences and sources",
        "scripts/check-rust-deny.sh --root wallet --config wallet/deny.toml",
      ],
    ],
  },
  {
    root: "rs",
    workflow: ".github/workflows/rs.yml",
    selectorStep: "Detect changes under rs/",
    selectorId: "filter",
    selectorOutput: "rs",
    selectorOutputs: [
      {
        name: "payment_hooks",
        probeRoot: "rs/zcash-payment-hooks",
        additionalProbePaths: [
          "rs/zcash-wallet-recovery/Cargo.toml",
          "rs/zcash-wallet-recovery/src/wallet_recovery.rs",
          "docs/zcash-payment-hooks/CONTRACT.md",
          "scripts/check-rust-deny.sh",
          "rs/deny.toml",
        ],
      },
      {
        name: "rs",
        probeRoot: "rs",
        additionalProbePaths: [
          "docs/free2z/sdk/spec/chat-api.md",
          "docs/free2z/sdk/RELEASES.md",
          "scripts/free2z/check-released-sdk-compat.sh",
          "scripts/free2z/released-sdk-register.mjs",
          "docs/free2z/messaging/KT.md",
          "docs/free2z/messaging/decisions/0013-key-transparency-log.md",
          "docs/free2z/messaging/evidence/akd-benchmark.json",
          "docs/free2z/messaging/evidence/akd-audit-scope.json",
          "scripts/free2z/check-akd-doc-evidence.mjs",
          "scripts/free2z/check-kt-sth-repeat-agreement.mjs",
          "scripts/check-crypto-kat-locks.mjs",
          "scripts/check-crypto-kats.sh",
          "scripts/check-crypto-kat-arm.mjs",
          "wallet/plugins/tauri-plugin-f2zmsg/Cargo.toml",
          "wallet/plugins/tauri-plugin-f2zmsg/Cargo.lock",
          "wallet/zuuli/src-tauri/Cargo.toml",
          "wallet/zuuli/src-tauri/Cargo.lock",
        ],
      },
    ],
    mixedProbePaths: [
      ["rs/zcash-payment-hooks/src/lib.rs", { rs: "false", payment_hooks: "true" }],
      ["rs/zcash-payment-hooks/tests/lifecycle.rs", { rs: "false", payment_hooks: "true" }],
      ["rs/zcash-wallet-recovery/src/wallet_recovery.rs", { rs: "false", payment_hooks: "true" }],
      ["docs/zcash-payment-hooks/CONTRACT.md", { rs: "false", payment_hooks: "true" }],
      ["rs/crates/f2z-sdk/src/lib.rs", { rs: "true", payment_hooks: "false" }],
      ["rs/zcash-payment-hooks/src/lib.rs\0rs/crates/f2z-sdk/src/lib.rs", { rs: "true", payment_hooks: "true" }],
    ],
    jobs: [
      [
        "rs_fmt",
        "Check every crate under rs/",
        "scripts/check-rust-fmt.sh --root rs",
      ],
      [
        "rs_clippy",
        "Lint every crate under rs/ at -D warnings",
        "scripts/check-rust-clippy.sh --root rs",
      ],
      [
        "rs_deny",
        "Enforce rs/deny.toml over every crate under rs/",
        "scripts/check-rust-deny.sh --root rs --config rs/deny.toml",
      ],
    ],
  },
];
// Every Cargo workspace scripts/check-rust-clippy.sh --root wallet discovers.
// Both wallet clippy jobs lint all of them into one shared CARGO_TARGET_DIR and
// must list every one in their rust-cache `workspaces`, so each manifest and
// lockfile reaches the cache key and each workspace's registry crates survive
// cleanup. walletClippyCacheCoverageFailures holds the list to the
// tree, so a new workspace cannot silently land outside the cache plan.
const CURRENT_WALLET_CLIPPY_WORKSPACES = [
  "wallet/e2e2z/src-tauri",
  "wallet/free2z/src-tauri",
  "wallet/plugins/tauri-plugin-f2z",
  "wallet/plugins/tauri-plugin-f2zmsg",
  "wallet/plugins/tauri-plugin-notify",
  "wallet/plugins/tauri-plugin-zcash",
  "wallet/zuuallet/src-tauri",
  "wallet/zuuli-transport",
  "wallet/zuuli/crypto-target-spike",
  "wallet/zuuli/src-tauri",
  "wallet/zuuli/wasm-spike",
];
// The shared target is cached as a plain directory (rust-cache's per-workspace
// target cleanup would strip every other workspace's dependencies from it),
// and only trusted main publishes: PR runs restore main's entry and never
// spend the repository's cache budget on per-PR copies.
const WALLET_CLIPPY_SHARED_TARGET_CACHE_LINES = [
  '          cache-targets: "false"',
  "          cache-directories: ${{ github.workspace }}/target",
  "          save-if: ${{ github.ref == 'refs/heads/main' }}",
];
const WALLET_CLIPPY_CACHE_JOBS = ["rust_clippy", "rust_native_clippy"];
const REQUIRED_NATIVE_CLIPPY_JOB_LINES = [
  "  rust_native_clippy:",
  "    name: Rust / native lints (${{ matrix.target_os }})",
  "    needs: changes",
  "    if: needs.changes.outputs.rust == 'true' || needs.changes.outputs.zuuallet_schema == 'true'",
  "    timeout-minutes: 90",
  "    strategy:",
  "      fail-fast: false",
  "      matrix:",
  "        include:",
  "          - os: macos-latest",
  "            target_os: macos",
  "          - os: windows-latest",
  "            target_os: windows",
  "    runs-on: ${{ matrix.os }}",
  "    env:",
  "      CARGO_TARGET_DIR: ${{ github.workspace }}/target",
  "    steps:",
  ...bootstrapStep.trimEnd().split("\n"),
  `      - uses: ${GATE_CHECKOUT_REFERENCE} # v7.0.1`,
  "      - name: Fetch librustzcash submodule",
  "        run: git submodule update --init z/zcash/librustzcash",
  "      - name: Resolve the pinned Rust toolchain",
  "        id: rust_toolchain",
  "        shell: bash",
  "        run: |",
  "          set -euo pipefail",
  "          version=$(scripts/check-rust-toolchain.sh --print-channel)",
  '          echo "version=$version" >> "$GITHUB_OUTPUT"',
  "      - uses: dtolnay/rust-toolchain@4360b52568e2003a75bf9bc1d59f33a8e3fc893c # stable",
  "        with:",
  "          toolchain: ${{ steps.rust_toolchain.outputs.version }}",
  "          components: clippy",
  "      - uses: Swatinem/rust-cache@d1527c8f67ef9af357290475d4af4b0fab8f12e0 # v2.9.3",
  "        id: clippy_cache",
  "        with:",
  "          workspaces: |",
  ...CURRENT_WALLET_CLIPPY_WORKSPACES.map((workspace) => `            ${workspace}`),
  "          key: zuuli-native-clippy-shared-target-${{ matrix.target_os }}",
  ...WALLET_CLIPPY_SHARED_TARGET_CACHE_LINES,
  "      - name: Prove native target selection and -D warnings",
  "        shell: bash",
  '        run: scripts/check-rust-clippy.sh --self-test "${{ matrix.target_os }}"',
  "      - name: Drop week-old artifacts before refreshing the main cache",
  "        if: github.ref == 'refs/heads/main' && steps.clippy_cache.outputs.cache-hit != 'true'",
  "        shell: bash",
  "        run: scripts/check-rust-clippy.sh --prune-target",
  "      - name: Lint every Rust crate under wallet/ at -D warnings",
  "        shell: bash",
  "        run: scripts/check-rust-clippy.sh --root wallet",
  "      - name: Report the shared clippy target footprint",
  "        shell: bash",
  '        run: scripts/check-rust-clippy.sh --report-target "${{ steps.clippy_cache.outputs.cache-hit }}"',
];
// The macOS/Windows job that *executes* the shared plugin's test suite. Held to
// its exact source for the same reason as the lint job beside it: this is the
// only required job that runs Win32 and Darwin code paths, so weakening the
// command, the matrix or the selector silently restores the #610 state where
// Windows execution could not fail a merge.
const REQUIRED_NATIVE_TESTS_JOB_LINES = [
  "  rust_native_tests:",
  "    name: Rust / native tests (${{ matrix.target_os }})",
  "    needs: changes",
  "    if: needs.changes.outputs.rust == 'true' || needs.changes.outputs.zuuallet_schema == 'true'",
  "    timeout-minutes: 90",
  "    strategy:",
  "      fail-fast: false",
  "      matrix:",
  "        include:",
  "          - os: macos-latest",
  "            target_os: macos",
  "          - os: windows-latest",
  "            target_os: windows",
  "    runs-on: ${{ matrix.os }}",
  "    steps:",
  ...bootstrapStep.trimEnd().split("\n"),
  `      - uses: ${GATE_CHECKOUT_REFERENCE} # v7.0.1`,
  "      - name: Fetch librustzcash submodule",
  "        run: git submodule update --init z/zcash/librustzcash",
  "      - name: Resolve the pinned Rust toolchain",
  "        id: rust_toolchain",
  "        shell: bash",
  "        run: |",
  "          set -euo pipefail",
  "          version=$(scripts/check-rust-toolchain.sh --print-channel)",
  '          echo "version=$version" >> "$GITHUB_OUTPUT"',
  "      - uses: dtolnay/rust-toolchain@4360b52568e2003a75bf9bc1d59f33a8e3fc893c # stable",
  "        with:",
  "          toolchain: ${{ steps.rust_toolchain.outputs.version }}",
  "      - uses: Swatinem/rust-cache@d1527c8f67ef9af357290475d4af4b0fab8f12e0 # v2.9.3",
  "        with:",
  "          workspaces: wallet/plugins/tauri-plugin-zcash",
  "          key: zuuli-native-tests-${{ matrix.target_os }}",
  "      - name: Test the shared plugin on the native host",
  "        shell: bash",
  "        run: >-",
  "          cargo test --locked",
  "          --all-targets",
  "          --features production-route-probe",
  "          --manifest-path wallet/plugins/tauri-plugin-zcash/Cargo.toml",
];
const REQUIRED_CRYPTO_KAT_ARM_JOB_LINES = [
  "  rs_crypto_kat_arm:",
  "    name: rs / crypto KATs (native ARM64)",
  "    needs: changes",
  "    if: needs.changes.outputs.rs == 'true'",
  "    runs-on: ubuntu-24.04-arm",
  "    timeout-minutes: 30",
  "    steps:",
  ...bootstrapStep.trimEnd().split("\n"),
  `      - uses: ${GATE_CHECKOUT_REFERENCE} # v7.0.1`,
  "      - name: Resolve the pinned Rust toolchain",
  "        id: rust_toolchain",
  "        shell: bash",
  "        run: |",
  "          set -euo pipefail",
  "          version=$(scripts/check-rust-toolchain.sh --print-channel)",
  '          echo "version=$version" >> "$GITHUB_OUTPUT"',
  "      - uses: dtolnay/rust-toolchain@4360b52568e2003a75bf9bc1d59f33a8e3fc893c # stable",
  "        with:",
  "          toolchain: ${{ steps.rust_toolchain.outputs.version }}",
  "      - uses: Swatinem/rust-cache@d1527c8f67ef9af357290475d4af4b0fab8f12e0 # v2.9.3",
  "        with:",
  "          workspaces: rs",
  "          key: rs-crypto-kat-arm64",
  "      - name: Prove native ARM64 and NEON backend selection",
  "        run: scripts/check-crypto-kats.sh --verify-aarch64-neon",
  "      - name: Test ARM backend evidence verifier controls",
  "        run: node scripts/check-crypto-kat-arm.mjs --self-test",
  "      - name: Prove the crypto KAT suite rejects a corrupted standard vector",
  "        run: scripts/check-crypto-kats.sh --self-test",
  "      - name: Run the permanent crypto known-answer suite on NEON",
  "        run: scripts/check-crypto-kats.sh --arm-native",
];
const REQUIRED_CRYPTO_TARGET_JOB_LINES = [
  "  rust_crypto_targets:",
  "    name: Rust / modern crypto targets (${{ matrix.family }})",
  "    needs: changes",
  "    if: needs.changes.outputs.rust == 'true'",
  "    timeout-minutes: 45",
  "    strategy:",
  "      fail-fast: false",
  "      matrix:",
  "        include:",
  "          - family: linux-android",
  "            os: ubuntu-24.04",
  "            targets: x86_64-unknown-linux-gnu,aarch64-linux-android,armv7-linux-androideabi,i686-linux-android,x86_64-linux-android",
  "          - family: apple",
  "            os: macos-26",
  "            targets: aarch64-apple-darwin,x86_64-apple-darwin,aarch64-apple-ios",
  "          - family: windows",
  "            os: windows-2025",
  "            targets: x86_64-pc-windows-msvc",
  "    runs-on: ${{ matrix.os }}",
  "    steps:",
  ...bootstrapStep.trimEnd().split("\n"),
  `      - uses: ${GATE_CHECKOUT_REFERENCE} # v7.0.1`,
  "      - name: Resolve the pinned Rust toolchain",
  "        id: rust_toolchain",
  "        shell: bash",
  "        run: |",
  "          set -euo pipefail",
  "          version=$(scripts/check-rust-toolchain.sh --print-channel)",
  '          echo "version=$version" >> "$GITHUB_OUTPUT"',
  "      - name: Install the pinned compiler and release targets",
  "        uses: dtolnay/rust-toolchain@4360b52568e2003a75bf9bc1d59f33a8e3fc893c # stable",
  "        with:",
  "          toolchain: ${{ steps.rust_toolchain.outputs.version }}",
  "          targets: ${{ matrix.targets }}",
  "      - name: Verify exact clean source identity",
  "        shell: bash",
  "        run: |",
  "          set -euo pipefail",
  '          test "$(git rev-parse HEAD)" = "$GITHUB_SHA"',
  '          test -z "$(git status --porcelain --untracked-files=all)"',
  "      - name: Build the representative crypto probe for every release target",
  "        shell: bash",
  "        run: |",
  "          set -euo pipefail",
  "          IFS=',' read -ra targets <<< '${{ matrix.targets }}'",
  '          for target in "${targets[@]}"; do',
  '            cargo build --locked --release --lib --target "$target" \\',
  "              --manifest-path wallet/zuuli/crypto-target-spike/Cargo.toml",
  "          done",
  "      - name: Execute the representative crypto probe on the hosted OS",
  "        shell: bash",
  "        run: cargo test --locked --manifest-path wallet/zuuli/crypto-target-spike/Cargo.toml -- --nocapture",
];
const REQUIRED_CRYPTO_PROBE_INPUTS = new Map([
  [
    "wallet/zuuli/crypto-target-spike/Cargo.toml",
    "341cd331a35d440ac495f42843a2712fdaf0df84a6f80920c30101c27e37688f",
  ],
  [
    "wallet/zuuli/crypto-target-spike/Cargo.lock",
    "3c9b189ee5fce254c239c751ae8f494fa11987080f21c213baa4e6ee863cb550",
  ],
  [
    "wallet/zuuli/crypto-target-spike/src/lib.rs",
    "6988d6425fc811739c8fd6f7f71f4f052585ed9d97ceaa80143b03b37f26bc66",
  ],
]);
const REQUIRED_NATIVE_CLIPPY_INPUTS = [
  "Cargo.toml",
  "Cargo.lock",
  ".cargo/config.toml",
  "clippy.toml",
  ".clippy.toml",
  "wallet/Cargo.toml",
  "wallet/Cargo.lock",
  "wallet/.cargo/config.toml",
  "wallet/clippy.toml",
  "wallet/.clippy.toml",
  "wallet/future-crate/src/lib.rs",
  "wallet/future-crate/Cargo.toml",
  "wallet/future-crate/Cargo.lock",
  "wallet/future-crate/.cargo/config.toml",
  "wallet/future-crate/clippy.toml",
  "wallet/future-crate/.clippy.toml",
];
function walletProjectBoundaryInputs(repoRoot) {
  const walletRoot = path.join(repoRoot, "wallet");
  const projects = fs
    .readdirSync(walletRoot, { withFileTypes: true })
    .sort((left, right) => left.name.localeCompare(right.name))
    .filter((entry) => {
      if (entry.isSymbolicLink()) {
        throw new Error(`wallet project population contains a symbolic link: wallet/${entry.name}`);
      }
      if (!entry.isDirectory()) return false;
      const projectRoot = path.join(walletRoot, entry.name);
      return (
        fs.existsSync(path.join(projectRoot, "package.json")) &&
        fs.statSync(path.join(projectRoot, "package.json")).isFile() &&
        fs.existsSync(path.join(projectRoot, "src")) &&
        fs.statSync(path.join(projectRoot, "src")).isDirectory()
      );
    })
    .map((entry) => `wallet/${entry.name}/*`);
  if (projects.length === 0) {
    throw new Error("wallet project population contains no package manifest with a src directory");
  }
  return ["wallet/package.json", "wallet/package-lock.json", ...projects];
}
const REQUIRED_FRONTEND_PACKAGE_SCRIPTS = new Map([
  [
    "test",
    "vitest run && node --test scripts/safe-area-contract.node-test.mjs scripts/android-device-catalog.node-test.mjs scripts/media-permission-manifests.node-test.mjs scripts/android-release-artifact.node-test.mjs scripts/aab-payload-digest.node-test.mjs scripts/auth-session-boundary.node-test.mjs scripts/mermaid-security.node-test.mjs scripts/send-review-boundary.node-test.mjs scripts/mobile-webview-authority.node-test.mjs scripts/surface-capability-authority.node-test.mjs scripts/seed-capture-boundary.node-test.mjs scripts/ui-copy-truncation.node-test.mjs scripts/csp-policy.node-test.mjs scripts/fixture-privacy.node-test.mjs scripts/apple-credential-boundary.node-test.mjs scripts/macos-keychain-entitlements.node-test.mjs scripts/artifact-sbom.node-test.mjs scripts/macho-cargo-runtime.node-test.mjs scripts/release-tag-identity.node-test.mjs scripts/status-freshness.node-test.mjs scripts/production-read-smoke.node-test.mjs scripts/wasm-boundary.node-test.mjs scripts/messaging-contract.node-test.mjs scripts/rtl-source-policy.node-test.mjs scripts/app-link-association.node-test.mjs && node scripts/app-link-association.mjs && node scripts/surface-capability-authority.mjs && node scripts/apple-credential-boundary.mjs && node scripts/macos-keychain-entitlements.mjs && node scripts/rtl-source-policy.mjs && node scripts/check-mermaid-security.mjs && node scripts/csp-policy.mjs --self-test && playwright test",
  ],
  [
    "build",
    "npm run wasm:build && tsc -p tsconfig.build.json && vite build && npm run wasm:verify-dist",
  ],
  ["typecheck", "tsc --noEmit -p tsconfig.build.json"],
  ["typecheck:tests", "tsc --noEmit"],
  [
    "test:seed-capture",
    "vitest run src/lib/wallet/sensitive-seed.test.ts src/lib/wallet/sensitive-entry.test.ts src/lib/wallet/sensitive-entry-bridges.test.ts src/lib/wallet/sensitive-entry-hooks.test.tsx src/lib/wallet/zuuallet-created-seed.test.ts src/features/wallet/Onboarding.sensitive-entry.test.tsx && npm --prefix ../zuuallet run test:sensitive-entry && node --test scripts/seed-capture-boundary.node-test.mjs && node scripts/seed-capture-boundary.mjs",
  ],
]);
const REQUIRED_CLASSIC_PACKAGE_SCRIPTS = new Map([
  [
    "test:sensitive-entry",
    "vitest run src/pages/sensitive-entry-routes.test.tsx src/lib/sensitive-seed-session.test.ts src/lib/sensitive-entry-bridge.test.ts src/lib/sensitive-entry-hook.test.tsx",
  ],
]);
const REQUIRED_CLASSIC_FRONTEND_AUDIT_STEP = [
  "      - name: Audit dependencies (high and critical)",
  "        working-directory: wallet/zuuallet",
  "        run: |",
  "          for attempt in 1 2 3; do",
  "            node \"$GITHUB_WORKSPACE/scripts/npm-audit-allowlist.mjs\" && exit 0",
  '            [ "$attempt" -eq 3 ] && exit 1',
  "            sleep $((attempt * 5))",
  "          done",
].join("\n");
const REQUIRED_PROTECTED_ZUUALLET_AUDIT_STEP = [
  "      - name: Audit Zuuallet dependencies (high and critical)",
  "        run: |",
  "          for attempt in 1 2 3; do",
  '            node "$GITHUB_WORKSPACE/scripts/npm-audit-allowlist.mjs" ../zuuallet && exit 0',
  '            [ "$attempt" -eq 3 ] && exit 1',
  "            sleep $((attempt * 5))",
  "          done",
].join("\n");
const REQUIRED_FRONTEND_BUILD_TSCONFIG = Object.freeze({
  extends: "./tsconfig.json",
  exclude: Object.freeze(["src/**/*.test.ts", "src/**/*.test.tsx"]),
});
/// The condition both frontend jobs run under.
///
/// `surfaces` is a strict superset of `zuuli`, so the second disjunct is what
/// decides; the first is retained so that a future edit which breaks the
/// superset invariant cannot silently stop running the wallet's own frontend
/// suite on a wallet source change. #949 carved frontend test paths out of
/// `zuuli` to skip the ~40-minute native matrix, and these two jobs are exactly
/// the ones such a change must still run: `frontend` owns the cross-application
/// boundary verdicts, `surfaces` executes the tests that changed.
const REQUIRED_SURFACE_SELECTOR_CONDITION =
  "needs.changes.outputs.zuuli == 'true' || needs.changes.outputs.surfaces == 'true'";
/// The complete execution program of the gated surfaces suite (#915).
///
/// Pinned line-for-line like the frontend job below, because this is the job
/// that makes ~900 free2z vitest cases, both Playwright suites and
/// wallet/e2e2z/tests/enrollment-gap.pw.ts able to fail a merge. A step deleted
/// or made conditional here is a merge that stops being blocked by them, which
/// looks exactly like the advisory situation #915 closed.
const REQUIRED_SURFACES_JOB_LINES = [
  "  surfaces:",
  "    name: zuuli / surfaces (${{ matrix.app }})",
  "    needs: changes",
  `    if: ${REQUIRED_SURFACE_SELECTOR_CONDITION}`,
  "    runs-on: ubuntu-24.04",
  "    timeout-minutes: 25",
  "    strategy:",
  "      fail-fast: false",
  "      matrix:",
  "        app: [free2z, e2e2z]",
  "    defaults:",
  "      run:",
  "        working-directory: wallet/${{ matrix.app }}",
  "    steps:",
  ...bootstrapStep.trimEnd().split("\n"),
  `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1`,
  "      - uses: actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce # v7.2.0",
  "        with:",
  "          node-version: '24.22.2'",
  "          cache: npm",
  "          cache-dependency-path: wallet/${{ matrix.app }}/package-lock.json",
  "      - name: Install locked dependencies",
  "        run: npm ci",
  "      - name: Audit dependencies (high and critical)",
  "        run: |",
  "          for attempt in 1 2 3; do",
  "            node \"$GITHUB_WORKSPACE/scripts/npm-audit-allowlist.mjs\" && exit 0",
  '            [ "$attempt" -eq 3 ] && exit 1',
  "            sleep $((attempt * 5))",
  "          done",
  "      - name: Typecheck",
  "        run: |",
  "          npm run typecheck",
  "          npm run typecheck:tests",
  "      - name: Verify the browser-test browser",
  "        run: google-chrome --version",
  "      - name: Test owned frontend modules",
  "        run: npm test",
  "      - name: Build production frontend",
  "        run: npm run build",
];
const REQUIRED_FRONTEND_JOB_LINES = [
  "  frontend:",
  "    name: zuuli / frontend",
  "    needs: changes",
  `    if: ${REQUIRED_SURFACE_SELECTOR_CONDITION}`,
  "    runs-on: ubuntu-24.04",
  "    timeout-minutes: 35",
  "    defaults:",
  "      run:",
  "        working-directory: wallet/zuuli",
  "    steps:",
  ...bootstrapStep.trimEnd().split("\n"),
  `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1`,
  "      - uses: actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce # v7.2.0",
  "        with:",
  "          node-version: '24.22.2'",
  "          cache: npm",
  "          cache-dependency-path: |",
  "            wallet/zuuli/package-lock.json",
  "            wallet/zuuallet/package-lock.json",
  "            wallet/free2z/package-lock.json",
  "      - name: Resolve the pinned frontend Rust toolchain",
  "        id: frontend_rust_toolchain",
  "        run: |",
  "          set -euo pipefail",
  "          version=$(../../scripts/check-rust-toolchain.sh --print-channel)",
  '          echo "version=$version" >> "$GITHUB_OUTPUT"',
  "      - name: Install the pinned Rust/WASM compiler",
  "        uses: dtolnay/rust-toolchain@4360b52568e2003a75bf9bc1d59f33a8e3fc893c # stable",
  "        with:",
  "          toolchain: ${{ steps.frontend_rust_toolchain.outputs.version }}",
  "          targets: wasm32-unknown-unknown",
  "      - name: Install locked dependencies",
  "        run: |",
  "          npm ci",
  "          npm ci --prefix ../zuuallet",
  // wallet/free2z ships a real `vite.config.ts` as of the content extraction
  // (#904 phase 1), so `project-boundary.mjs` — run two steps below — builds
  // its production Rollup graph inside the constrained audit sandbox. That
  // needs this project's own node_modules; without them the audit reports a
  // configuration failure and the gate goes red for a missing install rather
  // than for a boundary violation.
  "          npm ci --prefix ../free2z",
  ...REQUIRED_PROTECTED_ZUUALLET_AUDIT_STEP.split("\n"),
  "      - name: Verify release cache security policy",
  "        run: |",
  "          node scripts/verify-ci-cache-policy.mjs --self-test",
  "          node scripts/verify-ci-cache-policy.mjs",
  "      - name: Verify generated app and store icons",
  "        run: npm run icons:check",
  "      - name: Fetch the recorded vault capture source",
  "        run: |",
  "          set -euo pipefail",
  "          sha=$(node --input-type=module -e 'import { readFile } from \"node:fs/promises\"; const config = JSON.parse(await readFile(\"store/capture.json\", \"utf8\")); if (!/^[0-9a-f]{40}$/.test(config.sourceSha)) throw new Error(\"capture sourceSha is not a commit\"); process.stdout.write(config.sourceSha);')",
  "          if git cat-file -e \"${sha}^{commit}\" 2>/dev/null; then",
  "            exit 0",
  "          fi",
  "          git fetch --no-tags origin \"$sha\"",
  "          git cat-file -e \"${sha}^{commit}\"",
  "      - name: Test store listing contract and read-only audit",
  "        run: npm run test:store-listing",
  "      - name: Validate canonical store manifest and media",
  "        run: npm run store:validate",
  "      - name: Test App Store Connect state machine",
  "        run: npm run test:asc-testflight",
  "      - name: Test audit allowlist wrapper",
  '        run: node --test "$GITHUB_WORKSPACE/scripts/npm-audit-allowlist.node-test.mjs"',
  "      - name: Audit dependencies (high and critical)",
  "        run: |",
  "          for attempt in 1 2 3; do",
  "            node \"$GITHUB_WORKSPACE/scripts/npm-audit-allowlist.mjs\" && exit 0",
  '            [ "$attempt" -eq 3 ] && exit 1',
  "            sleep $((attempt * 5))",
  "          done",
  "      - name: Typecheck",
  "        run: |",
  "          npm run typecheck",
  "          npm run typecheck:tests",
  "      - name: Verify wallet project boundaries",
  "        run: |",
  "          node --test scripts/project-boundary.node-test.mjs",
  "          node scripts/project-boundary.mjs",
  "      - name: Verify RTL source policy",
  "        run: |",
  "          node --test scripts/rtl-source-policy.node-test.mjs",
  "          node scripts/rtl-source-policy.mjs",
  "      - name: Verify Android self-permission checker",
  "        run: node --test scripts/android-self-permission.node-test.mjs",
  "      - name: Verify the viewport-test browser",
  "        run: google-chrome --version",
  "      - name: Test frontend contracts",
  "        run: |",
  "          npm run test",
  "          npm --prefix ../zuuallet run test:sensitive-entry",
  "      - name: Build production frontend",
  "        run: npm run build",
  "      - name: Verify store screenshots match the current render",
  "        run: node scripts/store-render-equivalence.mjs",
];
// Environment inheritance can alter Bash and Node before an exact `run:` block
// begins. Required jobs therefore accept only these reviewed data inputs; every
// other workflow/job/step environment entry fails closed.
const REQUIRED_WORKFLOW_ENVIRONMENT = new Map([
  ["NODE_OPTIONS", "--use-openssl-ca"],
  ["CARGO_TERM_COLOR", "always"],
  ["RUST_BACKTRACE", "1"],
]);
const REQUIRED_JOB_ENVIRONMENTS = new Map([
  [
    "zuuallet_schema",
    new Map([["CARGO_TARGET_DIR", "${{ github.workspace }}/target"]]),
  ],
  [
    "rust_clippy",
    new Map([["CARGO_TARGET_DIR", "${{ github.workspace }}/target"]]),
  ],
  [
    "rust_native_clippy",
    new Map([["CARGO_TARGET_DIR", "${{ github.workspace }}/target"]]),
  ],
]);
const REQUIRED_JOB_DEFAULT_WORKING_DIRECTORIES = new Map([
  ["frontend", "wallet/zuuli"],
  ["surfaces", "wallet/${{ matrix.app }}"],
]);
const REQUIRED_STEP_ENVIRONMENTS = new Map([
  [
    "rs_test\0Mutation-test AKD documentation evidence",
    new Map([["GITHUB_TOKEN", "${{ github.token }}"]]),
  ],
  [
    "rs_test\0Verify AKD documentation against locked executable evidence",
    new Map([["GITHUB_TOKEN", "${{ github.token }}"]]),
  ],
  [
    "changes\0Detect release-impacting ZUULI changes",
    new Map([
      [
        "BASE_SHA",
        "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}",
      ],
    ]),
  ],
  [
    "rust_app\0Build ZUULI Tauri backend",
    new Map([
      [
        "TAURI_SCHEMA_GENERATION_NONCE",
        "${{ github.run_id }}-${{ github.run_attempt }}",
      ],
      [
        "TAURI_PERMISSION_GENERATION_NONCE",
        "${{ github.run_id }}-${{ github.run_attempt }}",
      ],
    ]),
  ],
  [
    "zuuallet_schema\0Regenerate Zuuallet permissions and target schema",
    new Map([
      [
        "TAURI_SCHEMA_GENERATION_NONCE",
        "${{ github.run_id }}-${{ github.run_attempt }}",
      ],
      [
        "TAURI_PERMISSION_GENERATION_NONCE",
        "${{ github.run_id }}-${{ github.run_attempt }}",
      ],
    ]),
  ],
  [
    // The messaging plugin's `build.rs` watches the nonce, so a restored Cargo
    // cache cannot turn its permission-drift assertion into a no-op. The relay
    // path binds the real-daemon regression to the binary built in the prior
    // step rather than permitting a PATH substitution. There is no schema
    // nonce: this plugin has no consuming app in the tree yet.
    "rust_msg_plugin\0Build and test the messaging plugin",
    new Map([
      [
        "F2Z_RELAY_BIN",
        "${{ github.workspace }}/rs/target/debug/f2z-relay",
      ],
      [
        "TAURI_PERMISSION_GENERATION_NONCE",
        "${{ github.run_id }}-${{ github.run_attempt }}",
      ],
    ]),
  ],
  [
    "gate\0Verify required jobs succeeded or legitimately skipped",
    new Map([
      ["POLICY_OUTCOME", "${{ steps.policy.outcome }}"],
      ["REQUIRED_JOBS_JSON", "${{ toJSON(needs) }}"],
    ]),
  ],
  [
    // The Kotlin jar cache is a second rust-cache in this job. Its Cargo home
    // must stay off the plugin registry that the earlier step restores.
    "rust_android_32\0Restore pinned Kotlin compiler jars",
    new Map([["CARGO_HOME", "${{ runner.temp }}/kotlin-jvm-cargo-home"]]),
  ],
]);
const REQUIRED_STEP_WORKING_DIRECTORIES = new Map([
  ["rust_clippy\0Verify pinned Linux build image", "/"],
  ["rust_plugin\0Verify pinned Linux build image", "/"],
  ["rust_app\0Verify pinned Linux build image", "/"],
  ["zuuallet_schema\0Verify pinned Linux build image", "/"],
  ["rust_msg_plugin\0Verify pinned Linux build image", "/"],
]);

// Required-gate policy deliberately accepts a small, canonical YAML subset.
// Alternate keys, inline job maps, aliases, and decorators fail closed instead
// of giving a second spelling to controls this checker must recognize.

function yamlFilesBelow(directory) {
  if (!fs.existsSync(directory)) return [];

  const files = [];
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    const candidate = path.join(directory, entry.name);
    if (entry.isDirectory()) {
      files.push(...yamlFilesBelow(candidate));
    } else if (/\.ya?ml$/i.test(entry.name)) {
      files.push(candidate);
    }
  }
  return files;
}

function usesFromLine(line) {
  // Keep the policy deliberately smaller than a YAML parser: GitHub's usual
  // block-mapping form is supported below, while alternate key spellings and
  // inline collections that could hide `uses` fail closed. This also covers
  // valid constructs such as `steps: [{ uses: ... }]` and nested flow jobs.
  let keySearchLine = line;
  keySearchLine = keySearchLine.replace(
    /"(?:\\.|[^"])*"|'(?:''|[^'])*'/g,
    (quoted) => {
      let decoded;
      if (quoted[0] === '"') {
        try {
          decoded = JSON.parse(quoted);
        } catch {
          return quoted;
        }
      } else {
        decoded = quoted.slice(1, -1).replaceAll("''", "'");
      }
      // Preserve a decoded `uses` key for policy detection, but mask every
      // other quoted scalar so text such as "documentation uses: ..." cannot
      // be mistaken for a workflow key.
      return decoded === "uses" ? "uses" : '""';
    },
  );
  keySearchLine = keySearchLine.replace(/^\s*#.*$|\s+#.*$/, "");

  // Explicit keys and continued quoted keys can construct the literal key
  // `uses` across multiple source lines. The checker intentionally supports a
  // constrained, reviewable YAML spelling instead of trying to reimplement a
  // complete YAML resolver.
  if (/^\s*(?:-\s*)?\?\s*/.test(keySearchLine)) {
    return {
      error:
        "explicit YAML mapping keys are unsupported; put `uses:` on its own line",
    };
  }
  if (/^\s*(?:-\s*)?"(?:\\.|[^"])*\\\s*$/.test(line)) {
    return {
      error:
        "continued quoted YAML scalars are unsupported because they can construct `uses`",
    };
  }
  if (/[\[,{]\s*(?:"(?:\\.|[^"])*"|'(?:''|[^'])*')\s*:/.test(keySearchLine)) {
    return {
      error:
        "quoted keys in inline YAML mappings are unsupported because they can encode `uses`",
    };
  }

  const match = line.match(/^\s*(?:-\s*)?uses\s*:\s*(.*?)\s*$/);
  let scalar;
  if (match) {
    scalar = match[1];
  } else {
    const quotedKey = line.match(
      /^\s*(?:-\s*)?((?:"(?:\\.|[^"])*")|(?:'(?:''|[^'])*'))\s*:\s*(.*?)\s*$/,
    );
    if (quotedKey) {
      let key;
      if (quotedKey[1][0] === '"') {
        try {
          key = JSON.parse(quotedKey[1]);
        } catch {
          return { error: "quoted YAML mapping key cannot be decoded safely" };
        }
      } else {
        key = quotedKey[1].slice(1, -1).replaceAll("''", "'");
      }
      if (key !== "uses") return null;
      scalar = quotedKey[2];
    }
  }

  if (!match && scalar === undefined) {
    if (
      /(?:^|[\s[,{?])\*[^\s:[\]{},]+\s*:/.test(keySearchLine) ||
      /^\s*(?:-\s*)?\?\s*\*[^\s:[\]{},]+\s*$/.test(keySearchLine)
    ) {
      return {
        error:
          "YAML aliases are unsupported as mapping keys because they can resolve to `uses`",
      };
    }
    if (
      /\buses\s*:/.test(keySearchLine) ||
      /^\s*(?:-\s*)?\??\s*(?:(?:&|!)[^\s]+\s+)*uses\s*$/.test(keySearchLine)
    ) {
      return {
        error:
          "decorated, inline, or explicit `uses` mappings are unsupported; put `uses:` on its own line",
      };
    }
    return null;
  }

  if (!scalar) return { error: "empty `uses:` value" };

  if (scalar[0] === '"' || scalar[0] === "'") {
    const quote = scalar[0];
    const closing = scalar.indexOf(quote, 1);
    if (closing < 0) return { error: "unterminated quoted `uses:` value" };

    const trailing = scalar.slice(closing + 1).trim();
    if (trailing && !trailing.startsWith("#")) {
      return { error: "unexpected content after quoted `uses:` value" };
    }
    return {
      provenance: trailing.startsWith("#") ? trailing.slice(1).trim() : "",
      ref: scalar.slice(1, closing),
    };
  }

  const comment = scalar.search(/\s+#/);
  const ref = (comment < 0 ? scalar : scalar.slice(0, comment)).trim();
  const provenance =
    comment < 0 ? "" : scalar.slice(comment).replace(/^\s+#/, "").trim();
  return ref ? { provenance, ref } : { error: "empty `uses:` value" };
}

function shellCasePatternMatches(pattern, value) {
  const regex = pattern
    .replace(/[.+^${}()|[\]\\]/g, "\\$&")
    .replaceAll("*", ".*")
    .replaceAll("?", ".");
  return new RegExp(`^${regex}$`).test(value);
}

function stripYamlComment(line) {
  let singleQuoted = false;
  let doubleQuoted = false;
  let escaped = false;

  for (let index = 0; index < line.length; index += 1) {
    const character = line[index];
    if (doubleQuoted) {
      if (escaped) {
        escaped = false;
      } else if (character === "\\") {
        escaped = true;
      } else if (character === '"') {
        doubleQuoted = false;
      }
      continue;
    }
    if (singleQuoted) {
      if (character === "'" && line[index + 1] === "'") {
        index += 1;
      } else if (character === "'") {
        singleQuoted = false;
      }
      continue;
    }
    if (character === '"') {
      doubleQuoted = true;
    } else if (character === "'") {
      singleQuoted = true;
    } else if (
      character === "#" &&
      (index === 0 || /\s/.test(line[index - 1]))
    ) {
      return line.slice(0, index).trimEnd();
    }
  }
  return line.trimEnd();
}

function workflowLine(line) {
  const withoutComment = stripYamlComment(line);
  if (!withoutComment.trim()) return null;

  const prefix = withoutComment.match(/^[ \t]*/)?.[0] ?? "";
  if (prefix.includes("\t")) {
    return { error: "tabs are unsupported in YAML indentation" };
  }
  return {
    indent: prefix.length,
    text: withoutComment.slice(prefix.length),
  };
}

// Source-wide label literals include runs-on scalars, label arrays, matrix
// dimensions/include rows and expression fallbacks, including new workflows.
// Match complete runner-label tokens, not paths such as ubuntu-ci-packages.sh
// or cache keys such as ubuntu-24.04-gtk. Comments are documentation, not policy.
// This is an OS/architecture policy, not a promise of immutable VM contents.
function ubuntuRunnerLabelFailures(relativeFile, lines) {
  const supported = new Set(["ubuntu-24.04", "ubuntu-24.04-arm"]);
  const failures = [];
  for (const [index, line] of lines.entries()) {
    const labels = stripYamlComment(line).matchAll(
      /(?<![\w.-])ubuntu-(?:latest(?:-arm)?|slim|\d{2}\.\d{2}(?:-arm)?)(?![\w.-])/g,
    );
    for (const [label] of labels) {
      if (!supported.has(label)) {
        failures.push(
          `${relativeFile}:${index + 1}: Ubuntu runner label ${label} is not reviewed; use ubuntu-24.04 (x64) or ubuntu-24.04-arm (ARM64); see docs/ci/ubuntu-runner-policy.md`,
        );
      }
    }
  }
  return failures;
}

function decodeRestrictedYamlScalar(raw, kind) {
  const scalar = raw.trim();
  if (!scalar) return { error: `empty ${kind}` };

  if (scalar[0] === '"') {
    try {
      const decoded = JSON.parse(scalar);
      if (typeof decoded !== "string") throw new Error("not a string");
      return { value: decoded };
    } catch {
      return {
        error: `${kind} uses unsupported double-quoted YAML escaping`,
      };
    }
  }
  if (scalar[0] === "'") {
    if (scalar.at(-1) !== "'" || scalar.length < 2) {
      return { error: `unterminated single-quoted ${kind}` };
    }
    return { value: scalar.slice(1, -1).replaceAll("''", "'") };
  }
  if (!/^[A-Za-z_][A-Za-z0-9_-]*$/.test(scalar)) {
    return {
      error: `${kind} must use a plain or quoted scalar without YAML decorators`,
    };
  }
  return { value: scalar };
}

function mappingEntry(source, kind) {
  const match = source.match(
    /^((?:"(?:\\.|[^"\\])*")|(?:'(?:''|[^'])*')|(?:[A-Za-z_][A-Za-z0-9_-]*)|<<)\s*:\s*(.*)$/,
  );
  if (!match) {
    return {
      error: `${kind} must use an undecorated block mapping key`,
    };
  }
  if (match[1] === "<<") {
    return {
      error: `${kind} cannot use YAML merge keys or aliases`,
    };
  }
  const decoded = decodeRestrictedYamlScalar(match[1], `${kind} key`);
  if (decoded.error) return decoded;
  return { key: decoded.value, value: match[2].trim() };
}

function defaultRunExecutionFailures(
  relativeFile,
  lines,
  property,
  end,
  owner,
  expectedWorkingDirectory,
) {
  const failures = [];
  if (property.value) {
    failures.push(
      `${relativeFile}:${property.index + 1}: ${owner} defaults must use a canonical block mapping`,
    );
    return failures;
  }

  let run = null;
  for (let index = property.index + 1; index < end; index += 1) {
    const line = workflowLine(lines[index]);
    if (!line) continue;
    if (line.error) {
      failures.push(`${relativeFile}:${index + 1}: ${line.error}`);
      continue;
    }
    if (line.indent <= property.indent) break;
    if (line.indent !== property.indent + 2) continue;
    const entry = mappingEntry(line.text, `${owner} defaults property`);
    if (entry.error || entry.key !== "run" || run) {
      failures.push(
        `${relativeFile}:${index + 1}: ${owner} defaults may contain exactly one canonical run mapping`,
      );
      continue;
    }
    run = {
      index,
      indent: line.indent,
      value: entry.value,
    };
  }

  if (!run || run.value) {
    failures.push(
      `${relativeFile}:${property.index + 1}: ${owner} defaults.run must use a canonical block mapping`,
    );
    return failures;
  }

  const runProperties = new Map();
  for (let index = run.index + 1; index < end; index += 1) {
    const line = workflowLine(lines[index]);
    if (!line) continue;
    if (line.error) {
      failures.push(`${relativeFile}:${index + 1}: ${line.error}`);
      continue;
    }
    if (line.indent <= run.indent) break;
    if (line.indent !== run.indent + 2) {
      failures.push(
        `${relativeFile}:${index + 1}: ${owner} defaults.run must use canonical indentation`,
      );
      continue;
    }
    const entry = mappingEntry(line.text, `${owner} defaults.run property`);
    if (
      entry.error ||
      !["shell", "working-directory"].includes(entry.key) ||
      runProperties.has(entry.key)
    ) {
      failures.push(
        `${relativeFile}:${index + 1}: ${owner} defaults.run contains an unsupported or duplicate property`,
      );
      continue;
    }
    runProperties.set(entry.key, { index, value: entry.value });
  }

  const shell = runProperties.get("shell");
  if (shell && shell.value !== "bash") {
    failures.push(
      `${relativeFile}:${shell.index + 1}: ${owner} defaults.run.shell must be exactly bash`,
    );
  }
  const workingDirectory = runProperties.get("working-directory");
  if ((workingDirectory?.value ?? undefined) !== expectedWorkingDirectory) {
    failures.push(
      `${relativeFile}:${(workingDirectory?.index ?? property.index) + 1}: ${owner} defaults.run.working-directory differs from its exact reviewed value`,
    );
  }
  return failures;
}

function parseGateNeeds(lines, needsIndex, needsIndent) {
  const source = workflowLine(lines[needsIndex]);
  const entry = mappingEntry(source.text, "gate needs");
  const raw = entry.value;
  const values = [];

  if (raw) {
    let scalars;
    if (raw.startsWith("[") && raw.endsWith("]")) {
      const inside = raw.slice(1, -1).trim();
      scalars = inside ? inside.split(",") : [];
    } else {
      scalars = [raw];
    }
    for (const scalar of scalars) {
      const decoded = decodeRestrictedYamlScalar(scalar, "gate dependency");
      if (decoded.error) return { error: decoded.error };
      values.push(decoded.value);
    }
  } else {
    let itemIndent = null;
    for (let index = needsIndex + 1; index < lines.length; index += 1) {
      const line = workflowLine(lines[index]);
      if (!line) continue;
      if (line.error) return { error: line.error };
      if (line.indent <= needsIndent) break;
      if (itemIndent === null) itemIndent = line.indent;
      if (line.indent !== itemIndent || !line.text.startsWith("- ")) {
        return {
          error: "gate needs must be a scalar list without YAML decorators",
        };
      }
      const decoded = decodeRestrictedYamlScalar(
        line.text.slice(2),
        "gate dependency",
      );
      if (decoded.error) return { error: decoded.error };
      values.push(decoded.value);
    }
  }

  if (!values.length) return { error: "gate needs must not be empty" };
  if (new Set(values).size !== values.length) {
    return { error: "gate needs contains duplicate dependencies" };
  }
  return { values };
}

function blockScalarCommands(lines, property, end) {
  if (property.value && !/^[|>][+-]?[1-9]?$/.test(property.value)) {
    return [property.value];
  }
  const commands = [];
  for (let index = property.index + 1; index < end; index += 1) {
    const line = workflowLine(lines[index]);
    if (!line) continue;
    if (line.error || line.indent <= property.indent) break;
    if (!line.text.trimStart().startsWith("#")) commands.push(line.text.trim());
  }
  return commands;
}

function policyJobSteps(relativeFile, lines, job, failures, label) {
  const stepsProperty = job.properties.get("steps");
  if (!stepsProperty || stepsProperty.value) {
    failures.push(
      `${relativeFile}:${job.start + 1}: ${label} steps must use a block sequence`,
    );
    return [];
  }

  const firstStepLine = lines
    .slice(stepsProperty.index + 1, job.end)
    .map((line, offset) => ({
      index: stepsProperty.index + 1 + offset,
      line: workflowLine(line),
    }))
    .find(({ line }) => line && !line.error);
  if (
    !firstStepLine ||
    firstStepLine.line.indent !== 6 ||
    !firstStepLine.line.text.startsWith("- ")
  ) {
    failures.push(
      `${relativeFile}:${stepsProperty.index + 1}: ${label} steps must begin with a canonical block-sequence entry`,
    );
    return [];
  }

  const steps = [];
  for (let index = stepsProperty.index + 1; index < job.end; index += 1) {
    const line = workflowLine(lines[index]);
    if (!line || line.error || line.indent !== 6) continue;
    if (!line.text.startsWith("- ")) {
      failures.push(
        `${relativeFile}:${index + 1}: ${label} steps must use canonical block-sequence entries`,
      );
      continue;
    }
    const entry = mappingEntry(line.text.slice(2), `${label} step`);
    if (entry.error) {
      failures.push(`${relativeFile}:${index + 1}: ${entry.error}`);
      continue;
    }
    const step = { start: index, properties: new Map() };
    step.properties.set(entry.key, {
      index,
      indent: 6,
      value: entry.value,
    });
    steps.push(step);
  }

  for (const [position, step] of steps.entries()) {
    step.end = steps[position + 1]?.start ?? job.end;
    for (let index = step.start + 1; index < step.end; index += 1) {
      const line = workflowLine(lines[index]);
      if (!line || line.error || line.indent !== 8) continue;
      const entry = mappingEntry(line.text, `${label} step property`);
      if (entry.error) {
        failures.push(`${relativeFile}:${index + 1}: ${entry.error}`);
        continue;
      }
      if (step.properties.has(entry.key)) {
        failures.push(
          `${relativeFile}:${index + 1}: duplicate ${entry.key} property on ${label} step`,
        );
        continue;
      }
      step.properties.set(entry.key, {
        index,
        indent: 8,
        value: entry.value,
      });
    }
  }
  return steps;
}

function requiredContainerInjectionFailures(relativeFile, lines, job) {
  const failures = [];
  const container = job.properties.get("container");
  if (!container) return failures;
  if (container.value) {
    failures.push(
      `${relativeFile}:${container.index + 1}: required job ${job.id} container must use a canonical block mapping`,
    );
    return failures;
  }

  for (let index = container.index + 1; index < job.end; index += 1) {
    const line = workflowLine(lines[index]);
    if (!line) continue;
    if (line.error) {
      failures.push(`${relativeFile}:${index + 1}: ${line.error}`);
      continue;
    }
    if (line.indent <= container.indent) break;
    if (line.indent !== container.indent + 2) continue;
    const entry = mappingEntry(
      line.text,
      `required job ${job.id} container property`,
    );
    if (entry.error) {
      failures.push(`${relativeFile}:${index + 1}: ${entry.error}`);
    } else if (["env", "options"].includes(entry.key)) {
      failures.push(
        `${relativeFile}:${index + 1}: required job ${job.id} container cannot inject environment or runtime options`,
      );
    }
  }
  return failures;
}

function requiredJobExecutionFailures(relativeFile, lines, job) {
  const failures = [];
  const requiredMainWorkflow =
    relativeFile.split(path.sep).join("/") === REQUIRED_WORKFLOW_PATH;
  const defaults = job.properties.get("defaults");
  const expectedDefaultWorkingDirectory = requiredMainWorkflow
    ? REQUIRED_JOB_DEFAULT_WORKING_DIRECTORIES.get(job.id)
    : undefined;
  if (defaults) {
    failures.push(
      ...defaultRunExecutionFailures(
        relativeFile,
        lines,
        defaults,
        job.end,
        `required job ${job.id}`,
        expectedDefaultWorkingDirectory,
      ),
    );
  } else if (expectedDefaultWorkingDirectory !== undefined) {
    failures.push(
      `${relativeFile}:${job.start + 1}: required job ${job.id} defaults.run.working-directory differs from its exact reviewed value`,
    );
  }
  const jobEnvironment = job.properties.get("env");
  const expectedJobEnvironment = requiredMainWorkflow
    ? (REQUIRED_JOB_ENVIRONMENTS.get(job.id) ?? new Map())
    : new Map();
  if (jobEnvironment) {
    const actual = environmentMap(
      relativeFile,
      lines,
      jobEnvironment,
      job.end,
      failures,
      `required job ${job.id}`,
    );
    failures.push(
      ...exactEnvironmentFailures(
        relativeFile,
        jobEnvironment.index,
        actual,
        expectedJobEnvironment,
        `required job ${job.id}`,
      ),
    );
  } else if (expectedJobEnvironment.size) {
    failures.push(
      `${relativeFile}:${job.start + 1}: required job ${job.id} environment differs from its exact reviewed allowlist`,
    );
  }
  failures.push(
    ...requiredContainerInjectionFailures(relativeFile, lines, job),
  );

  if (!job.properties.has("steps")) return failures;
  const steps = policyJobSteps(
    relativeFile,
    lines,
    job,
    failures,
    `required job ${job.id}`,
  );
  if (!steps.length || exactStepSource(lines, steps[0]) !== bootstrapStep.trimEnd() ||
      steps.filter(step => step.properties.get("name")?.value === "Select verified CI trust before clients").length !== 1) {
    failures.push(`${relativeFile}:${job.start + 1}: required job must begin with exactly one immutable CI trust bootstrap`);
  }
  for (const step of steps) {
    const shell = step.properties.get("shell");
    if (shell && shell.value !== "bash") {
      failures.push(
        `${relativeFile}:${shell.index + 1}: required job ${job.id} step shell must be exactly bash`,
      );
    }
    const stepEnvironmentProperty = step.properties.get("env");
    const stepName = step.properties.get("name")?.value ?? "";
    const stepScope = `${job.id}\0${stepName}`;
    const expectedStepEnvironment = stepName === "Select verified CI trust before clients"
      ? new Map([["CI_TRUST_CONTAINER", "${{ job.container.id != '' && '1' || '0' }}"]])
      : requiredMainWorkflow
      ? (REQUIRED_STEP_ENVIRONMENTS.get(stepScope) ?? new Map())
      : new Map();
    if (stepEnvironmentProperty) {
      const actual = environmentMap(
        relativeFile,
        lines,
        stepEnvironmentProperty,
        step.end,
        failures,
        `required job ${job.id} step`,
      );
      failures.push(
        ...exactEnvironmentFailures(
          relativeFile,
          stepEnvironmentProperty.index,
          actual,
          expectedStepEnvironment,
          `required job ${job.id} step ${stepName || "<unnamed>"}`,
        ),
      );
    } else if (expectedStepEnvironment.size) {
      failures.push(
        `${relativeFile}:${step.start + 1}: required job ${job.id} step ${stepName || "<unnamed>"} environment differs from its exact reviewed allowlist`,
      );
    }
    const workingDirectory = step.properties.get("working-directory");
    const expectedWorkingDirectory = stepName === "Select verified CI trust before clients"
      ? "${{ runner.temp }}"
      : requiredMainWorkflow
      ? REQUIRED_STEP_WORKING_DIRECTORIES.get(stepScope)
      : undefined;
    if ((workingDirectory?.value ?? undefined) !== expectedWorkingDirectory) {
      failures.push(
        `${relativeFile}:${(workingDirectory?.index ?? step.start) + 1}: required job ${job.id} step ${stepName || "<unnamed>"} working-directory differs from its exact reviewed value`,
      );
    }
  }
  return failures;
}

function environmentMap(relativeFile, lines, property, end, failures, owner) {
  const environment = new Map();
  if (property.value) {
    failures.push(
      `${relativeFile}:${property.index + 1}: ${owner} environment must use a canonical block mapping`,
    );
    return environment;
  }

  for (let index = property.index + 1; index < end; index += 1) {
    const line = workflowLine(lines[index]);
    if (!line) continue;
    if (line.error) {
      failures.push(`${relativeFile}:${index + 1}: ${line.error}`);
      continue;
    }
    if (line.indent <= property.indent) break;
    if (line.indent !== property.indent + 2) {
      failures.push(
        `${relativeFile}:${index + 1}: ${owner} environment must use canonical indentation`,
      );
      continue;
    }
    const entry = mappingEntry(line.text, `${owner} environment`);
    if (entry.error) {
      failures.push(`${relativeFile}:${index + 1}: ${entry.error}`);
      continue;
    }
    if (environment.has(entry.key)) {
      failures.push(
        `${relativeFile}:${index + 1}: duplicate ${owner} environment key ${entry.key}`,
      );
    } else {
      environment.set(entry.key, entry.value);
    }
  }
  return environment;
}

function stepEnvironment(relativeFile, lines, step, failures) {
  const property = step.properties.get("env");
  if (!property) return new Map();
  return environmentMap(
    relativeFile,
    lines,
    property,
    step.end,
    failures,
    "gate verdict",
  );
}

function exactEnvironmentFailures(
  relativeFile,
  location,
  actual,
  expected,
  owner,
) {
  const failures = [];
  if (
    actual.size !== expected.size ||
    [...expected].some(([key, value]) => actual.get(key) !== value)
  ) {
    failures.push(
      `${relativeFile}:${location + 1}: ${owner} environment differs from its exact reviewed allowlist`,
    );
  }
  return failures;
}

function hasExactKeys(map, keys) {
  return map.size === keys.length && keys.every((key) => map.has(key));
}

function requiredGateControlFailures(relativeFile, lines, gate) {
  const failures = [];
  const steps = policyJobSteps(relativeFile, lines, gate, failures, "gate");
  if (steps.length !== 4 || exactStepSource(lines, steps[0]) !== bootstrapStep.trimEnd()) {
    failures.push(
      `${relativeFile}:${gate.start + 1}: gate must contain exactly immutable bootstrap, checkout, policy recheck, and enforcing verdict steps`,
    );
    return failures;
  }

  const [, checkout, policy, verdict] = steps;
  if (
    !hasExactKeys(checkout.properties, ["uses"]) ||
    checkout.properties.get("uses")?.value !== GATE_CHECKOUT_REFERENCE
  ) {
    failures.push(
      `${relativeFile}:${checkout.start + 1}: gate checkout must be exact, current-source, and unconditional`,
    );
  }

  const policyCommands = blockScalarCommands(
    lines,
    policy.properties.get("run") ?? {
      index: policy.start,
      indent: 8,
      value: "",
    },
    policy.end,
  );
  if (
    !hasExactKeys(policy.properties, ["name", "id", "run"]) ||
    policy.properties.get("name")?.value !==
      "Recheck immutable actions and fail-closed required jobs" ||
    policy.properties.get("id")?.value !== "policy" ||
    policy.properties.get("run")?.value !== "|" ||
    policyCommands.length !== 6 ||
    policyCommands[0] !== GATE_POLICY_SELF_TEST_COMMAND ||
    policyCommands[1] !== GATE_POLICY_COMMAND ||
    policyCommands[2] !== CI_TRUST_SELF_TEST_COMMAND ||
    policyCommands[3] !== CI_TRUST_COMMAND ||
    policyCommands[4] !== WORKFLOW_GATES_SELF_TEST_COMMAND ||
    policyCommands[5] !== WORKFLOW_GATES_COMMAND
  ) {
    failures.push(
      `${relativeFile}:${policy.start + 1}: gate policy recheck must be exact, unconditional, and non-soft-failing`,
    );
  }

  const verdictEnvironment = stepEnvironment(
    relativeFile,
    lines,
    verdict,
    failures,
  );
  const verdictCommands = blockScalarCommands(
    lines,
    verdict.properties.get("run") ?? {
      index: verdict.start,
      indent: 8,
      value: "",
    },
    verdict.end,
  );
  if (
    !hasExactKeys(verdict.properties, ["name", "env", "run"]) ||
    verdict.properties.get("name")?.value !==
      "Verify required jobs succeeded or legitimately skipped" ||
    verdict.properties.get("run")?.value !== "|" ||
    !hasExactKeys(verdictEnvironment, [
      "POLICY_OUTCOME",
      "REQUIRED_JOBS_JSON",
    ]) ||
    verdictEnvironment.get("POLICY_OUTCOME") !==
      "${{ steps.policy.outcome }}" ||
    verdictEnvironment.get("REQUIRED_JOBS_JSON") !== "${{ toJSON(needs) }}" ||
    verdictCommands.length !== 2 ||
    verdictCommands[0] !== GATE_POLICY_COMMAND ||
    verdictCommands[1] !== GATE_VERDICT_COMMAND
  ) {
    failures.push(
      `${relativeFile}:${verdict.start + 1}: gate verdict must unconditionally recheck policy and enforce the complete needs context`,
    );
  }
  return failures;
}

function requiredChangesControlFailures(relativeFile, lines, changes) {
  const failures = [];
  const steps = policyJobSteps(
    relativeFile,
    lines,
    changes,
    failures,
    "changes",
  );
  const policySteps = steps.filter(
    (step) =>
      step.properties.get("name")?.value ===
      "Verify immutable actions and fail-closed required jobs",
  );
  if (policySteps.length !== 1) {
    failures.push(
      `${relativeFile}:${changes.start + 1}: changes must contain exactly one immutable-actions policy step`,
    );
    return failures;
  }

  const [policy] = policySteps;
  const commands = blockScalarCommands(
    lines,
    policy.properties.get("run") ?? {
      index: policy.start,
      indent: 8,
      value: "",
    },
    policy.end,
  );
  if (
    !hasExactKeys(policy.properties, ["name", "run"]) ||
    policy.properties.get("run")?.value !== "|" ||
    commands.length !== 10 ||
    commands[0] !== GATE_POLICY_SELF_TEST_COMMAND ||
    commands[1] !== GATE_POLICY_COMMAND ||
    commands[2] !== CI_TRUST_SELF_TEST_COMMAND ||
    commands[3] !== CI_TRUST_COMMAND ||
    commands[4] !== WORKFLOW_GATES_SELF_TEST_COMMAND ||
    commands[5] !== WORKFLOW_GATES_COMMAND ||
    commands[6] !== LIBRUSTZCASH_POLICY_SELF_TEST_COMMAND ||
    commands[7] !== LIBRUSTZCASH_POLICY_COMMAND ||
    commands[8] !== POW_POLICY_SELF_TEST_COMMAND ||
    commands[9] !== POW_POLICY_COMMAND
  ) {
    failures.push(
      `${relativeFile}:${policy.start + 1}: changes policy step must exactly self-test and enforce the current-source policy`,
    );
  }

  const sdkSteps = steps.filter(
    (step) =>
      step.properties.get("name")?.value ===
      "Verify wallet Android compile SDK inventory",
  );
  const sdk = sdkSteps[0];
  const checkout = steps.find(
    (step) => step.properties.get("uses")?.value === GATE_CHECKOUT_REFERENCE,
  );
  const selector = steps.find(
    (step) =>
      step.properties.get("name")?.value ===
      "Detect release-impacting ZUULI changes",
  );
  if (
    sdkSteps.length !== 1 ||
    !checkout ||
    !selector ||
    sdk.start <= checkout.start ||
    sdk.start >= selector.start ||
    exactStepSource(lines, sdk) !==
      [
        "      - name: Verify wallet Android compile SDK inventory",
        "        run: |",
        "          node scripts/check-wallet-android-sdk.mjs --self-test",
        "          node scripts/check-wallet-android-sdk.mjs",
      ].join("\n")
  ) {
    failures.push(
      `${relativeFile}: changes must run the exact Android SDK inventory after checkout and before selection`,
    );
  }

  const wasmPolicySteps = steps.filter(
    (step) =>
      step.properties.get("name")?.value ===
      "Verify the required Rust/WASM build boundary",
  );
  if (wasmPolicySteps.length !== 1) {
    failures.push(
      `${relativeFile}:${changes.start + 1}: changes must contain exactly one Rust/WASM boundary policy step`,
    );
    return failures;
  }
  const [wasmPolicy] = wasmPolicySteps;
  const wasmCommands = blockScalarCommands(
    lines,
    wasmPolicy.properties.get("run") ?? {
      index: wasmPolicy.start,
      indent: 8,
      value: "",
    },
    wasmPolicy.end,
  );
  if (
    !hasExactKeys(wasmPolicy.properties, ["name", "run"]) ||
    wasmPolicy.properties.get("run")?.value !== "|" ||
    wasmCommands.length !== 2 ||
    wasmCommands[0] !== WASM_POLICY_SELF_TEST_COMMAND ||
    wasmCommands[1] !== WASM_POLICY_COMMAND
  ) {
    failures.push(
      `${relativeFile}:${wasmPolicy.start + 1}: changes WASM policy step must exactly self-test and enforce the current-source boundary`,
    );
  }
  return failures;
}

function exactStepSource(lines, step) {
  const source = lines.slice(step.start, step.end);
  while (
    source.length > 1 &&
    (!source.at(-1).trim() || source.at(-1).trimStart().startsWith("#"))
  ) {
    source.pop();
  }
  return source.join("\n").trimEnd();
}

function requiredProtectedPullRequestTriggerFailures(relativeFile, lines) {
  const failures = [];
  const onEntries = [];
  for (const [index, rawLine] of lines.entries()) {
    const line = workflowLine(rawLine);
    if (!line || line.error || line.indent !== 0 || line.text === "---") {
      continue;
    }
    const entry = mappingEntry(line.text, "top-level workflow property");
    if (!entry.error && entry.key === "on") {
      onEntries.push({ index, value: entry.value });
    }
  }
  if (onEntries.length !== 1 || onEntries[0].value) {
    failures.push(
      `${relativeFile}: protected Zuuallet audit requires exactly one block-mapped workflow trigger`,
    );
    return failures;
  }

  const onEntry = onEntries[0];
  let onEnd = lines.length;
  for (let index = onEntry.index + 1; index < lines.length; index += 1) {
    const line = workflowLine(lines[index]);
    if (line && !line.error && line.indent === 0) {
      onEnd = index;
      break;
    }
  }

  const pullRequests = [];
  for (let index = onEntry.index + 1; index < onEnd; index += 1) {
    const line = workflowLine(lines[index]);
    if (!line || line.error || line.indent !== 2) continue;
    const entry = mappingEntry(line.text, "workflow trigger");
    if (!entry.error && entry.key === "pull_request") {
      pullRequests.push({ index, indent: line.indent, value: entry.value });
    }
  }
  const pullRequest = pullRequests[0];
  if (pullRequests.length !== 1 || pullRequest.value) {
    failures.push(
      `${relativeFile}:${onEntry.index + 1}: protected Zuuallet audit requires exactly one unfiltered pull_request trigger`,
    );
    return failures;
  }
  for (let index = pullRequest.index + 1; index < onEnd; index += 1) {
    const line = workflowLine(lines[index]);
    if (!line) continue;
    if (line.error) {
      failures.push(`${relativeFile}:${index + 1}: ${line.error}`);
      continue;
    }
    if (line.indent <= pullRequest.indent) break;
    failures.push(
      `${relativeFile}:${pullRequest.index + 1}: protected Zuuallet audit pull_request trigger must remain unfiltered`,
    );
    break;
  }
  return failures;
}

function requiredClassicFrontendAuditFailures(relativeFile, lines) {
  const failures = [];
  // The classic workflow predates the ZUULI gate's workflow-wide environment
  // contract. Reuse its strict structural parser without imposing that
  // unrelated policy here; the audit step below is the owned surface.
  const frontend = policyWorkflowJobs(relativeFile, lines, []).get(
    "frontend",
  );
  if (!frontend) {
    failures.push(
      `${relativeFile}: required workflow must contain the frontend job`,
    );
    return failures;
  }

  const steps = policyJobSteps(
    relativeFile,
    lines,
    frontend,
    failures,
    "Zuuallet frontend",
  );
  const auditSteps = steps.filter(
    (step) =>
      step.properties.get("name")?.value ===
      "Audit dependencies (high and critical)",
  );
  const auditStep = auditSteps[0];
  if (
    auditSteps.length !== 1 ||
    exactStepSource(lines, auditStep) !== REQUIRED_CLASSIC_FRONTEND_AUDIT_STEP
  ) {
    failures.push(
      `${relativeFile}:${frontend.start + 1}: Zuuallet frontend audit step must exactly enforce the reviewed working directory, high threshold, and bounded retry contract`,
    );
    return failures;
  }

  const auditIndex = steps.indexOf(auditStep);
  if (
    steps[auditIndex - 1]?.properties.get("name")?.value !==
      "Install dependencies" ||
    steps[auditIndex + 1]?.properties.get("name")?.value !==
      "Typecheck + build (tsc && vite build)"
  ) {
    failures.push(
      `${relativeFile}:${auditStep.start + 1}: Zuuallet frontend audit step must run directly after dependency installation and before typecheck/build`,
    );
  }
  return failures;
}

/// The gated surfaces suite must exist, be selected by the surface condition,
/// and match its reviewed program exactly.
///
/// A missing job is its own failure rather than a silent pass: #915's whole
/// defect was a suite that ran somewhere no required check could see, and
/// deleting this job would restore that state while every other rule here still
/// reported green.
function requiredSurfacesControlFailures(relativeFile, lines, surfaces) {
  if (!surfaces) {
    return [
      `${relativeFile}: required workflow must contain the surfaces job that gates the delegated surfaces' own suites`,
    ];
  }
  const failures = [];
  const actual = lines
    .slice(surfaces.start, surfaces.end)
    .filter((line) => line.trim() && !line.trimStart().startsWith("#"))
    .map((line) => line.trimEnd());
  if (JSON.stringify(actual) !== JSON.stringify(REQUIRED_SURFACES_JOB_LINES)) {
    failures.push(
      `${relativeFile}:${surfaces.start + 1}: surfaces must match the complete exact current-source execution program`,
    );
  }
  if (
    surfaces.properties.get("if")?.value !== REQUIRED_SURFACE_SELECTOR_CONDITION
  ) {
    failures.push(
      `${relativeFile}:${surfaces.start + 1}: surfaces must run exactly when the fail-closed surface selector is true`,
    );
  }
  if (surfaces.properties.has("continue-on-error")) {
    failures.push(
      `${relativeFile}:${surfaces.start + 1}: surfaces cannot soft-fail`,
    );
  }
  return failures;
}

function requiredFrontendWasmControlFailures(relativeFile, lines, frontend) {
  const failures = [];
  const actualFrontendJobLines = lines
    .slice(frontend.start, frontend.end)
    .filter((line) => line.trim() && !line.trimStart().startsWith("#"))
    .map((line) => line.trimEnd());
  if (
    JSON.stringify(actualFrontendJobLines) !==
    JSON.stringify(REQUIRED_FRONTEND_JOB_LINES)
  ) {
    failures.push(
      `${relativeFile}:${frontend.start + 1}: frontend must match the complete exact current-source execution program`,
    );
  }
  if (
    frontend.properties.get("if")?.value !== REQUIRED_SURFACE_SELECTOR_CONDITION
  ) {
    failures.push(
      `${relativeFile}:${frontend.start + 1}: frontend must run exactly when the fail-closed surface selector is true`,
    );
  }
  const steps = policyJobSteps(
    relativeFile,
    lines,
    frontend,
    failures,
    "frontend",
  );
  const exactNamedStep = (name, expected, message) => {
    const matches = steps.filter(
      (step) => step.properties.get("name")?.value === name,
    );
    if (
      matches.length !== 1 ||
      exactStepSource(lines, matches[0]) !== expected
    ) {
      failures.push(`${relativeFile}:${frontend.start + 1}: ${message}`);
    }
  };

  const checkouts = steps.filter(
    (step) =>
      step.properties.get("uses")?.value === FRONTEND_CHECKOUT_REFERENCE,
  );
  if (
    checkouts.length !== 1 ||
    exactStepSource(lines, checkouts[0]) !==
      `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1`
  ) {
    failures.push(
      `${relativeFile}:${frontend.start + 1}: frontend must have one exact current-source checkout without a ref override`,
    );
  }

  exactNamedStep(
    "Resolve the pinned frontend Rust toolchain",
    [
      "      - name: Resolve the pinned frontend Rust toolchain",
      "        id: frontend_rust_toolchain",
      "        run: |",
      "          set -euo pipefail",
      "          version=$(../../scripts/check-rust-toolchain.sh --print-channel)",
      '          echo "version=$version" >> "$GITHUB_OUTPUT"',
    ].join("\n"),
    "frontend Rust resolution must be exact, source-derived, unconditional, and non-decorative",
  );
  exactNamedStep(
    "Install the pinned Rust/WASM compiler",
    [
      "      - name: Install the pinned Rust/WASM compiler",
      "        uses: dtolnay/rust-toolchain@4360b52568e2003a75bf9bc1d59f33a8e3fc893c # stable",
      "        with:",
      "          toolchain: ${{ steps.frontend_rust_toolchain.outputs.version }}",
      "          targets: wasm32-unknown-unknown",
    ].join("\n"),
    "frontend Rust/WASM installation must be exact, pinned, unconditional, and non-decorative",
  );
  exactNamedStep(
    "Audit Zuuallet dependencies (high and critical)",
    REQUIRED_PROTECTED_ZUUALLET_AUDIT_STEP,
    "protected Zuuallet audit must be exact, unconditional, high-threshold, and non-soft-failing",
  );
  const installIndex = steps.findIndex(
    (step) =>
      step.properties.get("name")?.value === "Install locked dependencies",
  );
  const protectedAuditIndex = steps.findIndex(
    (step) =>
      step.properties.get("name")?.value ===
      "Audit Zuuallet dependencies (high and critical)",
  );
  if (protectedAuditIndex !== installIndex + 1) {
    failures.push(
      `${relativeFile}:${frontend.start + 1}: protected Zuuallet audit must run directly after its clean locked install`,
    );
  }
  exactNamedStep(
    "Verify wallet project boundaries",
    [
      "      - name: Verify wallet project boundaries",
      "        run: |",
      "          node --test scripts/project-boundary.node-test.mjs",
      "          node scripts/project-boundary.mjs",
    ].join("\n"),
    "wallet project boundary must be self-tested and enforced exactly",
  );
  exactNamedStep(
    "Verify RTL source policy",
    [
      "      - name: Verify RTL source policy",
      "        run: |",
      "          node --test scripts/rtl-source-policy.node-test.mjs",
      "          node scripts/rtl-source-policy.mjs",
    ].join("\n"),
    "RTL source policy must be self-tested and enforced exactly",
  );
  exactNamedStep(
    "Verify Android self-permission checker",
    [
      "      - name: Verify Android self-permission checker",
      "        run: node --test scripts/android-self-permission.node-test.mjs",
    ].join("\n"),
    "Android self-permission checker must be self-tested exactly",
  );
  exactNamedStep(
    "Test frontend contracts",
    [
      "      - name: Test frontend contracts",
      "        run: |",
      "          npm run test",
      "          npm --prefix ../zuuallet run test:sensitive-entry",
    ].join("\n"),
    "frontend tests must invoke the exact package contract unconditionally",
  );
  exactNamedStep(
    "Build production frontend",
    [
      "      - name: Build production frontend",
      "        run: npm run build",
    ].join("\n"),
    "frontend production build must invoke the exact package contract unconditionally",
  );
  return failures;
}

function requiredWasmSelectorFailures(repoRoot, relativeFile, lines, changes) {
  const failures = [];
  const steps = policyJobSteps(
    relativeFile,
    lines,
    changes,
    failures,
    "changes",
  );
  const detectors = steps.filter(
    (step) =>
      step.properties.get("name")?.value ===
      "Detect release-impacting ZUULI changes",
  );
  if (detectors.length !== 1) {
    failures.push(
      `${relativeFile}:${changes.start + 1}: the ZUULI selector step is missing`,
    );
    return failures;
  }
  const source = exactStepSource(lines, detectors[0]);
  const zuuliPatternSets = source
    .split("\n")
    .map((line) => line.split("#", 1)[0].trim())
    .filter((line) => line.endsWith(")"))
    .map((line) => new Set(line.slice(0, -1).split("|")))
    .filter((patterns) => patterns.has("wallet/zuuli/*"));
  if (zuuliPatternSets.length !== 1) {
    failures.push(
      `${relativeFile}:${detectors[0].start + 1}: ZUULI selector must contain one active wallet/zuuli/* case pattern`,
    );
    return failures;
  }
  const [zuuliPatterns] = zuuliPatternSets;
  for (const pattern of [
    "rust-toolchain.toml",
    "wallet/rust-toolchain.toml",
    "scripts/check-rust-toolchain.sh",
    "scripts/check-github-actions-pins.mjs",
    "scripts/check-librustzcash-compat.mjs",
    ".github/workflows/zuuli.yml",
  ]) {
    if (!zuuliPatterns.has(pattern)) {
      failures.push(
        `${relativeFile}:${detectors[0].start + 1}: ZUULI selector must cover ${pattern}`,
      );
    }
  }
  const allZuuliPatterns = new Set(
    source
      .split("\n")
      .map((line) => line.split("#", 1)[0].trim())
      .filter((line) => line.endsWith(")"))
      .flatMap((line) => line.slice(0, -1).split("|")),
  );
  if (!allZuuliPatterns.has("wallet/zuuallet/*")) {
    failures.push(
      `${relativeFile}:${detectors[0].start + 1}: protected Zuuallet audit selector must contain one active wallet/zuuallet/* case pattern covering package.json and package-lock.json`,
    );
  }
  for (const input of walletProjectBoundaryInputs(repoRoot)) {
    if (!allZuuliPatterns.has(input)) {
      failures.push(
        `${relativeFile}:${detectors[0].start + 1}: ZUULI selector must run the project boundary for ${input}`,
      );
    }
  }
  const schemaPatternSets = source
    .split("\n")
    .map((line) => line.split("#", 1)[0].trim())
    .filter((line) => line.endsWith(")"))
    .map((line) => new Set(line.slice(0, -1).split("|")))
    .filter((patterns) => patterns.has("wallet/zuuallet/src-tauri/*"));
  if (
    schemaPatternSets.length !== 1 ||
    !schemaPatternSets[0].has("scripts/check-librustzcash-compat.mjs")
  ) {
    failures.push(
      `${relativeFile}:${detectors[0].start + 1}: Zuuallet schema selector must cover scripts/check-librustzcash-compat.mjs`,
    );
  }
  return failures;
}

function policyWorkflowJobs(relativeFile, lines, failures) {
  const topLevel = [];
  const workflowDefaults = [];
  const workflowEnvironments = [];

  for (const [index, rawLine] of lines.entries()) {
    const line = workflowLine(rawLine);
    if (!line) continue;
    if (line.error) {
      failures.push(`${relativeFile}:${index + 1}: ${line.error}`);
      continue;
    }
    if (line.indent !== 0 || line.text === "---") continue;
    const entry = mappingEntry(line.text, "top-level workflow property");
    if (entry.error) {
      failures.push(`${relativeFile}:${index + 1}: ${entry.error}`);
    } else if (entry.key === "jobs") {
      topLevel.push({ index, value: entry.value });
    } else if (entry.key === "defaults") {
      workflowDefaults.push({ index, indent: 0, value: entry.value });
    } else if (entry.key === "env") {
      workflowEnvironments.push({ index, indent: 0, value: entry.value });
    }
  }

  if (workflowDefaults.length > 1) {
    failures.push(`${relativeFile}: required workflow cannot repeat defaults`);
  }
  for (const defaults of workflowDefaults) {
    failures.push(
      ...defaultRunExecutionFailures(
        relativeFile,
        lines,
        defaults,
        lines.length,
        "required workflow",
        undefined,
      ),
    );
  }
  if (workflowEnvironments.length > 1) {
    failures.push(`${relativeFile}: required workflow cannot repeat env`);
  }
  const normalizedRelativeFile = relativeFile.split(path.sep).join("/");
  const expectedWorkflowEnvironment = [
    REQUIRED_WORKFLOW_PATH,
    ".github/workflows/rs.yml",
  ].includes(normalizedRelativeFile)
    ? REQUIRED_WORKFLOW_ENVIRONMENT
    : new Map();
  for (const environment of workflowEnvironments) {
    const actual = environmentMap(
      relativeFile,
      lines,
      environment,
      lines.length,
      failures,
      "required workflow",
    );
    failures.push(
      ...exactEnvironmentFailures(
        relativeFile,
        environment.index,
        actual,
        expectedWorkflowEnvironment,
        "required workflow",
      ),
    );
  }
  if (!workflowEnvironments.length && expectedWorkflowEnvironment.size) {
    failures.push(
      `${relativeFile}: required workflow environment differs from its exact reviewed allowlist`,
    );
  }

  if (!topLevel.length) {
    failures.push(
      `${relativeFile}: required workflow must contain a jobs block mapping`,
    );
    return new Map();
  }
  if (topLevel.length !== 1) {
    failures.push(
      `${relativeFile}: workflow must contain exactly one jobs mapping`,
    );
    return new Map();
  }
  const jobsEntry = topLevel[0];
  if (jobsEntry.value) {
    failures.push(
      `${relativeFile}:${jobsEntry.index + 1}: jobs must use a block mapping so required-gate policy can inspect it`,
    );
    return new Map();
  }

  let jobsEnd = lines.length;
  for (let index = jobsEntry.index + 1; index < lines.length; index += 1) {
    const line = workflowLine(lines[index]);
    if (!line) continue;
    if (line.error) continue;
    if (line.indent === 0) {
      jobsEnd = index;
      break;
    }
  }

  const firstJobLine = lines
    .slice(jobsEntry.index + 1, jobsEnd)
    .map((line) => workflowLine(line))
    .find((line) => line && !line.error);
  if (!firstJobLine || firstJobLine.indent !== 2) {
    failures.push(
      `${relativeFile}:${jobsEntry.index + 1}: jobs must use canonical two-space block indentation`,
    );
  }

  const jobs = new Map();
  for (let index = jobsEntry.index + 1; index < jobsEnd; index += 1) {
    const line = workflowLine(lines[index]);
    if (!line || line.error || line.indent !== 2) continue;
    const entry = mappingEntry(line.text, "job definition");
    if (entry.error) {
      failures.push(`${relativeFile}:${index + 1}: ${entry.error}`);
      continue;
    }
    if (entry.value) {
      failures.push(
        `${relativeFile}:${index + 1}: job ${entry.key} must use a block mapping; ` +
          "inline maps, aliases, and decorated job values are unsupported",
      );
      continue;
    }
    if (jobs.has(entry.key)) {
      failures.push(
        `${relativeFile}:${index + 1}: duplicate job definition: ${entry.key}`,
      );
      continue;
    }
    jobs.set(entry.key, { id: entry.key, start: index, properties: new Map() });
  }

  const orderedJobs = [...jobs.values()].sort(
    (left, right) => left.start - right.start,
  );
  for (const [position, job] of orderedJobs.entries()) {
    job.end = orderedJobs[position + 1]?.start ?? jobsEnd;
    const firstProperty = lines
      .slice(job.start + 1, job.end)
      .map((line) => workflowLine(line))
      .find((line) => line && !line.error);
    if (!firstProperty || firstProperty.indent !== 4) {
      failures.push(
        `${relativeFile}:${job.start + 1}: job ${job.id} must use canonical four-space property indentation`,
      );
    }
    for (let index = job.start + 1; index < job.end; index += 1) {
      const line = workflowLine(lines[index]);
      if (!line || line.error || line.indent !== 4) continue;
      const entry = mappingEntry(line.text, `job ${job.id} property`);
      if (entry.error) {
        failures.push(`${relativeFile}:${index + 1}: ${entry.error}`);
        continue;
      }
      if (job.properties.has(entry.key)) {
        failures.push(
          `${relativeFile}:${index + 1}: duplicate ${entry.key} property on job ${job.id}`,
        );
        continue;
      }
      job.properties.set(entry.key, {
        index,
        indent: 4,
        value: entry.value,
      });
    }
  }

  return jobs;
}

// Read one canonical block mapping below a job property. Required selector
// outputs are a security boundary: checking the step body alone is circular if
// the job publishes a different key, reads a different step id, or drops an
// output that downstream `if:` expressions consume.
function policyBlockMapping(
  relativeFile,
  lines,
  property,
  containerEnd,
  failures,
  label,
) {
  const entries = new Map();
  if (!property || property.value) {
    failures.push(
      `${relativeFile}:${(property?.index ?? 0) + 1}: ${label} must use a block mapping`,
    );
    return entries;
  }
  for (let index = property.index + 1; index < containerEnd; index += 1) {
    const line = workflowLine(lines[index]);
    if (!line) continue;
    if (line.error) {
      failures.push(`${relativeFile}:${index + 1}: ${line.error}`);
      continue;
    }
    if (line.indent <= property.indent) break;
    if (line.indent !== property.indent + 2) {
      failures.push(
        `${relativeFile}:${index + 1}: ${label} must use canonical ${property.indent + 2}-space entry indentation`,
      );
      continue;
    }
    const entry = mappingEntry(line.text, `${label} entry`);
    if (entry.error) {
      failures.push(`${relativeFile}:${index + 1}: ${entry.error}`);
      continue;
    }
    if (entries.has(entry.key)) {
      failures.push(
        `${relativeFile}:${index + 1}: duplicate ${label} entry ${entry.key}`,
      );
      continue;
    }
    entries.set(entry.key, entry.value);
  }
  return entries;
}

const rustRootSelectorProbeCache = new Map();
const rustRootSelectorProbeDirectories = new Set();
process.on("exit", () => {
  for (const directory of rustRootSelectorProbeDirectories) {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

function runSelectorProbeGit(cwd, args) {
  const result = spawnSync("git", args, {
    cwd,
    encoding: "utf8",
    env: {
      ...process.env,
      GIT_AUTHOR_EMAIL: "selector-probe@example.invalid",
      GIT_AUTHOR_NAME: "Rust root selector probe",
      GIT_COMMITTER_EMAIL: "selector-probe@example.invalid",
      GIT_COMMITTER_NAME: "Rust root selector probe",
      HOME: cwd,
    },
  });
  if (result.status !== 0) {
    throw new Error(
      `git ${args.join(" ")} failed: ${result.stderr?.trim() || `status ${result.status}`}`,
    );
  }
  return result.stdout.trim();
}

function rustRootSelectorProbeFixture(probePath) {
  if (rustRootSelectorProbeCache.has(probePath)) {
    return rustRootSelectorProbeCache.get(probePath);
  }

  const repo = fs.mkdtempSync(
    path.join(os.tmpdir(), "rust-root-selector-git-"),
  );
  rustRootSelectorProbeDirectories.add(repo);
  runSelectorProbeGit(repo, ["init", "--quiet"]);
  runSelectorProbeGit(repo, [
    "commit",
    "--quiet",
    "--allow-empty",
    "-m",
    "base",
  ]);
  const base = runSelectorProbeGit(repo, ["rev-parse", "HEAD"]);
  // A probe may name several paths, NUL-joined, so a commit that touches a
  // carved-out file *and* a selecting file can be probed as one diff — the
  // per-file guards must not let the first excuse the second.
  const probePaths = probePath.split("\0");
  for (const entry of probePaths) {
    writeFixture(repo, entry, "selector probe\n");
  }
  runSelectorProbeGit(repo, ["add", "--", ...probePaths]);
  runSelectorProbeGit(repo, ["commit", "--quiet", "-m", "head"]);
  const head = runSelectorProbeGit(repo, ["rev-parse", "HEAD"]);
  const fixture = { base, head, repo };
  rustRootSelectorProbeCache.set(probePath, fixture);
  return fixture;
}

// GitHub applies the last assignment to a step output. Looking for any earlier
// `name=true` line lets a later `name=false` silently skip every guarded job.
// Parse both simple and heredoc output records and return the effective value.
function effectiveGithubOutput(outputFile, name) {
  if (!fs.existsSync(outputFile)) return undefined;
  const lines = fs.readFileSync(outputFile, "utf8").split(/\r?\n/);
  let effective;
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index];
    const simplePrefix = `${name}=`;
    const heredocPrefix = `${name}<<`;
    if (line.startsWith(simplePrefix)) {
      effective = line.slice(simplePrefix.length);
      continue;
    }
    if (!line.startsWith(heredocPrefix)) continue;
    const delimiter = line.slice(heredocPrefix.length);
    const value = [];
    index += 1;
    while (index < lines.length && lines[index] !== delimiter) {
      value.push(lines[index]);
      index += 1;
    }
    if (index < lines.length) effective = value.join("\n");
  }
  return effective;
}

// Fixtures are immutable within this process. Job-policy mutations repeatedly
// exercise the same selector; cache only identical shell/input/output contracts.
// Mutated bodies and failure-path bases/heads always execute independently.
const rustRootSelectorExecutionCache = new Map();
function executeRustRootSelector(
  body,
  fixture,
  contract,
  head,
  base = fixture.base,
) {
  const cacheKey = JSON.stringify([body, fixture.repo, head, base,
    contract.selectorOutputs.map(({ name }) => name)]);
  if (rustRootSelectorExecutionCache.has(cacheKey)) return rustRootSelectorExecutionCache.get(cacheKey);
  const outputDirectory = fs.mkdtempSync(
    path.join(os.tmpdir(), "rust-root-selector-output-"),
  );
  const outputFile = path.join(outputDirectory, "github-output");
  try {
    const result = spawnSync("/bin/bash", ["-c", body], {
      cwd: fixture.repo,
      encoding: "utf8",
      env: {
        BASE_SHA: base,
        GITHUB_SHA: head,
        GITHUB_OUTPUT: outputFile,
        HOME: fixture.repo,
        PATH: "/usr/bin:/bin",
        RUNNER_TEMP: outputDirectory,
      },
    });
    const verdict = {
      effective: new Map(
        contract.selectorOutputs.map(({ name }) => [
          name,
          effectiveGithubOutput(outputFile, name),
        ]),
      ),
      status: result.status,
    };
    rustRootSelectorExecutionCache.set(cacheKey, verdict);
    return verdict;
  } finally {
    fs.rmSync(outputDirectory, { recursive: true, force: true });
  }
}

function rustEmbeddedPaths(source, relative) {
  const paths = [];
  // Generated Tauri capabilities are covered by the entire src-tauri selector.
  const withoutGenerated = relative === "wallet/zuuli/src-tauri/src/lib.rs" ? source.replace(
    /include_str!\(concat!\(env!\("OUT_DIR"\), "\/capabilities\.json"\)\)/g, "",
  ) : source;
  const remainder = withoutGenerated.replace(
    /include_(?:str|bytes)!\s*\(\s*"([^"\n]+)"\s*\)/g,
    (_macro, input) => {
      if (input.includes("\\")) throw new Error(`${relative}: escaped Rust include needs an explicit input review`);
      paths.push(path.posix.normalize(path.posix.join(path.posix.dirname(relative), input)));
      return "";
    },
  );
  if (/include_(?:str|bytes)!\s*\(/.test(remainder)) {
    throw new Error(`${relative}: unreviewed nonliteral Rust include; preserve its inputs in Rust selection`);
  }
  return paths;
}

let embeddedWalletInputs;
function walletEmbeddedInputs() {
  if (embeddedWalletInputs) return embeddedWalletInputs;
  const listed = spawnSync("git", ["ls-files", "-z", "--", "wallet", "rs"], {
    cwd: POLICY_REPO_ROOT, encoding: "utf8",
  });
  if (listed.status !== 0) throw new Error("could not inventory Rust include inputs");
  embeddedWalletInputs = listed.stdout.split("\0").filter((name) => name.endsWith(".rs"))
    .flatMap((name) => rustEmbeddedPaths(fs.readFileSync(path.join(POLICY_REPO_ROOT, name), "utf8"), name)
      .map((input) => path.relative(POLICY_REPO_ROOT, fs.realpathSync(path.join(POLICY_REPO_ROOT, input))).split(path.sep).join("/"))
      // The rs owner already selects its own test fixtures and documentation.
      // Here protect every wallet include and any rs include into an app tree,
      // including future frontend sources otherwise excused from native builds.
      .filter((input) => name.startsWith("wallet/") || /^wallet\/(?:zuuli|free2z|e2e2z)\//.test(input)));
  return embeddedWalletInputs;
}

function rustRootWorkflowFailures(relativeFile, lines, contract, embeddedInputs = null) {
  const failures = [];
  const jobs = policyWorkflowJobs(relativeFile, lines, failures);
  const changes = jobs.get("changes");
  if (!changes) {
    failures.push(
      `${relativeFile}: ${contract.root}/ owner must contain changes`,
    );
    return failures;
  }

  const publishedOutputs = policyBlockMapping(
    relativeFile,
    lines,
    changes.properties.get("outputs"),
    changes.end,
    failures,
    `${contract.root}/ changes outputs`,
  );
  const expectedOutputs = new Map(
    contract.selectorOutputs.map(({ name }) => [
      name,
      "${{ steps." + contract.selectorId + ".outputs." + name + " }}",
    ]),
  );
  if (
    publishedOutputs.size !== expectedOutputs.size ||
    [...expectedOutputs].some(
      ([name, expression]) => publishedOutputs.get(name) !== expression,
    )
  ) {
    failures.push(
      `${relativeFile}:${changes.start + 1}: ${contract.root}/ changes must publish exactly ${[...expectedOutputs].map(([name, expression]) => `${name}: ${expression}`).join(", ")}`,
    );
  }

  const changeSteps = policyJobSteps(
    relativeFile,
    lines,
    changes,
    failures,
    `${contract.root} root owner changes`,
  );
  const namespaceSteps = changeSteps.filter((step) =>
    step.properties.get("name")?.value === "Verify project namespace ownership");
  const namespace = namespaceSteps[0];
  const namespaceRun = namespace?.properties.get("run");
  const namespaceCommands = namespaceRun ? blockScalarCommands(lines, namespaceRun, namespace.end) : [];
  if (namespaceSteps.length !== 1 ||
      !hasExactKeys(namespace?.properties ?? new Map(), ["name", "run"]) ||
      namespaceRun?.value !== "|" ||
      JSON.stringify(namespaceCommands) !== JSON.stringify([
        "node scripts/check-project-namespaces.mjs --self-test",
        "node scripts/check-project-namespaces.mjs",
      ])) {
    failures.push(`${relativeFile}:${changes.start + 1}: ${contract.root}/ owner must run one unconditional namespace self-test and live verdict`);
  }

  const toolchainSteps = changeSteps.filter(
    (step) =>
      step.properties.get("name")?.value ===
      "Verify the Rust toolchain pin has not drifted",
  );
  const toolchain = toolchainSteps[0];
  const toolchainRun = toolchain?.properties.get("run");
  const toolchainCommands = toolchainRun
    ? blockScalarCommands(lines, toolchainRun, toolchain.end)
    : [];
  if (
    toolchainSteps.length !== 1 ||
    !hasExactKeys(toolchain?.properties ?? new Map(), ["name", "run"]) ||
    toolchainRun?.value !== "|" ||
    JSON.stringify(toolchainCommands) !==
      JSON.stringify([
        "scripts/check-rust-toolchain.sh --self-test",
        "scripts/check-rust-toolchain.sh",
      ])
  ) {
    failures.push(
      `${relativeFile}:${changes.start + 1}: ${contract.root}/ owner must run one unconditional, non-soft-failing toolchain self-test and live verdict`,
    );
  }

  const selectorSteps = changeSteps.filter(
    (step) => step.properties.get("name")?.value === contract.selectorStep,
  );
  const selector = selectorSteps[0];
  const selectorRun = selector?.properties.get("run");
  if (
    selectorSteps.length !== 1 ||
    !hasExactKeys(selector?.properties ?? new Map(), [
      "name",
      "id",
      "shell",
      "env",
      "run",
    ]) ||
    selector?.properties.get("id")?.value !== contract.selectorId ||
    selectorRun?.value !== "|"
  ) {
    failures.push(
      `${relativeFile}:${changes.start + 1}: ${contract.root}/ owner must retain one live, non-soft-failing selector step`,
    );
  } else {
    const body = lines.slice(selectorRun.index + 1, selector.end).join("\n");
    const selectorArms = [
      ...body.matchAll(
        /^\s*case "\$file" in\s*\n\s*([^\n)]+)\)\s*\n\s*([A-Za-z0-9_]+)=true\s*\n(?:\s*\[\[ "\$rust_excused" == true \]\] \|\| rust=true\s*\n)?\s*;;\s*\n\s*esac\s*$/gm,
      ),
    ].filter((match) => match[2] === contract.selectorOutput);
    if (selectorArms.length !== 1) {
      failures.push(
        `${relativeFile}:${selector.start + 1}: ${contract.root}/ owner selector must retain exactly one active arm for ${contract.selectorOutput}`,
      );
    }
    try {
      for (const {
        name,
        probeRoot,
        additionalProbePaths = [],
      } of contract.selectorOutputs) {
        const probePaths = [
          `${probeRoot}/ordinary.rs`,
          `${probeRoot}/space name.rs`,
          `${probeRoot}/tab\tname.rs`,
          `${probeRoot}/newline\nname.rs`,
          `${probeRoot}/back\\slash.rs`,
          `${probeRoot}/-dash.rs`,
          ...additionalProbePaths,
        ];
        for (const probePath of probePaths) {
          const fixture = rustRootSelectorProbeFixture(probePath);
          const result = executeRustRootSelector(
            body,
            fixture,
            contract,
            fixture.head,
          );
          if (
            result.status !== 0 ||
            result.effective.get(name) !== "true"
          ) {
            const subject =
              name === contract.selectorOutput
                ? `${contract.root}/ owner selector`
                : `${contract.root}/ owner selector output ${name}`;
            failures.push(
              `${relativeFile}:${selector.start + 1}: ${subject} must actively select ${JSON.stringify(probePath)} as its effective last value`,
            );
          }
        }
      }
      // Paths whose expected verdict differs per output. `excludedProbePaths`
      // asserts "false everywhere" and the per-output probe lists assert "true
      // for this one"; neither can state the property #949 introduced, which is
      // that one path selects one output and not another.
      for (const [probePath, expectations] of contract.mixedProbePaths ?? []) {
        const declared = Object.keys(expectations).sort().join(",");
        const outputs = contract.selectorOutputs
          .map(({ name }) => name)
          .sort()
          .join(",");
        if (declared !== outputs) {
          failures.push(
            `${relativeFile}:${selector.start + 1}: ${contract.root}/ owner mixed probe ${JSON.stringify(probePath)} must state every selector output (${outputs}), got ${declared || "(none)"}`,
          );
          continue;
        }
        const fixture = rustRootSelectorProbeFixture(probePath);
        const result = executeRustRootSelector(
          body,
          fixture,
          contract,
          fixture.head,
        );
        for (const [name, expected] of Object.entries(expectations)) {
          if (result.status !== 0 || result.effective.get(name) !== expected) {
            failures.push(
              `${relativeFile}:${selector.start + 1}: ${contract.root}/ owner selector must leave ${name} ${expected} for ${JSON.stringify(probePath)}, got ${JSON.stringify(result.effective.get(name))}`,
            );
          }
        }
      }
      if (contract.root === "wallet") {
        for (const input of embeddedInputs ?? walletEmbeddedInputs()) {
          const fixture = rustRootSelectorProbeFixture(input);
          const result = executeRustRootSelector(body, fixture, contract, fixture.head);
          if (result.status !== 0 || result.effective.get("rust") !== "true") {
            failures.push(`${relativeFile}: Rust selector must preserve embedded input ${input}`);
          }
        }
      }
      for (const probePath of contract.excludedProbePaths ?? []) {
        const fixture = rustRootSelectorProbeFixture(probePath);
        const result = executeRustRootSelector(
          body,
          fixture,
          contract,
          fixture.head,
        );
        for (const { name } of contract.selectorOutputs) {
          if (result.status !== 0 || result.effective.get(name) !== "false") {
            failures.push(
              `${relativeFile}:${selector.start + 1}: ${contract.root}/ owner selector must leave ${name} false for unrelated input ${JSON.stringify(probePath)}`,
            );
          }
        }
      }
      const fixture = rustRootSelectorProbeFixture(
        `${contract.root}/ordinary.rs`,
      );
      const failedDiff = executeRustRootSelector(
        body,
        fixture,
        contract,
        "f".repeat(40),
      );
      for (const { name } of contract.selectorOutputs) {
        if (
          failedDiff.status !== 0 ||
          failedDiff.effective.get(name) !== "true"
        ) {
          const subject =
            name === contract.selectorOutput
              ? `${contract.root}/ owner selector`
              : `${contract.root}/ owner selector output ${name}`;
          failures.push(
            `${relativeFile}:${selector.start + 1}: ${subject} must fail open to its full gate when the real Git diff fails`,
          );
        }
      }
      const unusableBase = executeRustRootSelector(
        body,
        fixture,
        contract,
        fixture.head,
        "not-a-commit-sha",
      );
      for (const { name } of contract.selectorOutputs) {
        if (
          unusableBase.status !== 0 ||
          unusableBase.effective.get(name) !== "true"
        ) {
          const subject =
            name === contract.selectorOutput
              ? `${contract.root}/ owner selector`
              : `${contract.root}/ owner selector output ${name}`;
          failures.push(
            `${relativeFile}:${selector.start + 1}: ${subject} must fail open to its full gate when no usable base commit exists`,
          );
        }
      }
    } catch (error) {
      failures.push(
        `${relativeFile}:${selector.start + 1}: ${contract.root}/ owner selector real-Git probe failed closed: ${error.message}`,
      );
    }
  }

  if (contract.root === "wallet") {
    for (const jobId of RUST_REQUIRED_JOB_IDS) {
      const expected = jobId === "rust_native_clippy" || jobId === "rust_native_tests"
        ? "needs.changes.outputs.rust == 'true' || needs.changes.outputs.zuuallet_schema == 'true'"
        : "needs.changes.outputs.rust == 'true'";
      if (jobs.get(jobId)?.properties.get("if")?.value !== expected) {
        failures.push(`${relativeFile}: Rust job ${jobId} must use its exact Rust selector`);
      }
    }
  }

  for (const [jobId, stepName, command] of contract.jobs) {
    const job = jobs.get(jobId);
    if (!job) {
      failures.push(
        `${relativeFile}: ${contract.root}/ owner is missing required job ${jobId}`,
      );
      continue;
    }
    const expectedIf = `needs.changes.outputs.${contract.jobSelectorOutput ?? contract.selectorOutput} == 'true'`;
    if (job.properties.get("if")?.value !== expectedIf) {
      failures.push(
        `${relativeFile}:${job.start + 1}: ${contract.root}/ owner job ${jobId} must run exactly when its root selector is true`,
      );
    }
    if (job.properties.has("continue-on-error")) {
      failures.push(
        `${relativeFile}:${job.start + 1}: ${contract.root}/ owner job ${jobId} cannot soft-fail`,
      );
    }
    const steps = policyJobSteps(
      relativeFile,
      lines,
      job,
      failures,
      `${contract.root} root owner ${jobId}`,
    );
    const verdicts = steps.filter(
      (step) => step.properties.get("name")?.value === stepName,
    );
    const verdict = verdicts[0];
    if (
      verdicts.length !== 1 ||
      !hasExactKeys(verdict?.properties ?? new Map(), ["name", "run"]) ||
      verdict?.properties.get("run")?.value !== command
    ) {
      failures.push(
        `${relativeFile}:${job.start + 1}: ${contract.root}/ owner job ${jobId} must run exactly one unconditional, non-soft-failing ${command}`,
      );
    }
  }

  if (contract.root === "rs") {
    const armKat = jobs.get("rs_crypto_kat_arm");
    if (!armKat) {
      failures.push(`${relativeFile}: rs owner is missing required job rs_crypto_kat_arm`);
    } else {
      const actualArmKatJobLines = lines
        .slice(armKat.start, armKat.end)
        .filter((line) => line.trim() && !line.trimStart().startsWith("#"))
        .map((line) => line.trimEnd());
      if (JSON.stringify(actualArmKatJobLines) !== JSON.stringify(REQUIRED_CRYPTO_KAT_ARM_JOB_LINES)) {
        failures.push(
          `${relativeFile}:${armKat.start + 1}: rs_crypto_kat_arm must match the required native ARM64/NEON KAT contract`,
        );
      }
    }
    const gate = jobs.get("gate");
    const gateNeeds = gate?.properties.get("needs");
    if (!gate || !gateNeeds) {
      failures.push(`${relativeFile}: rs gate must declare needs`);
    } else {
      const parsedGateNeeds = parseGateNeeds(lines, gateNeeds.index, 4);
      if (!parsedGateNeeds.error && !parsedGateNeeds.values.includes("rs_crypto_kat_arm")) {
        failures.push(`${relativeFile}:${gateNeeds.index + 1}: gate must await rs_crypto_kat_arm`);
      }
    }

    const job = jobs.get("rs_test");
    const steps = job
      ? policyJobSteps(relativeFile, lines, job, failures, "rs AKD evidence owner")
      : [];
    for (const [stepName, command, needsToken] of [
      ["Mutation-test AKD documentation evidence", "node scripts/free2z/check-akd-doc-evidence.mjs --self-test", true],
      ["Verify AKD documentation against locked executable evidence", "node scripts/free2z/check-akd-doc-evidence.mjs", true],
      ["Mutation-test repeated tree-head agreement", "node scripts/free2z/check-kt-sth-repeat-agreement.mjs --self-test", false],
      ["Verify repeated tree-head spec and runtime agreement", "node scripts/free2z/check-kt-sth-repeat-agreement.mjs", false],
    ]) {
      const matching = steps.filter((step) => step.properties.get("name")?.value === stepName);
      const step = matching[0];
      const expectedKeys = needsToken ? ["name", "env", "run"] : ["name", "run"];
      const tokenIsExact = !needsToken ||
        (step !== undefined &&
          stepEnvironment(relativeFile, lines, step, failures).get("GITHUB_TOKEN") === "${{ github.token }}");
      if (
        matching.length !== 1 ||
        !hasExactKeys(step?.properties ?? new Map(), expectedKeys) ||
        !tokenIsExact ||
        step?.properties.get("run")?.value !== command
      ) {
        failures.push(
          `${relativeFile}:${job?.start + 1 ?? 1}: rs owner job rs_test must run exactly one unconditional, non-soft-failing ${command}`,
        );
      }
    }
    for (const [stepName, command] of [
      [
        "Prove the crypto KAT suite rejects a corrupted standard vector",
        "scripts/check-crypto-kats.sh --self-test",
      ],
      ["Run the permanent crypto known-answer suite", "scripts/check-crypto-kats.sh"],
    ]) {
      const matching = steps.filter((step) => step.properties.get("name")?.value === stepName);
      const step = matching[0];
      if (
        matching.length !== 1 ||
        !hasExactKeys(step?.properties ?? new Map(), ["name", "run"]) ||
        step?.properties.get("run")?.value !== command
      ) {
        failures.push(
          `${relativeFile}:${job?.start + 1 ?? 1}: rs owner job rs_test must run exactly one unconditional, non-soft-failing ${command}`,
        );
      }
    }
  }

  return failures;
}

function rustRootOwnershipFailures(contracts) {
  const failures = [];
  const roots = contracts.map(({ root }) => root);
  const workflows = contracts.map(({ workflow }) => workflow);
  if (
    JSON.stringify([...roots].sort()) !==
    JSON.stringify([...POLICED_RUST_ROOTS].sort())
  ) {
    failures.push(
      `owner registry must cover exactly the policed Rust roots: ${POLICED_RUST_ROOTS.join(", ")}`,
    );
  }
  if (
    new Set(roots).size !== contracts.length ||
    new Set(workflows).size !== contracts.length
  ) {
    failures.push(
      "policed Rust roots and their owning workflows must form a one-to-one mapping",
    );
  }
  return failures;
}

function requiredJobUsesReference(relativeFile, property, failures) {
  const parsed = usesFromLine(`uses: ${property.value}`);
  if (!parsed || parsed.error) {
    failures.push(
      `${relativeFile}:${property.index + 1}: required reusable workflow reference is invalid: ${parsed?.error ?? property.value}`,
    );
    return null;
  }
  return parsed.ref;
}

function requiredReusableWorkflowFailures(
  repoRoot,
  targetFile,
  validated = new Set(),
  active = new Set(),
) {
  const failures = [];
  const canonical = fs.realpathSync(targetFile);
  const relativeFile = path.relative(repoRoot, canonical);
  if (active.has(canonical)) {
    failures.push(
      `${relativeFile}: required reusable workflow cycle is forbidden`,
    );
    return failures;
  }
  if (validated.has(canonical)) return failures;

  active.add(canonical);
  const lines = fs.readFileSync(canonical, "utf8").split(/\r?\n/);
  const jobs = policyWorkflowJobs(relativeFile, lines, failures);
  for (const job of jobs.values()) {
    failures.push(...requiredJobExecutionFailures(relativeFile, lines, job));
    const softFail = job.properties.get("continue-on-error");
    if (softFail) {
      failures.push(
        `${relativeFile}:${softFail.index + 1}: job-level continue-on-error is forbidden in required reusable workflow job ${job.id}`,
      );
    }

    const uses = job.properties.get("uses");
    if (!uses) continue;
    const reference = requiredJobUsesReference(relativeFile, uses, failures);
    if (!reference) continue;
    if (!/^\.\/\.github\/workflows\/[^/]+\.ya?ml$/.test(reference)) {
      failures.push(
        `${relativeFile}:${uses.index + 1}: required reusable workflow job ${job.id} must call a repository-local workflow`,
      );
      continue;
    }
    const target = localTarget(repoRoot, reference);
    if (target.error) {
      failures.push(`${relativeFile}:${uses.index + 1}: ${target.error}`);
      continue;
    }
    failures.push(
      ...requiredReusableWorkflowFailures(
        repoRoot,
        target.file,
        validated,
        active,
      ),
    );
  }
  active.delete(canonical);
  validated.add(canonical);
  return failures;
}

function nativeClippySelectorFailures(relativeFile, lines, changes) {
  const failures = [];
  const steps = policyJobSteps(
    relativeFile,
    lines,
    changes,
    failures,
    "changes",
  );
  const detectors = steps.filter(
    (step) =>
      step.properties.get("name")?.value ===
      "Detect release-impacting ZUULI changes",
  );
  if (detectors.length !== 1) {
    failures.push(
      `${relativeFile}:${changes.start + 1}: changes must contain exactly one release-impacting change detector`,
    );
    return failures;
  }

  const detector = detectors[0];
  const run = detector.properties.get("run");
  if (run?.value !== "|") {
    failures.push(
      `${relativeFile}:${detector.start + 1}: release-impacting change detector must use a block run script`,
    );
    return failures;
  }
  const body = lines.slice(run.index + 1, detector.end).join("\n");
  const arms = new Map();
  for (const match of body.matchAll(
    /^\s*case "\$file" in\s*\n\s*([^\n)]+)\)\s*\n\s*(zuuli|zuuallet_schema)=true\s*\n(?:\s*\[\[ "\$rust_excused" == true \]\] \|\| rust=true\s*\n)?\s*;;\s*\n\s*esac\s*$/gm,
  )) {
    const output = match[2];
    if (arms.has(output)) {
      failures.push(
        `${relativeFile}:${detector.start + 1}: release-impacting change detector has duplicate ${output} selector arms`,
      );
    } else {
      arms.set(
        output,
        match[1].split("|").map((pattern) => pattern.trim()),
      );
    }
  }
  if (!arms.has("zuuli") || !arms.has("zuuallet_schema")) {
    failures.push(
      `${relativeFile}:${detector.start + 1}: release-impacting change detector must retain both native lint selector arms`,
    );
    return failures;
  }

  const patterns = [...arms.values()].flat();
  for (const input of REQUIRED_NATIVE_CLIPPY_INPUTS) {
    if (!patterns.some((pattern) => shellCasePatternMatches(pattern, input))) {
      failures.push(
        `${relativeFile}:${detector.start + 1}: native clippy input must select at least one native lint path: ${input}`,
      );
    }
  }
  return failures;
}

function cryptoProbeInputFailures(repoRoot, overrides = new Map()) {
  const failures = [];
  for (const [input, expectedDigest] of REQUIRED_CRYPTO_PROBE_INPUTS) {
    const absoluteInput = path.resolve(repoRoot, input);
    if (!overrides.has(input)) {
      if (
        !fs.existsSync(absoluteInput) ||
        !fs.lstatSync(absoluteInput).isFile()
      ) {
        failures.push(
          `${input}: required crypto probe input must be a regular file`,
        );
        continue;
      }
    }
    const contents = overrides.has(input)
      ? overrides.get(input)
      : fs.readFileSync(absoluteInput);
    const actualDigest = createHash("sha256").update(contents).digest("hex");
    if (actualDigest !== expectedDigest) {
      failures.push(
        `${input}: crypto probe input differs from its reviewed digest`,
      );
    }
  }
  return failures;
}

function librustzcashScopeFailures(scope = reviewedCompatibilityScope()) {
  const failures = [];
  if (scope.lockfiles.length !== REQUIRED_LIBRUSTZCASH_LOCKFILE_COUNT) {
    failures.push(
      `librustzcash source contract must guard exactly ${REQUIRED_LIBRUSTZCASH_LOCKFILE_COUNT} shipping locks, got ${scope.lockfiles.length}`,
    );
  }
  if (scope.packages.size !== REQUIRED_LIBRUSTZCASH_PACKAGE_COUNT) {
    failures.push(
      `librustzcash source contract must guard exactly ${REQUIRED_LIBRUSTZCASH_PACKAGE_COUNT} packages, got ${scope.packages.size}`,
    );
  }
  const actualDigest = createHash("sha256")
    .update(compatibilityScopeIdentity(scope))
    .digest("hex");
  if (actualDigest !== REQUIRED_LIBRUSTZCASH_SCOPE_DIGEST) {
    failures.push(
      `librustzcash lock/package inventory differs from its independently reviewed digest: ${actualDigest}`,
    );
  }
  return failures;
}

// The Cargo workspaces scripts/check-rust-clippy.sh --root wallet lints, found
// the same way: every Cargo.toml under wallet/ outside target/ and
// node_modules/ directories, symbolic links not followed, in C order.
function discoverWalletClippyWorkspaces(repoRoot) {
  const found = [];
  const walk = (relative) => {
    const entries = fs
      .readdirSync(path.join(repoRoot, relative), { withFileTypes: true })
      .sort((left, right) => (left.name < right.name ? -1 : left.name > right.name ? 1 : 0));
    if (entries.some((entry) => entry.isFile() && entry.name === "Cargo.toml")) {
      found.push(relative);
    }
    for (const entry of entries) {
      if (!entry.isDirectory()) continue;
      if (entry.name === "target" || entry.name === "node_modules") continue;
      walk(`${relative}/${entry.name}`);
    }
  };
  walk("wallet");
  return found.sort();
}

// Both wallet clippy jobs must list exactly the discovered workspaces in their
// rust-cache `workspaces` block and cache the shared target as reviewed. A
// workspace missing here would be linted but leave its lockfile out of the key
// and its registry crates to cleanup — the gap that left four heavy
// workspaces rebuilding on every run, even on an exact cache hit.
function walletClippyCacheCoverageFailures(
  relativeFile,
  lines,
  jobs,
  workspaces = discoverWalletClippyWorkspaces(POLICY_REPO_ROOT),
) {
  const failures = [];
  if (JSON.stringify(workspaces) !== JSON.stringify(CURRENT_WALLET_CLIPPY_WORKSPACES)) {
    failures.push(
      `${relativeFile}: wallet clippy workspaces ${JSON.stringify(workspaces)} differ from the reviewed cache plan ${JSON.stringify(CURRENT_WALLET_CLIPPY_WORKSPACES)}; list a new workspace in both clippy caches and in CURRENT_WALLET_CLIPPY_WORKSPACES`,
    );
  }
  for (const jobId of WALLET_CLIPPY_CACHE_JOBS) {
    const job = jobs.get(jobId);
    if (!job) {
      failures.push(`${relativeFile}: required workflow must contain ${jobId}`);
      continue;
    }
    const jobLines = lines.slice(job.start, job.end).map((line) => line.trimEnd());
    const cacheSteps = jobLines
      .map((line, index) => (/^\s+- uses: Swatinem\/rust-cache@/.test(line) ? index : -1))
      .filter((index) => index >= 0);
    if (cacheSteps.length !== 1) {
      failures.push(
        `${relativeFile}:${job.start + 1}: ${jobId} must restore exactly one rust-cache`,
      );
      continue;
    }
    const start = cacheSteps[0];
    const header = jobLines.indexOf("          workspaces: |", start);
    const listed = [];
    let cursor = header + 1;
    if (header > start) {
      while (cursor < jobLines.length && /^ {12}\S/.test(jobLines[cursor])) {
        listed.push(jobLines[cursor].trim());
        cursor += 1;
      }
    }
    if (header < 0 || JSON.stringify(listed) !== JSON.stringify(workspaces)) {
      failures.push(
        `${relativeFile}:${job.start + start + 1}: ${jobId} rust-cache workspaces ${JSON.stringify(listed)} must equal every wallet clippy workspace ${JSON.stringify(workspaces)}`,
      );
      continue;
    }
    const after = jobLines.slice(cursor + 1, cursor + 1 + WALLET_CLIPPY_SHARED_TARGET_CACHE_LINES.length);
    if (
      !/^ {10}key: \S*shared-target.*$/.test(jobLines[cursor] ?? "") ||
      JSON.stringify(after) !== JSON.stringify(WALLET_CLIPPY_SHARED_TARGET_CACHE_LINES)
    ) {
      failures.push(
        `${relativeFile}:${job.start + cursor + 1}: ${jobId} must cache the shared clippy target exactly as reviewed (shared-target key, cache-targets false, the workspace target directory, main-only save)`,
      );
    }
  }
  return failures;
}

function gatePolicyFailures(repoRoot, relativeFile, lines) {
  const failures = [];
  const jobs = policyWorkflowJobs(relativeFile, lines, failures);

  const gate = jobs.get("gate");
  if (!gate) {
    failures.push(
      `${relativeFile}: required workflow must contain the gate job`,
    );
    return failures;
  }
  const needsProperty = gate.properties.get("needs");
  if (!needsProperty) {
    failures.push(
      `${relativeFile}:${gate.start + 1}: required gate must declare needs`,
    );
    return failures;
  }
  const parsedNeeds = parseGateNeeds(lines, needsProperty.index, 4);
  if (parsedNeeds.error) {
    failures.push(
      `${relativeFile}:${needsProperty.index + 1}: ${parsedNeeds.error}`,
    );
    return failures;
  }

  for (const dependency of parsedNeeds.values) {
    if (!jobs.has(dependency)) {
      failures.push(
        `${relativeFile}:${needsProperty.index + 1}: gate depends on undefined job ${dependency}`,
      );
    }
  }

  const enforceNativeClippy =
    path.resolve(repoRoot) === POLICY_REPO_ROOT &&
    relativeFile.split(path.sep).join("/") === REQUIRED_WORKFLOW_PATH;
  const enforceWasmBoundary = enforceNativeClippy;
  if (enforceNativeClippy) {
    for (const job of GATE_REQUIRED_JOB_IDS) {
      if (!parsedNeeds.values.includes(job)) {
        failures.push(`${relativeFile}: classified gate dependency ${job} is missing from gate needs`);
      }
    }
    for (const job of parsedNeeds.values) {
      if (!GATE_REQUIRED_JOB_IDS.has(job)) {
        failures.push(`${relativeFile}: unclassified gate dependency ${job}`);
      }
    }
    for (const job of ["sdk_native", "sdk_mobile"]) {
      if (jobs.get(job)?.properties.get("if")?.value !== "needs.changes.outputs.rust == 'true'" ||
          jobs.get(job)?.properties.get("needs")?.value !== "changes") {
        failures.push(`${relativeFile}: ${job} must depend on changes and use its exact Rust selector`);
      }
    }
    failures.push(...librustzcashScopeFailures());
    failures.push(
      ...requiredProtectedPullRequestTriggerFailures(relativeFile, lines),
    );
    failures.push(
      ...walletClippyCacheCoverageFailures(relativeFile, lines, jobs),
    );
  }
  if (enforceNativeClippy && !parsedNeeds.values.includes("frontend")) {
    failures.push(
      `${relativeFile}:${needsProperty.index + 1}: protected gate must await frontend for the Zuuallet audit result`,
    );
  }
  if (
    enforceNativeClippy &&
    !parsedNeeds.values.includes("rust_native_clippy")
  ) {
    failures.push(
      `${relativeFile}:${needsProperty.index + 1}: gate must await rust_native_clippy`,
    );
  }
  if (
    enforceNativeClippy &&
    !parsedNeeds.values.includes("rust_native_tests")
  ) {
    failures.push(
      `${relativeFile}:${needsProperty.index + 1}: gate must await rust_native_tests`,
    );
  }
  if (
    enforceNativeClippy &&
    !parsedNeeds.values.includes("rust_crypto_targets")
  ) {
    failures.push(
      `${relativeFile}:${needsProperty.index + 1}: gate must await rust_crypto_targets`,
    );
  }

  const nativeTests = jobs.get("rust_native_tests");
  if (enforceNativeClippy && !nativeTests) {
    failures.push(
      `${relativeFile}: required workflow must contain rust_native_tests`,
    );
  } else if (enforceNativeClippy) {
    const actualNativeTestsJobLines = lines
      .slice(nativeTests.start, nativeTests.end)
      .filter((line) => line.trim() && !line.trimStart().startsWith("#"))
      .map((line) => line.trimEnd());
    if (
      JSON.stringify(actualNativeTestsJobLines) !==
      JSON.stringify(REQUIRED_NATIVE_TESTS_JOB_LINES)
    ) {
      failures.push(
        `${relativeFile}:${nativeTests.start + 1}: rust_native_tests must match the exact current-source native execution contract`,
      );
    }
  }

  const nativeClippy = jobs.get("rust_native_clippy");
  if (enforceNativeClippy && !nativeClippy) {
    failures.push(
      `${relativeFile}: required workflow must contain rust_native_clippy`,
    );
  } else if (enforceNativeClippy) {
    const actualNativeClippyJobLines = lines
      .slice(nativeClippy.start, nativeClippy.end)
      .filter((line) => line.trim() && !line.trimStart().startsWith("#"))
      .map((line) => line.trimEnd());
    if (
      JSON.stringify(actualNativeClippyJobLines) !==
      JSON.stringify(REQUIRED_NATIVE_CLIPPY_JOB_LINES)
    ) {
      failures.push(
        `${relativeFile}:${nativeClippy.start + 1}: rust_native_clippy must match the exact current-source native job contract`,
      );
    }

    const expectedProperties = new Map([
      ["name", "Rust / native lints (${{ matrix.target_os }})"],
      ["needs", "changes"],
      [
        "if",
        "needs.changes.outputs.rust == 'true' || needs.changes.outputs.zuuallet_schema == 'true'",
      ],
      ["timeout-minutes", "90"],
      ["runs-on", "${{ matrix.os }}"],
    ]);
    for (const [property, expected] of expectedProperties) {
      if (nativeClippy.properties.get(property)?.value !== expected) {
        failures.push(
          `${relativeFile}:${nativeClippy.start + 1}: rust_native_clippy ${property} differs from its required value`,
        );
      }
    }

    const nativeLines = lines.slice(nativeClippy.start, nativeClippy.end);
    const targetOperatingSystems = nativeLines
      .map((line) => /^\s+target_os:\s+(\S+)\s*$/.exec(line)?.[1])
      .filter(Boolean);
    const runnerOperatingSystems = nativeLines
      .map((line) => /^\s+- os:\s+(\S+)\s*$/.exec(line)?.[1])
      .filter(Boolean);
    if (
      JSON.stringify(targetOperatingSystems) !==
        JSON.stringify(["macos", "windows"]) ||
      JSON.stringify(runnerOperatingSystems) !==
        JSON.stringify(["macos-latest", "windows-latest"])
    ) {
      failures.push(
        `${relativeFile}:${nativeClippy.start + 1}: rust_native_clippy must use the exact macOS/Windows native matrix`,
      );
    }

    const nativeSteps = policyJobSteps(
      relativeFile,
      lines,
      nativeClippy,
      failures,
      "rust_native_clippy",
    );
    const stepsByName = (name) =>
      nativeSteps.filter((step) => step.properties.get("name")?.value === name);
    const selfTests = stepsByName(
      "Prove native target selection and -D warnings",
    );
    const selfTest = selfTests[0];
    if (
      selfTests.length !== 1 ||
      !hasExactKeys(selfTest?.properties ?? new Map(), [
        "name",
        "shell",
        "run",
      ]) ||
      selfTest?.properties.get("shell")?.value !== "bash" ||
      selfTest?.properties.get("run")?.value !==
        'scripts/check-rust-clippy.sh --self-test "${{ matrix.target_os }}"'
    ) {
      failures.push(
        `${relativeFile}:${nativeClippy.start + 1}: rust_native_clippy must run exactly one unconditional target-bound negative control`,
      );
    }
    const lints = stepsByName(
      "Lint every Rust crate under wallet/ at -D warnings",
    );
    const lint = lints[0];
    if (
      lints.length !== 1 ||
      !hasExactKeys(lint?.properties ?? new Map(), ["name", "shell", "run"]) ||
      lint?.properties.get("shell")?.value !== "bash" ||
      lint?.properties.get("run")?.value !==
        "scripts/check-rust-clippy.sh --root wallet"
    ) {
      failures.push(
        `${relativeFile}:${nativeClippy.start + 1}: rust_native_clippy must run exactly one unconditional all-wallet lint entrypoint`,
      );
    }
  }

  const cryptoTargets = jobs.get("rust_crypto_targets");
  if (enforceNativeClippy && !cryptoTargets) {
    failures.push(
      `${relativeFile}: required workflow must contain rust_crypto_targets`,
    );
  } else if (enforceNativeClippy) {
    const actualCryptoTargetJobLines = lines
      .slice(cryptoTargets.start, cryptoTargets.end)
      .filter((line) => line.trim() && !line.trimStart().startsWith("#"))
      .map((line) => line.trimEnd());
    if (
      JSON.stringify(actualCryptoTargetJobLines) !==
      JSON.stringify(REQUIRED_CRYPTO_TARGET_JOB_LINES)
    ) {
      failures.push(
        `${relativeFile}:${cryptoTargets.start + 1}: rust_crypto_targets must match the exact reviewed target/source/test contract`,
      );
    }

    failures.push(...cryptoProbeInputFailures(repoRoot));
  }

  const validatedReusableWorkflows = new Set();
  for (const dependency of parsedNeeds.values) {
    const job = jobs.get(dependency);
    const uses = job?.properties.get("uses");
    if (!uses) continue;
    const reference = requiredJobUsesReference(relativeFile, uses, failures);
    if (!reference) continue;
    if (!/^\.\/\.github\/workflows\/[^/]+\.ya?ml$/.test(reference)) {
      failures.push(
        `${relativeFile}:${uses.index + 1}: required-gate job ${dependency} must call a repository-local reusable workflow`,
      );
      continue;
    }
    const target = localTarget(repoRoot, reference);
    if (target.error) {
      failures.push(`${relativeFile}:${uses.index + 1}: ${target.error}`);
      continue;
    }
    failures.push(
      ...requiredReusableWorkflowFailures(
        repoRoot,
        target.file,
        validatedReusableWorkflows,
      ),
    );
  }

  for (const jobId of [...parsedNeeds.values, "gate"]) {
    const requiredJob = jobs.get(jobId);
    if (requiredJob) {
      failures.push(
        ...requiredJobExecutionFailures(relativeFile, lines, requiredJob),
      );
    }
    const property = requiredJob?.properties.get("continue-on-error");
    if (property) {
      failures.push(
        `${relativeFile}:${property.index + 1}: job-level continue-on-error is forbidden on required-gate job ${jobId}`,
      );
    }
  }

  if (gate.properties.get("if")?.value !== "always()") {
    failures.push(
      `${relativeFile}:${gate.start + 1}: required gate must run with if: always()`,
    );
  }
  const changes = jobs.get("changes");
  if (!changes) {
    failures.push(
      `${relativeFile}: required workflow must contain the changes job`,
    );
  } else {
    failures.push(
      ...requiredChangesControlFailures(relativeFile, lines, changes),
    );
    if (enforceWasmBoundary) {
      failures.push(
        ...requiredWasmSelectorFailures(repoRoot, relativeFile, lines, changes),
      );
    }
    if (enforceNativeClippy) {
      failures.push(
        ...nativeClippySelectorFailures(relativeFile, lines, changes),
      );
    }
  }
  const frontend = jobs.get("frontend");
  if (enforceWasmBoundary && frontend) {
    failures.push(
      ...requiredFrontendWasmControlFailures(relativeFile, lines, frontend),
    );
  }
  if (enforceWasmBoundary) {
    failures.push(
      ...requiredSurfacesControlFailures(relativeFile, lines, jobs.get("surfaces")),
    );
  }
  failures.push(...requiredGateControlFailures(relativeFile, lines, gate));

  return failures;
}

function selectorResult(value, name) {
  if (value === "true") return "success";
  if (value === "false") return "skipped";
  throw new Error(
    `invalid or missing ${name} change-detector output: ${value}`,
  );
}

function verifyGateResults(policyOutcome, serializedNeeds) {
  if (policyOutcome !== "success") {
    throw new Error(
      `gate-local policy recheck did not pass: ${policyOutcome || "missing"}`,
    );
  }

  let needs;
  try {
    needs = JSON.parse(serializedNeeds);
  } catch {
    throw new Error("required jobs context is not valid JSON");
  }
  if (!needs || typeof needs !== "object" || Array.isArray(needs)) {
    throw new Error("required jobs context must be a JSON object");
  }
  const entries = Object.entries(needs);
  if (!entries.length || !needs.changes) {
    throw new Error("required jobs context must include changes");
  }

  const changes = needs.changes;
  if (changes.result !== "success") {
    throw new Error(
      `change detection did not pass: ${changes.result || "missing"}`,
    );
  }
  if (!changes.outputs || typeof changes.outputs !== "object") {
    throw new Error("change detection outputs are missing");
  }
  const zuuliExpected = selectorResult(changes.outputs.zuuli, "ZUULI");
  const rustExpected = selectorResult(changes.outputs.rust, "Rust");
  const schemaExpected = selectorResult(
    changes.outputs.zuuallet_schema,
    "Zuuallet schema",
  );
  // The two native macOS/Windows jobs share one selector because they judge one
  // body of code: rust_native_clippy compiles it and rust_native_tests executes
  // it. Deriving both expectations from the same value here means the gate can
  // never accept a skip from one that it would reject from the other.
  const nativeExpected =
    rustExpected === "success" || schemaExpected === "success"
      ? "success"
      : "skipped";
  const NATIVE_JOBS = new Set(["rust_native_clippy", "rust_native_tests"]);
  // #949 carved the two delegated surfaces' frontend test paths out of the
  // `zuuli` selector so a test-only change skips the ~40-minute native matrix.
  // The two jobs that must still run on such a change share one selector, for
  // the same reason the native pair does: `frontend` decides whether either
  // surface may import across the application split or hold a capability it is
  // not allowed, and `surfaces` executes the tests that changed. Deriving both
  // from one value means the gate can never accept a skip from one it would
  // reject from the other.
  //
  // This is also where the required-but-skipped deadlock is avoided rather than
  // risked. `gate` is the branch-protected context; it carries `if: always()`
  // and zuuli.yml has no `paths:` filter, so it reports on every pull request.
  // When `surfaces` is false the surfaces job is skipped and "skipped" is
  // exactly what this expects, so the gate resolves green. Nothing new was
  // added to branch protection, so no pull request can wait on a context no job
  // publishes.
  const surfaceExpected =
    zuuliExpected === "success" ||
    selectorResult(changes.outputs.surfaces, "surfaces") === "success"
      ? "success"
      : "skipped";
  const SURFACE_JOBS = new Set(["frontend", "surfaces"]);

  for (const job of RUST_REQUIRED_JOB_IDS) {
    const expected = NATIVE_JOBS.has(job) ? nativeExpected : rustExpected;
    if (expected === "success" && !Object.hasOwn(needs, job)) {
      throw new Error(`selected Rust job ${job} is missing from required jobs context`);
    }
  }
  for (const job of ALWAYS_REQUIRED_JOB_IDS) {
    if (!Object.hasOwn(needs, job)) {
      throw new Error(`always-required job ${job} is missing from required jobs context`);
    }
  }
  for (const job of GATE_REQUIRED_JOB_IDS) {
    if (!Object.hasOwn(needs, job)) {
      throw new Error(`required job ${job} is missing from required jobs context`);
    }
  }
  const verdicts = [];
  for (const [job, state] of entries) {
    if (!GATE_REQUIRED_JOB_IDS.has(job)) {
      throw new Error(`unclassified required job ${job}`);
    }
    if (
      !state ||
      typeof state !== "object" ||
      typeof state.result !== "string"
    ) {
      throw new Error(`required job ${job} has no result`);
    }
    const expected =
      job === "changes" || ALWAYS_REQUIRED_JOB_IDS.has(job)
        ? "success"
        : job === "zuuallet_schema"
          ? schemaExpected
          : NATIVE_JOBS.has(job)
            ? nativeExpected
            : RUST_REQUIRED_JOB_IDS.has(job)
              ? rustExpected
              : SURFACE_JOBS.has(job)
                ? surfaceExpected
                : zuuliExpected;
    if (state.result !== expected) {
      throw new Error(
        `required job ${job} must be ${expected}, got ${state.result}`,
      );
    }
    verdicts.push(`${job}=${state.result}`);
  }
  return verdicts;
}

function localTarget(repoRoot, reference) {
  const relative = reference.slice(2);
  const candidate = path.resolve(repoRoot, relative);
  const relativeCandidate = path.relative(repoRoot, candidate);
  if (
    relativeCandidate.startsWith("..") ||
    path.isAbsolute(relativeCandidate)
  ) {
    return { error: `local action escapes the repository: ${reference}` };
  }
  if (!fs.existsSync(candidate)) {
    return { error: `local action or workflow does not exist: ${reference}` };
  }
  const canonical = fs.realpathSync(candidate);
  const relativeCanonical = path.relative(repoRoot, canonical);
  if (
    relativeCanonical.startsWith("..") ||
    path.isAbsolute(relativeCanonical)
  ) {
    return {
      error: `local action resolves outside the repository: ${reference}`,
    };
  }
  if (fs.statSync(candidate).isFile()) return { file: candidate };

  const actionFiles = ["action.yml", "action.yaml"]
    .map((name) => path.join(candidate, name))
    .filter((file) => fs.existsSync(file));
  if (actionFiles.length !== 1) {
    return {
      error: `local action directory must contain exactly one action.yml or action.yaml: ${reference}`,
    };
  }
  return { file: actionFiles[0] };
}

function reviewedJson(repoRoot, relative, overrides, failures) {
  const absolute = path.join(repoRoot, relative);
  let source;
  if (overrides?.has(relative)) {
    source = overrides.get(relative);
  } else {
    try {
      const stat = fs.lstatSync(absolute);
      if (!stat.isFile()) {
        failures.push(`${relative}: must be a regular reviewed JSON file`);
        return null;
      }
      source = fs.readFileSync(absolute, "utf8");
    } catch (error) {
      failures.push(`${relative}: cannot read reviewed JSON: ${error.message}`);
      return null;
    }
  }
  try {
    const parsed = JSON.parse(source);
    if (
      parsed === null ||
      Array.isArray(parsed) ||
      typeof parsed !== "object"
    ) {
      failures.push(`${relative}: reviewed JSON root must be an object`);
      return null;
    }
    return parsed;
  } catch (error) {
    failures.push(`${relative}: invalid reviewed JSON: ${error.message}`);
    return null;
  }
}

function frontendBuildContractFailures(repoRoot, overrides = null) {
  const failures = [];
  const packageContracts = [
    ["wallet/zuuli/package.json", REQUIRED_FRONTEND_PACKAGE_SCRIPTS],
    ["wallet/zuuallet/package.json", REQUIRED_CLASSIC_PACKAGE_SCRIPTS],
  ];
  for (const [relative, requiredScripts] of packageContracts) {
    const manifest = reviewedJson(repoRoot, relative, overrides, failures);
    if (!manifest) continue;
    if (
      manifest.scripts === null ||
      Array.isArray(manifest.scripts) ||
      typeof manifest.scripts !== "object"
    ) {
      failures.push(`${relative}: scripts must be an object`);
      continue;
    }
    for (const [name, required] of requiredScripts) {
      if (manifest.scripts[name] !== required) {
        failures.push(
          `${relative}: package script ${JSON.stringify(name)} must equal ${JSON.stringify(required)}`,
        );
      }
    }
  }

  const tsconfigRelative = "wallet/zuuli/tsconfig.build.json";
  const tsconfig = reviewedJson(
    repoRoot,
    tsconfigRelative,
    overrides,
    failures,
  );
  if (tsconfig) {
    const keys = Object.keys(tsconfig).sort();
    const requiredKeys = ["exclude", "extends"];
    if (JSON.stringify(keys) !== JSON.stringify(requiredKeys)) {
      failures.push(
        `${tsconfigRelative}: must contain exactly the reviewed extends and exclude keys`,
      );
    }
    if (tsconfig.extends !== REQUIRED_FRONTEND_BUILD_TSCONFIG.extends) {
      failures.push(
        `${tsconfigRelative}: extends must equal ${JSON.stringify(REQUIRED_FRONTEND_BUILD_TSCONFIG.extends)}`,
      );
    }
    if (
      !Array.isArray(tsconfig.exclude) ||
      JSON.stringify(tsconfig.exclude) !==
        JSON.stringify(REQUIRED_FRONTEND_BUILD_TSCONFIG.exclude)
    ) {
      failures.push(
        `${tsconfigRelative}: exclude must equal ${JSON.stringify(REQUIRED_FRONTEND_BUILD_TSCONFIG.exclude)}`,
      );
    }
  }
  return failures;
}

function scanRepository(
  repoRoot,
  {
    enforceRustRootOwners = true,
    rustRootOwnerOverrides = null,
    rustRootContracts = RUST_ROOT_CONTRACTS,
    enforceFrontendBuildContracts = true,
    frontendBuildContractOverrides = null,
    workflowSourceOverrides = null,
  } = {},
) {
  repoRoot = fs.realpathSync(repoRoot);
  const queued = [
    ...yamlFilesBelow(path.join(repoRoot, ".github", "workflows")),
    ...yamlFilesBelow(path.join(repoRoot, ".github", "actions")),
  ];
  const seen = new Set();
  const failures = [];
  let externalReferences = 0;

  if (enforceFrontendBuildContracts) {
    failures.push(
      ...frontendBuildContractFailures(
        repoRoot,
        frontendBuildContractOverrides,
      ),
    );
  }

  if (enforceRustRootOwners) {
    failures.push(...rustRootOwnershipFailures(rustRootContracts));
    for (const contract of rustRootContracts) {
      const owner = path.join(repoRoot, contract.workflow);
      const overridden = rustRootOwnerOverrides?.has(contract.workflow);
      if (!overridden && !fs.existsSync(owner)) {
        failures.push(
          `${contract.root}/ owning workflow is missing: ${contract.workflow}`,
        );
        continue;
      }
      const ownerSource = overridden
        ? rustRootOwnerOverrides.get(contract.workflow)
        : fs.readFileSync(owner, "utf8");
      if (ownerSource === null) {
        failures.push(
          `${contract.root}/ owning workflow is missing: ${contract.workflow}`,
        );
        continue;
      }
      failures.push(
        ...rustRootWorkflowFailures(
          contract.workflow,
          ownerSource.split(/\r?\n/),
          contract,
        ),
      );
    }
  }

  while (queued.length) {
    const file = queued.shift();
    const canonical = fs.realpathSync(file);
    if (seen.has(canonical)) continue;
    seen.add(canonical);

    const relativeFile = path.relative(repoRoot, file);
    const normalizedRelativeFile = relativeFile.split(path.sep).join("/");
    const workflowSource = workflowSourceOverrides?.has(normalizedRelativeFile)
      ? workflowSourceOverrides.get(normalizedRelativeFile)
      : fs.readFileSync(file, "utf8");
    const lines = workflowSource.split(/\r?\n/);
    failures.push(...ubuntuRunnerLabelFailures(relativeFile, lines));
    if (normalizedRelativeFile === REQUIRED_WORKFLOW_PATH) {
      failures.push(...gatePolicyFailures(repoRoot, relativeFile, lines));
    }
    if (normalizedRelativeFile === REQUIRED_CLASSIC_WORKFLOW_PATH) {
      failures.push(
        ...requiredClassicFrontendAuditFailures(relativeFile, lines),
      );
    }
    for (const [index, line] of lines.entries()) {
      const parsed = usesFromLine(line);
      if (!parsed) continue;
      const location = `${relativeFile}:${index + 1}`;
      if (parsed.error) {
        failures.push(`${location}: ${parsed.error}`);
        continue;
      }

      const reference = parsed.ref;
      if (reference.startsWith("./")) {
        const target = localTarget(repoRoot, reference);
        if (target.error) failures.push(`${location}: ${target.error}`);
        else queued.push(target.file);
        continue;
      }

      externalReferences += 1;
      const external = reference.match(EXTERNAL_USES);
      if (!external) {
        failures.push(
          `${location}: invalid external \`uses:\` reference: ${reference}`,
        );
      } else if (!FULL_COMMIT_SHA.test(external[1])) {
        failures.push(
          `${location}: external \`uses:\` reference must end in a full lowercase 40-character commit SHA: ${reference}`,
        );
      } else if (!parsed.provenance) {
        failures.push(
          `${location}: commit-pinned external \`uses:\` reference needs a nonempty trailing version/provenance comment: ${reference}`,
        );
      }
    }
  }

  return {
    externalReferences,
    failures,
    scannedFiles: seen.size,
  };
}

function writeFixture(root, relative, contents) {
  const destination = path.join(root, relative);
  fs.mkdirSync(path.dirname(destination), { recursive: true });
  fs.writeFileSync(destination, contents);
}

function runRustRootWorkflowMutationTests(repoRoot) {
  let cases = 0;

  // Enter through the same default-enabled repository scan as live mode.  The
  // detailed controls below deliberately inject owner policy, so they cannot
  // prove that the production entry point retains its default enforcement.
  const productionContract = RUST_ROOT_CONTRACTS[0];
  const productionSource = fs.readFileSync(
    path.join(repoRoot, productionContract.workflow),
    "utf8",
  );
  const productionMutant = productionSource.replace(
    "        run: scripts/check-rust-fmt.sh --root wallet",
    "        run: scripts/check-rust-fmt.sh --root rs",
  );
  if (productionMutant === productionSource) {
    throw new Error("live Rust-root owner scan: mutation target was not found");
  }
  const productionFailures = scanRepository(repoRoot, {
    rustRootOwnerOverrides: new Map([
      [productionContract.workflow, productionMutant],
    ]),
  }).failures;
  const productionNeedle =
    "wallet/ owner job rust_fmt must run exactly one unconditional";
  if (
    !productionFailures.some((failure) => failure.includes(productionNeedle))
  ) {
    throw new Error(
      `live Rust-root owner scan: expected ${JSON.stringify(productionNeedle)}, got ${productionFailures.join("; ")}`,
    );
  }
  console.log(
    "self-test: live repository scan enforces its default Rust-root owner policy: passed",
  );
  cases += 1;

  const assertOwnershipFailure = (name, contracts, needle) => {
    const failures = scanRepository(repoRoot, {
      rustRootContracts: contracts,
    }).failures;
    if (!failures.some((failure) => failure.includes(needle))) {
      throw new Error(
        `${name}: expected ${JSON.stringify(needle)}, got ${failures.join("; ")}`,
      );
    }
    console.log(`self-test: ${name}: passed`);
    cases += 1;
  };
  assertOwnershipFailure(
    "Rust-root registry rejects a missing owner",
    RUST_ROOT_CONTRACTS.slice(0, 1),
    "cover exactly",
  );
  assertOwnershipFailure(
    "Rust-root registry rejects a duplicate owner workflow",
    RUST_ROOT_CONTRACTS.map((contract, index) =>
      index === 1
        ? { ...contract, workflow: RUST_ROOT_CONTRACTS[0].workflow }
        : contract,
    ),
    "one-to-one",
  );
  assertOwnershipFailure(
    "Rust-root registry rejects a substituted root",
    RUST_ROOT_CONTRACTS.map((contract, index) =>
      index === 1 ? { ...contract, root: "third" } : contract,
    ),
    "cover exactly",
  );

  const jobSlice = (source, jobId) => {
    const start = source.indexOf(`\n  ${jobId}:`);
    if (start < 0) return null;
    const nextJob = /\n  [A-Za-z0-9_-]+:\s*(?:\n|$)/g;
    nextJob.lastIndex = start + 1;
    const match = nextJob.exec(source);
    return { start, end: match ? match.index : source.length };
  };
  const mutateJob = (source, jobId, target, replacement) => {
    const slice = jobSlice(source, jobId);
    if (!slice) return source;
    const body = source.slice(slice.start, slice.end);
    const changed = body.replace(target, replacement);
    return source.slice(0, slice.start) + changed + source.slice(slice.end);
  };
  const parkPrimarySelector = (source, contract) => {
    const slice = jobSlice(source, "changes");
    if (!slice) return source;
    const body = source.slice(slice.start, slice.end);
    const marker = '            case "$file" in';
    const endMarker = "            esac";
    let start = body.indexOf(marker);
    let end;
    while (start >= 0) {
      const endStart = body.indexOf(endMarker, start);
      if (endStart < 0) return source;
      end = endStart + endMarker.length;
      if (body.slice(start, end).includes(`${contract.selectorOutput}=true`)) break;
      start = body.indexOf(marker, end);
    }
    if (start < 0) return source;
    const primary = body.slice(start, end);
    const parked = [
      "            if false; then",
      primary,
      "            fi",
      '            case "${file}" in',
      `              ${contract.root}/known/*)`,
      `                ${contract.selectorOutput}=true`,
      "                ;;",
      "            esac",
    ].join("\n");
    const changed = body.slice(0, start) + parked + body.slice(end);
    return source.slice(0, slice.start) + changed + source.slice(slice.end);
  };
  const assertWorkflowFailure = (contract, source, name, mutate, needle) => {
    const changed = mutate(source);
    if (changed === source)
      throw new Error(`${name}: mutation target was not found`);
    const failures = scanRepository(repoRoot, {
      rustRootOwnerOverrides: new Map([[contract.workflow, changed]]),
    }).failures;
    if (!failures.some((failure) => failure.includes(needle))) {
      throw new Error(
        `${name}: expected ${JSON.stringify(needle)}, got ${failures.join("; ")}`,
      );
    }
    console.log(`self-test: ${name}: passed`);
    cases += 1;
  };

  for (const contract of RUST_ROOT_CONTRACTS) {
    const source = fs.readFileSync(
      path.join(repoRoot, contract.workflow),
      "utf8",
    );
    const baseline = rustRootWorkflowFailures(
      contract.workflow,
      source.split(/\r?\n/),
      contract,
    );
    if (baseline.length) {
      throw new Error(
        `${contract.root}/ owner is not a valid mutation base: ${baseline.join("; ")}`,
      );
    }

    if (contract.root === "wallet") {
      const futureDependency = "wallet/e2e2z/src/future-native-input.tsx";
      const findings = rustRootWorkflowFailures(contract.workflow, source.split(/\r?\n/),
        contract, [futureDependency]);
      if (!findings.some((finding) => finding.includes(`Rust selector must preserve embedded input ${futureDependency}`))) {
        throw new Error("future Rust-embedded frontend source escaped selector validation");
      }
      console.log("self-test: future Rust-embedded frontend input cannot silently skip native jobs: passed");
      cases += 1;
      const futureProducerDependency = "ts/free2z/producer/src/future-native-input.ts";
      const producerFindings = rustRootWorkflowFailures(contract.workflow, source.split(/\r?\n/),
        contract, [futureProducerDependency]);
      if (!producerFindings.some((finding) => finding.includes(`Rust selector must preserve embedded input ${futureProducerDependency}`))) {
        throw new Error("future Rust-embedded shared producer source escaped selector validation");
      }
      console.log("self-test: future Rust-embedded shared producer input cannot silently skip native jobs: passed");
      cases += 1;
    }

    const ownerPrefix = `${contract.root}/ owner`;
    assertWorkflowFailure(
      contract,
      source,
      `${contract.root}/ rejects deleting its owner workflow`,
      () => null,
      `${contract.root}/ owning workflow is missing`,
    );
    assertWorkflowFailure(
      contract,
      source,
      `${contract.root}/ rejects deleting the live toolchain verdict`,
      (value) => value.replace("        scripts/check-rust-toolchain.sh\n", ""),
      `${ownerPrefix} must run one unconditional`,
    );
    for (const [description, from, to] of [
      ["missing", "      - name: Verify project namespace ownership", "      - name: Removed namespace check"],
      ["conditional", "      - name: Verify project namespace ownership", "      - name: Verify project namespace ownership\n        if: false"],
      ["soft-failing", "      - name: Verify project namespace ownership", "      - name: Verify project namespace ownership\n        continue-on-error: true"],
      ["self-test-only", "          node scripts/check-project-namespaces.mjs\n", "          true\n"],
    ]) {
      assertWorkflowFailure(contract, source,
        `${contract.root}/ rejects a ${description} namespace guard`,
        (value) => value.replace(from, to),
        `${ownerPrefix} must run one unconditional namespace self-test and live verdict`);
    }
    assertWorkflowFailure(
      contract,
      source,
      `${contract.root}/ rejects a dead toolchain guard`,
      (value) =>
        value.replace(
          "      - name: Verify the Rust toolchain pin has not drifted",
          "      - name: Verify the Rust toolchain pin has not drifted\n        if: false",
        ),
      `${ownerPrefix} must run one unconditional`,
    );
    assertWorkflowFailure(
      contract,
      source,
      `${contract.root}/ rejects a soft-failing toolchain guard`,
      (value) =>
        value.replace(
          "      - name: Verify the Rust toolchain pin has not drifted",
          "      - name: Verify the Rust toolchain pin has not drifted\n        continue-on-error: true",
        ),
      `${ownerPrefix} must run one unconditional`,
    );
    assertWorkflowFailure(
      contract,
      source,
      `${contract.root}/ rejects a renamed selector step id`,
      (value) =>
        mutateJob(
          value,
          "changes",
          `        id: ${contract.selectorId}`,
          "        id: renamed_filter",
        ),
      `${ownerPrefix} must retain one live`,
    );
    for (const { name } of contract.selectorOutputs) {
      const publication = `      ${name}: \${{ steps.${contract.selectorId}.outputs.${name} }}`;
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/ rejects renaming published selector output ${name}`,
        (value) =>
          mutateJob(
            value,
            "changes",
            publication,
            `      renamed_${name}: \${{ steps.${contract.selectorId}.outputs.${name} }}`,
          ),
        `${contract.root}/ changes must publish exactly`,
      );
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/ rejects repointing published selector output ${name}`,
        (value) =>
          mutateJob(
            value,
            "changes",
            publication,
            `      ${name}: \${{ steps.${contract.selectorId}.outputs.missing_${name} }}`,
          ),
        `${contract.root}/ changes must publish exactly`,
      );
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/ rejects duplicate published selector output ${name}`,
        (value) =>
          mutateJob(
            value,
            "changes",
            publication,
            `${publication}\n${publication}`,
        ),
        `duplicate ${contract.root}/ changes outputs entry ${name}`,
      );
      const failOpenVouch = `            echo "${name}=true" >> "$GITHUB_OUTPUT"`;
      const failOpenNeedle =
        name === contract.selectorOutput
          ? `${ownerPrefix} selector must fail open to its full gate when no usable base commit exists`
          : `${ownerPrefix} selector output ${name} must fail open to its full gate when no usable base commit exists`;
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/ rejects a false ${name} output for an unusable base`,
        (value) =>
          mutateJob(
            value,
            "changes",
            failOpenVouch,
            `            echo "${name}=false" >> "$GITHUB_OUTPUT"`,
          ),
        failOpenNeedle,
      );
    }
    assertWorkflowFailure(
      contract,
      source,
      `${contract.root}/ rejects a line-delimited real Git diff`,
      (value) =>
        mutateJob(
          value,
          "changes",
          "git diff --name-only -z --no-renames",
          "git diff --name-only --no-renames",
        ),
      `${ownerPrefix} selector must actively select`,
    );
    assertWorkflowFailure(
      contract,
      source,
      `${contract.root}/ rejects a line-delimited diff consumer`,
      (value) =>
        mutateJob(
          value,
          "changes",
          "while IFS= read -r -d '' file; do",
          "while IFS= read -r file; do",
      ),
      `${ownerPrefix} selector must actively select`,
    );
    assertWorkflowFailure(
      contract,
      source,
      `${contract.root}/ rejects an inverted real Git diff-failure guard`,
      (value) =>
        mutateJob(
          value,
          "changes",
          "if ! git diff --name-only -z --no-renames",
          "if git diff --name-only -z --no-renames",
        ),
      `${ownerPrefix} selector must fail open`,
    );
    if (contract.root !== "wallet") {
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/ rejects a narrowed root selector`,
        (value) =>
          mutateJob(
            value,
            "changes",
            `${contract.root}/*|`,
            `${contract.root}/known/*|`,
          ),
        `${ownerPrefix} selector must actively select`,
      );
    }
    if (contract.root === "rs") {
      const additionalProbePaths = contract.selectorOutputs.find(
        ({ name }) => name === contract.selectorOutput,
      )?.additionalProbePaths ?? [];
      for (const probePath of additionalProbePaths) {
        assertWorkflowFailure(
          contract,
          source,
          `${contract.root}/ rejects dropping selector coverage for ${probePath}`,
          (value) =>
            mutateJob(
              value,
              "changes",
              probePath.startsWith("docs/free2z/messaging/")
                ? "docs/free2z/messaging/*|"
                : probePath.startsWith("docs/free2z/sdk/spec/")
                  ? "docs/free2z/sdk/spec/*|"
                  : `${probePath}|`,
              "",
            ),
          `${ownerPrefix} selector must actively select`,
        );
      }
      assertWorkflowFailure(
        contract,
        source,
        "rs rejects narrowing AKD documentation coverage to KT and benchmark only",
        (value) =>
          mutateJob(
            value,
            "changes",
            "docs/free2z/messaging/*|",
            "docs/free2z/messaging/KT.md|docs/free2z/messaging/evidence/akd-benchmark.json|",
          ),
        `${ownerPrefix} selector must actively select`,
      );
    }
    assertWorkflowFailure(
      contract,
      source,
      `${contract.root}/ rejects a dead broad selector beside a narrowed live selector`,
      (value) => parkPrimarySelector(value, contract),
      `${ownerPrefix} selector must actively select`,
    );
    if (contract.root === "wallet") {
      const producerGuard =
        '            if [[ "$file" == ts/free2z/producer/* ]]; then\n' +
        '              surfaces=true\n' +
        '              continue\n' +
        '            fi\n';
      for (const [description, replacement, needle] of [
        ["deleting shared producer coverage", "",
          'must leave surfaces true for "ts/free2z/producer/src/client.ts"'],
        ["dropping the shared producer surfaces output",
          producerGuard.replace("              surfaces=true\n", ""),
          'must leave surfaces true for "ts/free2z/producer/src/client.ts"'],
        ["narrowing shared producer coverage to one current file",
          producerGuard.replace("producer/*", "producer/src/panel.ts"),
          'must leave surfaces true for "ts/free2z/producer/src/client.ts"'],
        ["broadening shared producer coverage to unrelated web sources",
          producerGuard.replace("producer/*", "*"),
          'must leave surfaces false for unrelated input "ts/free2z/producer-sibling.ts"'],
        ["selecting native jobs for shared producer source",
          producerGuard.replace("surfaces=true", "surfaces=true\n              rust=true"),
          'must leave rust false for "ts/free2z/producer/src/client.ts"'],
        ["letting shared producer source skip a later native change",
          producerGuard.replace("continue", "break"),
          'must leave rust true for "ts/free2z/producer/src/client.ts'],
      ]) {
        assertWorkflowFailure(contract, source, `wallet/ rejects ${description}`,
          (value) => mutateJob(value, "changes", producerGuard, replacement), needle);
      }
      for (const job of ["sdk_native", "sdk_mobile"]) {
        assertWorkflowFailure(
          contract,
          source,
          `wallet/ ${job} cannot follow the frontend selector`,
          (value) => mutateJob(value, job,
            "if: needs.changes.outputs.rust == 'true'",
            "if: needs.changes.outputs.zuuli == 'true'"),
          `Rust job ${job} must use its exact Rust selector`,
        );
      }
      const selectorPatternMutations = [
        [
          "wallet Rust source selector",
          "wallet/*.rs|",
          "",
          "must actively select \"wallet/ordinary.rs\"",
        ],
        [
          "wallet Rust source selector",
          "wallet/*.rs|",
          "wallet/*|",
          'must leave zuuli false for unrelated input "wallet/README.md"',
        ],
        [
          "wallet root Cargo manifest selector",
          "wallet/Cargo.toml|",
          "",
          "must actively select \"wallet/Cargo.toml\"",
        ],
        [
          "wallet root Cargo manifest selector",
          "wallet/Cargo.toml|",
          "wallet/*|",
          'must leave zuuli false for unrelated input "wallet/README.md"',
        ],
        [
          "wallet nested Cargo manifest selector",
          "wallet/*/Cargo.toml|",
          "",
          "must actively select \"wallet/nested/future/Cargo.toml\"",
        ],
        [
          "wallet nested Cargo manifest selector",
          "wallet/*/Cargo.toml|",
          "wallet/*|",
          'must leave zuuli false for unrelated input "wallet/README.md"',
        ],
        [
          "messaging client-contract selector",
          "docs/free2z/messaging/CLIENT-CONTRACT.md|",
          "",
          'must actively select "docs/free2z/messaging/CLIENT-CONTRACT.md"',
        ],
        [
          "messaging wire-contract selector",
          "docs/free2z/messaging/WIRE.md|",
          "",
          'must actively select "docs/free2z/messaging/WIRE.md"',
        ],
      ];
      assertWorkflowFailure(contract, source,
        "wallet/ rejects excusing the Rust-embedded TypeScript bridge",
        (value) => mutateJob(value, "changes",
          'if [[ "$file" == wallet/e2e2z/src/lib/messaging/bridge.ts ]]; then',
          'if false; then'),
        'must actively select "wallet/e2e2z/src/lib/messaging/bridge.ts"');
      assertWorkflowFailure(contract, source,
        "wallet/ rejects excusing all unknown native inputs",
        (value) => mutateJob(value, "changes", '            rust_excused=false',
          '            rust_excused=true'),
        'selector output rust must actively select');
      // #1785's CI-policy carve-out is an exact-path list. Widening it to a
      // glob, or to anything a Rust/native job actually builds from, must be
      // red: these are the ways a platform-breaking change could skip.
      for (const [label, widened, needle] of [
        ["every script", "scripts/*", 'must leave rust true for "scripts/check-zuuli-android-gate.mjs"'],
        ["the required workflow", ".github/workflows/zuuli.yml",
          'selector output rust must actively select ".github/workflows/zuuli.yml"'],
        ["every workflow", ".github/workflows/*",
          'selector output rust must actively select ".github/workflows/zuuli.yml"'],
        ["a Rust script", "scripts/check-rust-clippy.sh",
          'selector output rust must actively select "scripts/check-rust-clippy.sh"'],
        ["the Rust cache action", ".github/actions/zuuli-rust-cache/*",
          'selector output rust must actively select ".github/actions/zuuli-rust-cache/action.yml"'],
        ["the toolchain pin", "rust-toolchain.toml",
          'selector output rust must actively select "rust-toolchain.toml"'],
        ["the Apple project", "wallet/zuuli/src-tauri/gen/apple/*",
          'selector output rust must actively select "wallet/zuuli/src-tauri/gen/apple/project.yml"'],
        ["wallet Rust sources", "wallet/*",
          'selector output rust must actively select "wallet/ordinary.rs"'],
      ]) {
        assertWorkflowFailure(contract, source,
          `wallet/ rejects widening the CI-policy carve-out to ${label}`,
          (value) => mutateJob(value, "changes", "              scripts/check-ci-trust.mjs|scripts/ci-trust-bootstrap.mjs|",
            `              ${widened}|scripts/check-ci-trust.mjs|scripts/ci-trust-bootstrap.mjs|`),
          needle);
      }
      assertWorkflowFailure(contract, source,
        "wallet/ rejects a carve-out that excuses the selector's whole change set",
        (value) => mutateJob(value, "changes", "              scripts/check-ci-trust.mjs|scripts/ci-trust-bootstrap.mjs|",
          "              *|scripts/check-ci-trust.mjs|scripts/ci-trust-bootstrap.mjs|"),
        'selector output rust must actively select');
      assertWorkflowFailure(contract, source,
        "wallet/ rejects running native jobs on ordinary TSX",
        (value) => mutateJob(value, "changes", '[[ "$rust_excused" == true ]] || rust=true',
          '[[ "$rust_excused" == true ]] || rust=true\n                rust=true'),
        'must leave rust false');
      // The markdown-only guard is a *negative* selector: it exists to keep
      // `wallet/zuuli/*`, `wallet/free2z/*` and `wallet/e2e2z/*` from dragging
      // prose into the native matrix. Its failure directions are deleting the
      // guard, dropping one application's clause from it, and narrowing a
      // clause to the top level, so all three are exercised against the live
      // workflow — once per application clause.
      assertWorkflowFailure(
        contract,
        source,
        "wallet/ rejects deleting the application markdown-only guard",
        (value) =>
          mutateJob(
            value,
            "changes",
            '            if [[ "$file" == wallet/zuuli/*.md ||\n' +
              '                  "$file" == wallet/free2z/*.md ||\n' +
              '                  "$file" == wallet/e2e2z/*.md ]]; then\n' +
              "              continue\n" +
              "            fi\n",
            "",
          ),
        'must leave zuuli false for unrelated input "wallet/zuuli/STATUS.md"',
      );
      assertWorkflowFailure(
        contract,
        source,
        "wallet/ rejects dropping wallet/free2z from the markdown-only guard",
        (value) =>
          mutateJob(
            value,
            "changes",
            '                  "$file" == wallet/free2z/*.md ||\n',
            "",
          ),
        'must leave zuuli false for unrelated input "wallet/free2z/README.md"',
      );
      assertWorkflowFailure(
        contract,
        source,
        "wallet/ rejects dropping wallet/e2e2z from the markdown-only guard",
        (value) =>
          mutateJob(
            value,
            "changes",
            '                  "$file" == wallet/free2z/*.md ||\n' +
              '                  "$file" == wallet/e2e2z/*.md ]]; then\n',
            '                  "$file" == wallet/free2z/*.md ]]; then\n',
          ),
        'must leave zuuli false for unrelated input "wallet/e2e2z/README.md"',
      );
      for (const app of ["zuuli", "free2z", "e2e2z"]) {
        assertWorkflowFailure(
          contract,
          source,
          `wallet/ rejects a wallet/${app} markdown-only clause that misses nested prose`,
          (value) =>
            mutateJob(
              value,
              "changes",
              `"$file" == wallet/${app}/*.md`,
              `"$file" == wallet/${app}/${app === "zuuli" ? "STATUS" : "README"}.md`,
            ),
          `must leave zuuli false for unrelated input "wallet/${app}/docs/${app === "zuuli" ? "e2ee/" : ""}notes.md"`,
        );
      }
      // The #949 frontend-test guard is the second negative selector in this
      // step, and the more dangerous one: markdown genuinely cannot affect a
      // Rust build, whereas a `tests/` glob one character too wide takes the
      // whole native matrix off a Rust integration test. Its failure directions
      // are deleting it, widening it past `src`/`tests` into `src-tauri`,
      // dropping an application, extending it to wallet/zuuli, and severing the
      // surfaces output it exists to feed — all exercised against the live
      // workflow.
      assertWorkflowFailure(
        contract,
        source,
        "wallet/ rejects deleting the frontend-test guard",
        (value) =>
          mutateJob(
            value,
            "changes",
            '            if [[ "$file" == wallet/free2z/tests/* ||\n' +
              '                  "$file" == wallet/e2e2z/tests/* ||\n' +
              '                  "$file" == wallet/free2z/src/*.test.ts ||\n' +
              '                  "$file" == wallet/free2z/src/*.test.tsx ||\n' +
              '                  "$file" == wallet/e2e2z/src/*.test.ts ||\n' +
              '                  "$file" == wallet/e2e2z/src/*.test.tsx ]]; then\n' +
              "              surfaces=true\n" +
              "              continue\n" +
              "            fi\n",
            "",
          ),
        'must leave zuuli false for "wallet/free2z/tests/search.pw.ts"',
      );
      assertWorkflowFailure(
        contract,
        source,
        "wallet/ rejects a frontend-test guard widened into src-tauri/tests",
        (value) =>
          mutateJob(
            value,
            "changes",
            '"$file" == wallet/free2z/tests/*',
            '"$file" == wallet/free2z/*tests/*',
          ),
        'must leave zuuli true for "wallet/free2z/src-tauri/tests/http_scope.rs"',
      );
      assertWorkflowFailure(
        contract,
        source,
        "wallet/ rejects a frontend-test guard widened into src-tauri/src",
        (value) =>
          mutateJob(
            value,
            "changes",
            '"$file" == wallet/free2z/src/*.test.ts ',
            '"$file" == wallet/free2z/src* ',
          ),
        'must leave zuuli true for "wallet/free2z/src-tauri/src/http.test.ts"',
      );
      assertWorkflowFailure(
        contract,
        source,
        "wallet/ rejects dropping wallet/e2e2z from the frontend-test guard",
        (value) =>
          mutateJob(
            value,
            "changes",
            '                  "$file" == wallet/e2e2z/tests/* ||\n',
            "",
          ),
        'must leave zuuli false for "wallet/e2e2z/tests/enrollment-gap.pw.ts"',
      );
      assertWorkflowFailure(
        contract,
        source,
        "wallet/ rejects extending the frontend-test guard to wallet/zuuli",
        (value) =>
          mutateJob(
            value,
            "changes",
            '            if [[ "$file" == wallet/free2z/tests/* ||\n',
            '            if [[ "$file" == wallet/zuuli/tests/* ||\n' +
              '                  "$file" == wallet/free2z/tests/* ||\n',
          ),
        'must actively select "wallet/zuuli/tests/viewport.pw.ts"',
      );
      assertWorkflowFailure(
        contract,
        source,
        "wallet/ rejects a frontend-test guard that selects nothing at all",
        (value) =>
          mutateJob(value, "changes", "              surfaces=true\n              continue\n", "              continue\n"),
        'must leave surfaces true for "wallet/free2z/tests/search.pw.ts"',
      );
      assertWorkflowFailure(
        contract,
        source,
        "wallet/ rejects severing surfaces from the full-gate selector",
        (value) =>
          mutateJob(
            value,
            "changes",
            '          if [[ "$zuuli" == true ]]; then\n            surfaces=true\n          fi\n',
            "",
          ),
        'owner selector output surfaces must actively select "wallet/ordinary.rs"',
      );
      for (const [guard, target, replacement, needle] of
        selectorPatternMutations) {
        const action = replacement ? "broadened" : "removed";
        assertWorkflowFailure(
          contract,
          source,
          `${contract.root}/ rejects a ${action} ${guard}`,
          (value) => mutateJob(value, "changes", target, replacement),
          needle,
        );
      }
    }
    const outputVouch = `          echo "${contract.selectorOutput}=$${contract.selectorOutput}" >> "$GITHUB_OUTPUT"`;
    assertWorkflowFailure(
      contract,
      source,
      `${contract.root}/ rejects a selector that exits after writing its vouch`,
      (value) =>
        mutateJob(
          value,
          "changes",
          outputVouch,
          `${outputVouch}\n          false`,
        ),
      `${ownerPrefix} selector must actively select`,
    );
    assertWorkflowFailure(
      contract,
      source,
      `${contract.root}/ rejects a true selector output overwritten false`,
      (value) =>
        mutateJob(
          value,
          "changes",
          outputVouch,
          `${outputVouch}\n          echo "${contract.selectorOutput}=false" >> "$GITHUB_OUTPUT"`,
        ),
      `${ownerPrefix} selector must actively select`,
    );
    for (const { name } of contract.selectorOutputs) {
      if (name === contract.selectorOutput) continue;
      const additionalVouch = `          echo "${name}=$${name}" >> "$GITHUB_OUTPUT"`;
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/ rejects a true ${name} output overwritten false`,
        (value) =>
          mutateJob(
            value,
            "changes",
            additionalVouch,
            `${additionalVouch}\n          echo "${name}=false" >> "$GITHUB_OUTPUT"`,
          ),
        `${ownerPrefix} selector output ${name} must actively select`,
      );
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/ rejects a true ${name} heredoc output overwritten false`,
        (value) =>
          mutateJob(
            value,
            "changes",
            additionalVouch,
            `${additionalVouch}\n          echo '${name}<<OVERRIDE' >> "$GITHUB_OUTPUT"\n          echo false >> "$GITHUB_OUTPUT"\n          echo OVERRIDE >> "$GITHUB_OUTPUT"`,
          ),
        `${ownerPrefix} selector output ${name} must actively select`,
      );
    }

    for (const [jobId, stepName, command] of contract.jobs) {
      const exactIf = `    if: needs.changes.outputs.${contract.jobSelectorOutput ?? contract.selectorOutput} == 'true'`;
      const verdictNeedle = `${ownerPrefix} job ${jobId} must run exactly one`;
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/${jobId} rejects selector bypass`,
        (value) => mutateJob(value, jobId, exactIf, "    if: true"),
        `${ownerPrefix} job ${jobId} must run exactly when`,
      );
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/${jobId} rejects job-level soft failure`,
        (value) =>
          mutateJob(
            value,
            jobId,
            `  ${jobId}:`,
            `  ${jobId}:\n    continue-on-error: true`,
          ),
        `${ownerPrefix} job ${jobId} cannot soft-fail`,
      );
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/${jobId} rejects deleting its live verdict`,
        (value) =>
          mutateJob(
            value,
            jobId,
            `        run: ${command}`,
            "        run: echo checked",
          ),
        verdictNeedle,
      );
      const otherRoot = contract.root === "wallet" ? "rs" : "wallet";
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/${jobId} rejects a wrong-root verdict`,
        (value) =>
          mutateJob(
            value,
            jobId,
            `        run: ${command}`,
            `        run: ${command.replace(`--root ${contract.root}`, `--root ${otherRoot}`)}`,
          ),
        verdictNeedle,
      );
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/${jobId} rejects a dead live verdict`,
        (value) =>
          mutateJob(
            value,
            jobId,
            `      - name: ${stepName}`,
            `      - name: ${stepName}\n        if: false`,
          ),
        verdictNeedle,
      );
      assertWorkflowFailure(
        contract,
        source,
        `${contract.root}/${jobId} rejects a soft-failing live verdict`,
        (value) =>
          mutateJob(
            value,
            jobId,
            `      - name: ${stepName}`,
            `      - name: ${stepName}\n        continue-on-error: true`,
          ),
        verdictNeedle,
      );
    }
    if (contract.root === "rs") {
      for (const [stepName, command, needsToken] of [
        ["Mutation-test AKD documentation evidence", "node scripts/free2z/check-akd-doc-evidence.mjs --self-test", true],
        ["Verify AKD documentation against locked executable evidence", "node scripts/free2z/check-akd-doc-evidence.mjs", true],
        ["Mutation-test repeated tree-head agreement", "node scripts/free2z/check-kt-sth-repeat-agreement.mjs --self-test", false],
        ["Verify repeated tree-head spec and runtime agreement", "node scripts/free2z/check-kt-sth-repeat-agreement.mjs", false],
      ]) {
        const needle = "rs owner job rs_test must run exactly one unconditional";
        const stepWithToken = `      - name: ${stepName}\n        env:\n          GITHUB_TOKEN: \${{ github.token }}\n        run: ${command}`;
        const stepWithoutToken = `      - name: ${stepName}\n        run: ${command}`;
        assertWorkflowFailure(
          contract,
          source,
          `rs/rs_test rejects deleting ${stepName}`,
          (value) => mutateJob(value, "rs_test", `        run: ${command}`, "        run: echo skipped"),
          needle,
        );
        assertWorkflowFailure(
          contract,
          source,
          `rs/rs_test rejects parking ${stepName}`,
          (value) => mutateJob(value, "rs_test", `      - name: ${stepName}`, `      - name: ${stepName}\n        if: false`),
          needle,
        );
        assertWorkflowFailure(
          contract,
          source,
          `rs/rs_test rejects soft-failing ${stepName}`,
          (value) => mutateJob(value, "rs_test", `      - name: ${stepName}`, `      - name: ${stepName}\n        continue-on-error: true`),
          needle,
        );
        if (needsToken) {
          assertWorkflowFailure(
            contract,
            source,
            `rs/rs_test rejects unauthenticated ${stepName}`,
            (value) => mutateJob(value, "rs_test", stepWithToken, stepWithoutToken),
            needle,
          );
          assertWorkflowFailure(
            contract,
            source,
            `rs/rs_test rejects a substituted token for ${stepName}`,
            (value) => mutateJob(
              value,
              "rs_test",
              stepWithToken,
              stepWithToken.replace("\${{ github.token }}", "untrusted"),
            ),
            needle,
          );
        } else {
          assertWorkflowFailure(
            contract,
            source,
            `rs/rs_test rejects unnecessary credentials for ${stepName}`,
            (value) => mutateJob(value, "rs_test", stepWithoutToken, stepWithToken),
            needle,
          );
        }
      }
      for (const [stepName, command] of [
        [
          "Prove the crypto KAT suite rejects a corrupted standard vector",
          "scripts/check-crypto-kats.sh --self-test",
        ],
        ["Run the permanent crypto known-answer suite", "scripts/check-crypto-kats.sh"],
      ]) {
        const needle = "rs owner job rs_test must run exactly one unconditional";
        assertWorkflowFailure(
          contract,
          source,
          `rs/rs_test rejects deleting ${stepName}`,
          (value) =>
            mutateJob(value, "rs_test", `        run: ${command}`, "        run: echo skipped"),
          needle,
        );
        assertWorkflowFailure(
          contract,
          source,
          `rs/rs_test rejects parking ${stepName}`,
          (value) =>
            mutateJob(
              value,
              "rs_test",
              `      - name: ${stepName}`,
              `      - name: ${stepName}\n        if: false`,
            ),
          needle,
        );
        assertWorkflowFailure(
          contract,
          source,
          `rs/rs_test rejects soft-failing ${stepName}`,
          (value) =>
            mutateJob(
              value,
              "rs_test",
              `      - name: ${stepName}`,
              `      - name: ${stepName}\n        continue-on-error: true`,
            ),
          needle,
        );
      }

      const armKatNeedle = "rs_crypto_kat_arm must match the required native ARM64/NEON KAT contract";
      assertWorkflowFailure(
        contract,
        source,
        "rs workflow rejects replacing the native ARM64 runner",
        (value) => mutateJob(value, "rs_crypto_kat_arm", "    runs-on: ubuntu-24.04-arm", "    runs-on: ubuntu-latest"),
        armKatNeedle,
      );
      assertWorkflowFailure(
        contract,
        source,
        "rs workflow rejects detaching ARM KATs from the shared rs graph selector",
        (value) => mutateJob(value, "rs_crypto_kat_arm", "    if: needs.changes.outputs.rs == 'true'", "    if: false"),
        armKatNeedle,
      );
      assertWorkflowFailure(
        contract,
        source,
        "rs workflow rejects deleting the ARM KAT vector mutation control",
        (value) => mutateJob(value, "rs_crypto_kat_arm", "        run: scripts/check-crypto-kats.sh --self-test", "        run: echo skipped"),
        armKatNeedle,
      );
      assertWorkflowFailure(
        contract,
        source,
        "rs workflow rejects deleting the ARM artifact verifier self-test",
        (value) => mutateJob(value, "rs_crypto_kat_arm", "        run: node scripts/check-crypto-kat-arm.mjs --self-test", "        run: echo skipped"),
        armKatNeedle,
      );
      assertWorkflowFailure(
        contract,
        source,
        "rs workflow rejects deleting the libcrux NEON build evidence check",
        (value) => mutateJob(value, "rs_crypto_kat_arm", "        run: scripts/check-crypto-kats.sh --arm-native", "        run: echo skipped"),
        armKatNeedle,
      );
      assertWorkflowFailure(
        contract,
        source,
        "rs workflow rejects a gate that does not await the ARM KAT lane",
        (value) => mutateJob(value, "gate", "rs_crypto_kat_arm, rs_wasm", "rs_wasm"),
        "gate must await rs_crypto_kat_arm",
      );
    }
  }
  return cases;
}

function runWalletProjectDiscoveryTests(repoRoot) {
  const fixtureRoot = fs.mkdtempSync(
    path.join(os.tmpdir(), "wallet-workflow-project-discovery-"),
  );
  try {
    const walletRoot = path.join(fixtureRoot, "wallet");
    fs.mkdirSync(walletRoot, { recursive: true });
    for (const project of ["future-wallet", "shared", "zuuallet", "zuuli"]) {
      const projectRoot = path.join(walletRoot, project);
      fs.mkdirSync(path.join(projectRoot, "src"), { recursive: true });
      fs.writeFileSync(
        path.join(projectRoot, "package.json"),
        `${JSON.stringify({ name: project, private: true })}\n`,
      );
    }
    fs.mkdirSync(path.join(walletRoot, "documentation", "src"), {
      recursive: true,
    });
    const inputs = walletProjectBoundaryInputs(fixtureRoot);
    const expected = [
      "wallet/package.json",
      "wallet/package-lock.json",
      "wallet/future-wallet/*",
      "wallet/shared/*",
      "wallet/zuuallet/*",
      "wallet/zuuli/*",
    ];
    if (JSON.stringify(inputs) !== JSON.stringify(expected)) {
      throw new Error(
        `wallet project discovery population drifted: ${JSON.stringify(inputs)}`,
      );
    }
    console.log("self-test: future wallet source project joins selector population: passed");

    const relative = path.join(".github", "workflows", "zuuli.yml");
    const source = fs.readFileSync(path.join(repoRoot, relative), "utf8");
    const selectorFailures = (workflowSource) => {
      const lines = workflowSource.split(/\r?\n/);
      const failures = [];
      const changes = policyWorkflowJobs(relative, lines, failures).get("changes");
      if (!changes) {
        failures.push(`${relative}: required workflow must contain the changes job`);
        return failures;
      }
      failures.push(
        ...requiredWasmSelectorFailures(fixtureRoot, relative, lines, changes),
      );
      return failures;
    };
    const missing = selectorFailures(source);
    const needle =
      "ZUULI selector must run the project boundary for wallet/future-wallet/*";
    if (!missing.some((failure) => failure.includes(needle))) {
      throw new Error(
        `future wallet selector drift escaped policy: ${missing.join("; ") || "success"}`,
      );
    }
    console.log("self-test: future wallet without selector coverage is rejected: passed");

    const coveredSource = source.replace(
      "|wallet/shared/*",
      "|wallet/future-wallet/*|wallet/shared/*",
    );
    const covered = selectorFailures(coveredSource);
    if (covered.some((failure) => failure.includes(needle))) {
      throw new Error(`future wallet selector coverage was not recognized: ${covered.join("; ")}`);
    }
    console.log("self-test: future wallet exact selector coverage is recognized: passed");
    return 3;
  } finally {
    fs.rmSync(fixtureRoot, { recursive: true, force: true });
  }
}

function runWalletClippyCacheCoverageTests(repoRoot) {
  const relative = path.join(".github", "workflows", "zuuli.yml");
  const source = fs.readFileSync(path.join(repoRoot, relative), "utf8");
  const coverage = (workflowSource, workspaces) => {
    const lines = workflowSource.split(/\r?\n/);
    const failures = [];
    const jobs = policyWorkflowJobs(relative, lines, failures);
    return [
      ...failures,
      ...walletClippyCacheCoverageFailures(relative, lines, jobs, workspaces),
    ];
  };
  let count = 0;
  const expectFailure = (name, workflowSource, workspaces, needle) => {
    const failures = coverage(workflowSource, workspaces);
    if (!failures.some((failure) => failure.includes(needle))) {
      throw new Error(`${name} escaped policy: ${failures.join("; ") || "success"}`);
    }
    console.log(`self-test: wallet clippy cache coverage: ${name}: passed`);
    count += 1;
  };

  const discovered = discoverWalletClippyWorkspaces(repoRoot);
  if (JSON.stringify(discovered) !== JSON.stringify(CURRENT_WALLET_CLIPPY_WORKSPACES)) {
    throw new Error(`wallet clippy workspace discovery drifted: ${JSON.stringify(discovered)}`);
  }
  const clean = coverage(source, discovered);
  if (clean.length) {
    throw new Error(`current wallet clippy cache plan rejected: ${clean.join("; ")}`);
  }
  console.log("self-test: wallet clippy cache coverage: current plan accepted: passed");
  count += 1;

  const fixtureRoot = fs.mkdtempSync(path.join(os.tmpdir(), "wallet-clippy-cache-discovery-"));
  try {
    for (const relativeDir of [
      "wallet/new-app/src-tauri",
      "wallet/zuuli/node_modules/vendored",
      "wallet/zuuli/src-tauri/target/package/copy",
    ]) {
      fs.mkdirSync(path.join(fixtureRoot, relativeDir), { recursive: true });
      fs.writeFileSync(path.join(fixtureRoot, relativeDir, "Cargo.toml"), "[package]\n");
    }
    const fixtureFound = discoverWalletClippyWorkspaces(fixtureRoot);
    if (JSON.stringify(fixtureFound) !== JSON.stringify(["wallet/new-app/src-tauri"])) {
      throw new Error(`wallet clippy discovery must skip target/ and node_modules/: ${JSON.stringify(fixtureFound)}`);
    }
    console.log("self-test: wallet clippy cache coverage: discovery skips target/ and node_modules/: passed");
    count += 1;
  } finally {
    fs.rmSync(fixtureRoot, { recursive: true, force: true });
  }

  const withNewWorkspace = [...discovered, "wallet/zz-new-app/src-tauri"];
  expectFailure(
    "new workspace outside both caches",
    source,
    withNewWorkspace,
    "rust_clippy rust-cache workspaces",
  );
  expectFailure(
    "new workspace outside the reviewed plan",
    source,
    withNewWorkspace,
    "differ from the reviewed cache plan",
  );
  const linuxStart = source.indexOf("  rust_clippy:\n");
  const nativeStart = source.indexOf("  rust_native_clippy:\n");
  const dropFromLinux =
    source.slice(0, linuxStart) +
    source.slice(linuxStart, nativeStart).replace("            wallet/e2e2z/src-tauri\n", "") +
    source.slice(nativeStart);
  expectFailure(
    "heavy workspace dropped from rust_clippy",
    dropFromLinux,
    discovered,
    "rust_clippy rust-cache workspaces",
  );
  expectFailure(
    "per-PR saves restored on rust_native_clippy",
    source.slice(0, nativeStart) +
      source.slice(nativeStart).replace(`${WALLET_CLIPPY_SHARED_TARGET_CACHE_LINES[2]}\n`, ""),
    discovered,
    "rust_native_clippy must cache the shared clippy target",
  );
  expectFailure(
    "per-workspace targets restored on rust_clippy",
    source.slice(0, linuxStart) +
      source.slice(linuxStart, nativeStart).replace('          cache-targets: "false"\n', "") +
      source.slice(nativeStart),
    discovered,
    "rust_clippy must cache the shared clippy target",
  );
  return count;
}

function runCurrentWorkflowMutationTests(repoRoot) {
  const relative = path.join(".github", "workflows", "zuuli.yml");
  const source = fs.readFileSync(path.join(repoRoot, relative), "utf8");
  const baseline = gatePolicyFailures(
    repoRoot,
    relative,
    source.split(/\r?\n/),
  );
  if (baseline.length) {
    throw new Error(
      `current required workflow is not a valid mutation base: ${baseline.join("; ")}`,
    );
  }
  const replaceLast = (value, target, replacement) => {
    const index = value.lastIndexOf(target);
    if (index < 0) return value;
    return (
      value.slice(0, index) + replacement + value.slice(index + target.length)
    );
  };
  const replaceFrontend = (target, replacement) => {
    const start = source.indexOf("\n  frontend:");
    const end = source.indexOf("\n  rust_fmt:", start);
    if (start < 0 || end < 0) return source;
    const before = source.slice(0, start);
    const frontend = source.slice(start, end);
    return before + frontend.replace(target, replacement) + source.slice(end);
  };

  const checkoutLine = `      - uses: ${GATE_CHECKOUT_REFERENCE} # v7.0.1\n`;
  const policyName =
    "      - name: Recheck immutable actions and fail-closed required jobs";
  const policyBlock = [
    policyName,
    "        id: policy",
    "        run: |",
    `          ${GATE_POLICY_SELF_TEST_COMMAND}`,
    `          ${GATE_POLICY_COMMAND}`,
    `          ${CI_TRUST_SELF_TEST_COMMAND}`,
    `          ${CI_TRUST_COMMAND}`,
    `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}`,
    `          ${WORKFLOW_GATES_COMMAND}`,
    "",
  ].join("\n");
  const verdictName =
    "      - name: Verify required jobs succeeded or legitimately skipped";
  const mutations = [
    ...["sdk_native", "sdk_mobile"].flatMap((job) => [
      { name: `${job} cannot leave gate needs`, needle: `classified gate dependency ${job} is missing`,
        source: source.replace(`, ${job},`, ",") },
      { name: `${job} cannot follow the frontend selector`, needle: `${job} must depend on changes and use its exact Rust selector`,
        source: source.replace(new RegExp(`(  ${job}:\\n[\\s\\S]*?    if: )needs.changes.outputs.rust == 'true'`),
          "$1needs.changes.outputs.zuuli == 'true'") },
    ]),
    ...["sdk_native", "sdk_mobile"].map((job) => ({
      name: `${job} must consume changes directly`, needle: `${job} must depend on changes and use its exact Rust selector`,
      source: source.replace(new RegExp(`(  ${job}:\\n[\\s\\S]*?    needs: )changes`), "$1frontend"),
    })),
    { name: "unknown gate dependency fails classification", needle: "unclassified gate dependency unknown_job",
      source: source.replace("needs: [changes, frontend,", "needs: [unknown_job, changes, frontend,") },
    {
      name: "protected Zuuallet audit rejects deleting the pull-request trigger",
      needle:
        "protected Zuuallet audit requires exactly one unfiltered pull_request trigger",
      source: source.replace("  pull_request:\n", ""),
    },
    {
      name: "protected Zuuallet audit rejects removing its broad selector",
      needle:
        "protected Zuuallet audit selector must contain one active wallet/zuuallet/* case pattern",
      source: source.replace(
        "wallet/zuuli/*|wallet/zuuallet/*",
        "wallet/zuuli/*|wallet/zuuallet/src/*",
      ),
    },
    {
      name: "protected Zuuallet audit rejects detaching frontend from gate",
      needle: "protected gate must await frontend for the Zuuallet audit result",
      source: source.replace(
        "needs: [changes, frontend,",
        "needs: [changes,",
      ),
    },
    {
      name: "protected Zuuallet audit rejects a soft-failing frontend job",
      needle:
        "job-level continue-on-error is forbidden on required-gate job frontend",
      source: replaceFrontend(
        "  frontend:\n",
        "  frontend:\n    continue-on-error: true\n",
      ),
    },
    {
      name: "protected Zuuallet audit rejects deleting its verdict",
      needle:
        "protected Zuuallet audit must be exact, unconditional, high-threshold, and non-soft-failing",
      source: replaceFrontend(
        `${REQUIRED_PROTECTED_ZUUALLET_AUDIT_STEP}\n`,
        "",
      ),
    },
    {
      name: "protected Zuuallet audit rejects parking its verdict",
      needle:
        "protected Zuuallet audit must be exact, unconditional, high-threshold, and non-soft-failing",
      source: replaceFrontend(
        "      - name: Audit Zuuallet dependencies (high and critical)",
        "      - name: Audit Zuuallet dependencies (high and critical)\n        if: false",
      ),
    },
    {
      name: "protected Zuuallet audit rejects soft-failing its verdict",
      needle:
        "protected Zuuallet audit must be exact, unconditional, high-threshold, and non-soft-failing",
      source: replaceFrontend(
        "      - name: Audit Zuuallet dependencies (high and critical)",
        "      - name: Audit Zuuallet dependencies (high and critical)\n        continue-on-error: true",
      ),
    },
    {
      name: "real workflow rejects native clippy detached from gate",
      needle: "gate must await rust_native_clippy",
      source: source.replace(", rust_native_clippy", ""),
    },
    {
      name: "real workflow rejects a stale native checkout",
      needle: "must match the exact current-source native job contract",
      source: source.replace(
        `      - uses: ${GATE_CHECKOUT_REFERENCE} # v7.0.1\n\n      - name: Fetch librustzcash submodule`,
        `      - uses: ${GATE_CHECKOUT_REFERENCE} # v7.0.1\n        with:\n          ref: 0123456789abcdef0123456789abcdef01234567\n\n      - name: Fetch librustzcash submodule`,
      ),
    },
    {
      name: "real workflow rejects a native source reset step",
      needle: "must match the exact current-source native job contract",
      source: source.replace(
        "      - name: Prove native target selection and -D warnings",
        "      - name: Reset to an earlier clean source\n        run: git checkout 0123456789abcdef0123456789abcdef01234567\n\n      - name: Prove native target selection and -D warnings",
      ),
    },
    {
      name: "real workflow rejects a non-native target matrix",
      needle: "must use the exact macOS/Windows native matrix",
      source: source.replace(
        "            target_os: windows",
        "            target_os: linux",
      ),
    },
    {
      name: "real workflow rejects a weakened native clippy selector",
      needle: "rust_native_clippy if differs from its required value",
      source: source.replace(
        "    if: needs.changes.outputs.rust == 'true' || needs.changes.outputs.zuuallet_schema == 'true'",
        "    if: needs.changes.outputs.zuuli == 'true'",
      ),
    },
    {
      name: "real workflow rejects native tests detached from gate",
      needle: "gate must await rust_native_tests",
      source: source.replace(", rust_native_tests", ""),
    },
    {
      name: "real workflow rejects a weakened native test command",
      needle:
        "rust_native_tests must match the exact current-source native execution contract",
      // Unique in the file: rust_plugin runs the same command on one line, so
      // only the folded form belongs to rust_native_tests. Dropping --locked is
      // the realistic weakening — it makes a stale lockfile build anyway.
      source: source.replace(
        "          cargo test --locked\n          --all-targets\n",
        "          cargo test\n          --all-targets\n",
      ),
    },
    {
      name: "real workflow rejects a weakened native test selector",
      needle:
        "rust_native_tests must match the exact current-source native execution contract",
      // replaceLast, not replace: rust_native_clippy carries the identical
      // selector earlier in the file, and mutating that one would prove the
      // clippy contract rather than this one.
      source: replaceLast(
        source,
        "    if: needs.changes.outputs.rust == 'true' || needs.changes.outputs.zuuallet_schema == 'true'",
        "    if: needs.changes.outputs.zuuli == 'true'",
      ),
    },
    {
      name: "real workflow rejects dropping the Windows native test leg",
      needle:
        "rust_native_tests must match the exact current-source native execution contract",
      source: replaceLast(
        source,
        "          - os: windows-latest\n            target_os: windows\n",
        "",
      ),
    },
    {
      name: "real workflow rejects crypto targets detached from gate",
      needle: "gate must await rust_crypto_targets",
      source: source.replace(", rust_crypto_targets", ""),
    },
    {
      name: "real workflow rejects a stale crypto source reset",
      needle:
        "rust_crypto_targets must match the exact reviewed target/source/test contract",
      source: source.replace(
        "      - name: Verify exact clean source identity",
        "      - name: Substitute an earlier clean source\n        run: git reset --hard HEAD~1\n\n      - name: Verify exact clean source identity",
      ),
    },
    {
      name: "real workflow rejects a removed crypto target",
      needle:
        "rust_crypto_targets must match the exact reviewed target/source/test contract",
      source: source.replace(",i686-linux-android", ""),
    },
    {
      name: "real workflow rejects crypto type-check substituted for code generation",
      needle:
        "rust_crypto_targets must match the exact reviewed target/source/test contract",
      source: source.replace(
        "            cargo build --locked --release --lib --target",
        "            cargo check --locked --release --lib --target",
      ),
    },
    {
      name: "real workflow rejects a skipped crypto host runtime test",
      needle:
        "rust_crypto_targets must match the exact reviewed target/source/test contract",
      source: source.replace(
        "      - name: Execute the representative crypto probe on the hosted OS\n        shell: bash",
        "      - name: Execute the representative crypto probe on the hosted OS\n        if: false\n        shell: bash",
      ),
    },
    {
      name: "real workflow rejects deletion of crypto source identity",
      needle:
        "rust_crypto_targets must match the exact reviewed target/source/test contract",
      source: source.replace(
        '          test "$(git rev-parse HEAD)" = "$GITHUB_SHA"\n',
        "",
      ),
    },
    {
      name: "real workflow selects root Cargo workspace inputs for native clippy",
      needle:
        "native clippy input must select at least one native lint path: Cargo.toml",
      source: source.replaceAll("Cargo.toml|Cargo.lock|", ""),
    },
    {
      name: "real workflow selects root Cargo configuration for native clippy",
      needle:
        "native clippy input must select at least one native lint path: .cargo/config.toml",
      source: source.replaceAll(".cargo/*|", ""),
    },
    {
      name: "real workflow selects root Clippy configuration for native clippy",
      needle:
        "native clippy input must select at least one native lint path: clippy.toml",
      source: source.replaceAll("clippy.toml|.clippy.toml|", ""),
    },
    {
      name: "real workflow selects wallet parent workspace manifests for native clippy",
      needle:
        "native clippy input must select at least one native lint path: wallet/Cargo.toml",
      source: source
        .replaceAll("wallet/*|", "")
        .replaceAll("wallet/Cargo.toml|wallet/Cargo.lock|", ""),
    },
    {
      name: "real workflow selects wallet parent lint configuration for native clippy",
      needle:
        "native clippy input must select at least one native lint path: wallet/.cargo/config.toml",
      source: source
        .replaceAll("wallet/*|", "")
        .replaceAll(
          "wallet/.cargo/*|wallet/clippy.toml|wallet/.clippy.toml|",
          "",
        ),
    },
    {
      name: "real workflow selects future wallet Rust sources for native clippy",
      needle:
        "native clippy input must select at least one native lint path: wallet/future-crate/src/lib.rs",
      source: source.replaceAll("wallet/*|", "").replaceAll("wallet/*.rs|", ""),
    },
    {
      name: "real workflow selects future wallet manifests for native clippy",
      needle:
        "native clippy input must select at least one native lint path: wallet/future-crate/Cargo.toml",
      source: source
        .replaceAll("wallet/*|", "")
        .replaceAll("wallet/*/Cargo.toml|wallet/*/Cargo.lock|", ""),
    },
    {
      name: "real workflow selects future wallet Cargo configuration for native clippy",
      needle:
        "native clippy input must select at least one native lint path: wallet/future-crate/.cargo/config.toml",
      source: source
        .replaceAll("wallet/*|", "")
        .replaceAll("wallet/*/.cargo/*|", ""),
    },
    {
      name: "real workflow selects future wallet Clippy configuration for native clippy",
      needle:
        "native clippy input must select at least one native lint path: wallet/future-crate/clippy.toml",
      source: source
        .replaceAll("wallet/*|", "")
        .replaceAll("wallet/*/clippy.toml|wallet/*/.clippy.toml|", ""),
    },
    {
      name: "real workflow rejects a decorative native negative control",
      needle:
        "must run exactly one unconditional target-bound negative control",
      source: source.replace(
        '        run: scripts/check-rust-clippy.sh --self-test "${{ matrix.target_os }}"',
        '        run: echo "native clippy self-test"',
      ),
    },
    {
      name: "real workflow rejects a skipped native negative control",
      needle:
        "must run exactly one unconditional target-bound negative control",
      source: source.replace(
        '        run: scripts/check-rust-clippy.sh --self-test "${{ matrix.target_os }}"',
        '        run: scripts/check-rust-clippy.sh --self-test "${{ matrix.target_os }}"\n        if: false',
      ),
    },
    {
      name: "real workflow rejects a decorative native lint verdict",
      needle: "must run exactly one unconditional all-wallet lint entrypoint",
      source: source.replace(
        "      - name: Lint every Rust crate under wallet/ at -D warnings\n        shell: bash\n        run: scripts/check-rust-clippy.sh --root wallet",
        "      - name: Lint every Rust crate under wallet/ at -D warnings\n        shell: bash\n        run: echo clean",
      ),
    },
    {
      name: "real workflow rejects a skipped native lint verdict",
      needle: "must run exactly one unconditional all-wallet lint entrypoint",
      source: source.replace(
        "      - name: Lint every Rust crate under wallet/ at -D warnings\n        shell: bash\n        run: scripts/check-rust-clippy.sh --root wallet",
        "      - name: Lint every Rust crate under wallet/ at -D warnings\n        shell: bash\n        run: scripts/check-rust-clippy.sh --root wallet\n        if: false",
      ),
    },
    {
      name: "real workflow rejects log-only needs consumption",
      needle:
        "must unconditionally recheck policy and enforce the complete needs context",
      source: source.replace(
        `          ${GATE_VERDICT_COMMAND}\n`,
        '          echo "$REQUIRED_JOBS_JSON"\n',
      ),
    },
    {
      name: "real workflow rejects a dynamically dead verdict",
      needle:
        "must unconditionally recheck policy and enforce the complete needs context",
      source: source.replace(
        verdictName,
        `${verdictName}\n        if: github.event_name == '__never__'`,
      ),
    },
    {
      name: "real workflow rejects deleted gate checkout",
      needle:
        "must contain exactly immutable bootstrap, checkout, policy recheck, and enforcing verdict steps",
      source: replaceLast(source, checkoutLine, ""),
    },
    {
      name: "real workflow rejects skipped gate checkout",
      needle: "gate checkout must be exact, current-source, and unconditional",
      source: replaceLast(
        source,
        checkoutLine,
        `${checkoutLine.trimEnd()}\n        if: false\n`,
      ),
    },
    {
      name: "real workflow rejects deleted policy recheck",
      needle:
        "must contain exactly immutable bootstrap, checkout, policy recheck, and enforcing verdict steps",
      source: source.replace(policyBlock, ""),
    },
    {
      name: "real workflow rejects dynamically dead policy recheck",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      source: source.replace(
        policyName,
        `${policyName}\n        if: github.event_name == '__never__'`,
      ),
    },
    {
      name: "real workflow rejects soft-failing policy recheck",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      source: source.replace(
        policyName,
        `${policyName}\n        continue-on-error: true`,
      ),
    },
    {
      name: "real workflow rejects a missing gate policy self-test",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      source: replaceLast(
        source,
        `          ${GATE_POLICY_SELF_TEST_COMMAND}\n`,
        "",
      ),
    },
    {
      name: "real workflow rejects a missing gate workflow-policy self-test",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      source: replaceLast(
        source,
        `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}\n`,
        "",
      ),
    },
    {
      name: "real workflow rejects a missing gate workflow-policy verdict",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      source: replaceLast(source, `          ${WORKFLOW_GATES_COMMAND}\n`, ""),
    },
    {
      name: "real workflow rejects a reordered gate workflow-policy self-test",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      source: replaceLast(
        source,
        [
          `          ${GATE_POLICY_COMMAND}`,
          `          ${CI_TRUST_SELF_TEST_COMMAND}`,
          `          ${CI_TRUST_COMMAND}`,
          `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}`,
        ].join("\n"),
        [
          `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}`,
          `          ${GATE_POLICY_COMMAND}`,
        ].join("\n"),
      ),
    },
    {
      name: "real workflow rejects a reordered gate workflow-policy verdict",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      source: replaceLast(
        source,
        [
          `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}`,
          `          ${WORKFLOW_GATES_COMMAND}`,
        ].join("\n"),
        [
          `          ${WORKFLOW_GATES_COMMAND}`,
          `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}`,
        ].join("\n"),
      ),
    },
    {
      name: "real workflow rejects a soft-failing workflow-policy self-test",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      source: replaceLast(
        source,
        `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}\n`,
        `          ${WORKFLOW_GATES_SELF_TEST_COMMAND} || true\n`,
      ),
    },
    {
      name: "real workflow rejects a dynamically dead workflow-policy verdict",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      source: replaceLast(
        source,
        `          ${WORKFLOW_GATES_COMMAND}\n`,
        `          false && ${WORKFLOW_GATES_COMMAND}\n`,
      ),
    },
    {
      name: "real workflow rejects a dynamically dead workflow-policy self-test",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      source: replaceLast(
        source,
        `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}\n`,
        `          false && ${WORKFLOW_GATES_SELF_TEST_COMMAND}\n`,
      ),
    },
    {
      name: "real workflow rejects a soft-failing workflow-policy verdict",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      source: replaceLast(
        source,
        `          ${WORKFLOW_GATES_COMMAND}\n`,
        `          ${WORKFLOW_GATES_COMMAND} || true\n`,
      ),
    },
    {
      name: "real workflow rejects an extra decorative gate policy command",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      source: replaceLast(
        source,
        `          ${WORKFLOW_GATES_COMMAND}\n`,
        `          ${WORKFLOW_GATES_COMMAND}\n          echo checked\n`,
      ),
    },
    {
      name: "real workflow rejects a replaced changes policy invocation",
      needle:
        "changes policy step must exactly self-test and enforce the current-source policy",
      source: source.replace(
        [
          "      - name: Verify immutable actions and fail-closed required jobs",
          "        run: |",
          `          ${GATE_POLICY_SELF_TEST_COMMAND}`,
          `          ${GATE_POLICY_COMMAND}`,
          `          ${CI_TRUST_SELF_TEST_COMMAND}`,
          `          ${CI_TRUST_COMMAND}`,
          `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}`,
          `          ${WORKFLOW_GATES_COMMAND}`,
          `          ${LIBRUSTZCASH_POLICY_SELF_TEST_COMMAND}`,
          `          ${LIBRUSTZCASH_POLICY_COMMAND}`,
          `          ${POW_POLICY_SELF_TEST_COMMAND}`,
          `          ${POW_POLICY_COMMAND}`,
        ].join("\n"),
        [
          "      - name: Verify immutable actions and fail-closed required jobs",
          "        run: true",
        ].join("\n"),
      ),
    },
    {
      name: "real workflow rejects a dynamically dead changes policy",
      needle:
        "changes policy step must exactly self-test and enforce the current-source policy",
      source: source.replace(
        "      - name: Verify immutable actions and fail-closed required jobs",
        "      - name: Verify immutable actions and fail-closed required jobs\n        if: false",
      ),
    },
    {
      name: "real workflow rejects a missing workflow-gates policy self-test",
      needle:
        "changes policy step must exactly self-test and enforce the current-source policy",
      source: source.replace(
        `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}\n`,
        "",
      ),
    },
    {
      name: "real workflow rejects a missing workflow-gates policy verdict",
      needle:
        "changes policy step must exactly self-test and enforce the current-source policy",
      source: source.replace(`          ${WORKFLOW_GATES_COMMAND}\n`, ""),
    },
    {
      name: "real workflow rejects a missing librustzcash policy self-test",
      needle:
        "changes policy step must exactly self-test and enforce the current-source policy",
      source: source.replace(
        `          ${LIBRUSTZCASH_POLICY_SELF_TEST_COMMAND}\n`,
        "",
      ),
    },
    {
      name: "real workflow rejects a missing librustzcash policy verdict",
      needle:
        "changes policy step must exactly self-test and enforce the current-source policy",
      source: source.replace(`          ${LIBRUSTZCASH_POLICY_COMMAND}\n`, ""),
    },
    {
      name: "real workflow rejects a missing bounded PoW policy self-test",
      needle:
        "changes policy step must exactly self-test and enforce the current-source policy",
      source: source.replace(`          ${POW_POLICY_SELF_TEST_COMMAND}\n`, ""),
    },
    {
      name: "real workflow rejects a missing bounded PoW policy verdict",
      needle:
        "changes policy step must exactly self-test and enforce the current-source policy",
      source: source.replace(`          ${POW_POLICY_COMMAND}\n`, ""),
    },
    ...[
      ["deletion", ""],
      ["skip", "        if: false\n"],
      ["soft failure", "        continue-on-error: true\n"],
    ].map(([name, addition]) => ({
      name: `real workflow rejects Android SDK inventory ${name}`,
      needle: "changes must run the exact Android SDK inventory",
      source: source.replace(
        "      - name: Verify wallet Android compile SDK inventory\n        run: |\n          node scripts/check-wallet-android-sdk.mjs --self-test\n          node scripts/check-wallet-android-sdk.mjs\n",
        name === "deletion"
          ? ""
          : `      - name: Verify wallet Android compile SDK inventory\n${addition}        run: |\n          node scripts/check-wallet-android-sdk.mjs --self-test\n          node scripts/check-wallet-android-sdk.mjs\n`,
      ),
    })),
    {
      name: "real workflow rejects Android SDK inventory after selection",
      needle: "changes must run the exact Android SDK inventory",
      source: (() => {
        const block =
          "      - name: Verify wallet Android compile SDK inventory\n        run: |\n          node scripts/check-wallet-android-sdk.mjs --self-test\n          node scripts/check-wallet-android-sdk.mjs\n";
        const without = source.replace(block, "");
        const selector = without.indexOf(
          "      - name: Detect release-impacting ZUULI changes",
        );
        const next = without.indexOf("      - name:", selector + 1);
        if (selector < 0 || next < 0) {
          throw new Error(
            "SDK ordering fixture cannot find selector boundary",
          );
        }
        return without.slice(0, next) + block + without.slice(next);
      })(),
    },
    {
      name: "real workflow rejects Android SDK command reordering",
      needle: "changes must run the exact Android SDK inventory",
      source: source.replace(
        "          node scripts/check-wallet-android-sdk.mjs --self-test\n          node scripts/check-wallet-android-sdk.mjs",
        "          node scripts/check-wallet-android-sdk.mjs\n          node scripts/check-wallet-android-sdk.mjs --self-test",
      ),
    },
    {
      name: "real workflow rejects soft-failing Android SDK verdict",
      needle: "changes must run the exact Android SDK inventory",
      source: source.replace(
        "          node scripts/check-wallet-android-sdk.mjs\n",
        "          node scripts/check-wallet-android-sdk.mjs || true\n",
      ),
    },
    {
      name: "real workflow rejects a missing WASM boundary policy",
      needle: "changes must contain exactly one Rust/WASM boundary policy step",
      source: source.replace(
        [
          "      - name: Verify the required Rust/WASM build boundary",
          "        run: |",
          `          ${WASM_POLICY_SELF_TEST_COMMAND}`,
          `          ${WASM_POLICY_COMMAND}`,
          "",
        ].join("\n"),
        "",
      ),
    },
    {
      name: "real workflow rejects a replaced WASM boundary verdict",
      needle:
        "changes WASM policy step must exactly self-test and enforce the current-source boundary",
      source: source.replace(
        `          ${WASM_POLICY_COMMAND}\n`,
        "          true\n",
      ),
    },
    {
      name: "real workflow rejects a dynamically dead WASM boundary policy",
      needle:
        "changes WASM policy step must exactly self-test and enforce the current-source boundary",
      source: source.replace(
        "      - name: Verify the required Rust/WASM build boundary",
        "      - name: Verify the required Rust/WASM build boundary\n        if: false",
      ),
    },
    {
      name: "real workflow rejects environment injection around the WASM policy",
      needle:
        "changes WASM policy step must exactly self-test and enforce the current-source boundary",
      source: source.replace(
        "      - name: Verify the required Rust/WASM build boundary\n        run: |",
        "      - name: Verify the required Rust/WASM build boundary\n        env:\n          NODE_OPTIONS: --import=./bypass.mjs\n        run: |",
      ),
    },
    {
      name: "real workflow rejects a decorative command around the WASM policy",
      needle:
        "changes WASM policy step must exactly self-test and enforce the current-source boundary",
      source: source.replace(
        `          ${WASM_POLICY_SELF_TEST_COMMAND}\n`,
        `          true\n          ${WASM_POLICY_SELF_TEST_COMMAND}\n`,
      ),
    },
    {
      name: "real workflow selector cannot narrow away future nested WASM Rust source",
      needle:
        "ZUULI selector must contain one active wallet/zuuli/* case pattern",
      source: source.replace(
        "wallet/zuuli/*|wallet/zuuallet/*",
        "wallet/zuuli/src/*|wallet/zuuallet/*",
      ),
    },
    {
      name: "real workflow selector cannot launder nested WASM coverage through a comment",
      needle:
        "ZUULI selector must contain one active wallet/zuuli/* case pattern",
      source: source.replace(
        "wallet/zuuli/*|wallet/zuuallet/*",
        "wallet/zuuli/src/*|wallet/zuuallet/* # wallet/zuuli/*|",
      ),
    },
    {
      name: "real workflow selector cannot omit the canonical toolchain verifier",
      needle: "ZUULI selector must cover scripts/check-rust-toolchain.sh",
      source: source.replace("|scripts/check-rust-toolchain.sh", ""),
    },
    {
      name: "real workflow selector cannot omit the librustzcash verifier",
      needle: "ZUULI selector must cover scripts/check-librustzcash-compat.mjs",
      source: source.replace("|scripts/check-librustzcash-compat.mjs", ""),
    },
    {
      name: "real workflow schema selector cannot omit the librustzcash verifier",
      needle:
        "Zuuallet schema selector must cover scripts/check-librustzcash-compat.mjs",
      source: replaceLast(source, "|scripts/check-librustzcash-compat.mjs", ""),
    },
    ...walletProjectBoundaryInputs(repoRoot).map((input) => ({
      name: `real workflow selects project-boundary input ${input}`,
      needle:
        input === "wallet/zuuli/*"
          ? "ZUULI selector must contain one active wallet/zuuli/* case pattern"
          : `ZUULI selector must run the project boundary for ${input}`,
      source: source.replace(`|${input}`, ""),
    })),
    {
      name: "real workflow rejects a deleted wallet project-boundary verdict",
      needle: "wallet project boundary must be self-tested and enforced exactly",
      source: replaceFrontend(
        [
          "      - name: Verify wallet project boundaries",
          "        run: |",
          "          node --test scripts/project-boundary.node-test.mjs",
          "          node scripts/project-boundary.mjs",
          "",
        ].join("\n"),
        "",
      ),
    },
    {
      name: "real workflow rejects a deleted RTL policy self-test",
      needle: "RTL source policy must be self-tested and enforced exactly",
      source: replaceFrontend(
        "          node --test scripts/rtl-source-policy.node-test.mjs\n",
        "",
      ),
    },
    {
      name: "real workflow rejects a deleted RTL policy verdict",
      needle: "RTL source policy must be self-tested and enforced exactly",
      source: replaceFrontend(
        "          node scripts/rtl-source-policy.mjs\n",
        "",
      ),
    },
    {
      name: "real workflow rejects deletion of both RTL policy invocations",
      needle: "RTL source policy must be self-tested and enforced exactly",
      source: replaceFrontend(
        [
          "      - name: Verify RTL source policy",
          "        run: |",
          "          node --test scripts/rtl-source-policy.node-test.mjs",
          "          node scripts/rtl-source-policy.mjs",
          "",
        ].join("\n"),
        "",
      ),
    },
    {
      name: "real workflow rejects a deleted Android self-permission self-test",
      needle: "Android self-permission checker must be self-tested exactly",
      source: replaceFrontend(
        [
          "      - name: Verify Android self-permission checker",
          "        run: node --test scripts/android-self-permission.node-test.mjs",
          "",
        ].join("\n"),
        "",
      ),
    },
    {
      name: "real workflow rejects a soft-failing Android self-permission self-test",
      needle: "Android self-permission checker must be self-tested exactly",
      source: replaceFrontend(
        "      - name: Verify Android self-permission checker",
        "      - name: Verify Android self-permission checker\n        continue-on-error: true",
      ),
    },
    {
      name: "real workflow rejects a soft-failing wallet project-boundary verdict",
      needle: "wallet project boundary must be self-tested and enforced exactly",
      source: replaceFrontend(
        "      - name: Verify wallet project boundaries",
        "      - name: Verify wallet project boundaries\n        continue-on-error: true",
      ),
    },
    {
      name: "real workflow rejects a decorative wallet project-boundary verdict",
      needle: "wallet project boundary must be self-tested and enforced exactly",
      source: replaceFrontend(
        "          node scripts/project-boundary.mjs",
        "          true # node scripts/project-boundary.mjs",
      ),
    },
    {
      name: "real workflow rejects a soft-failing RTL policy step",
      needle: "RTL source policy must be self-tested and enforced exactly",
      source: replaceFrontend(
        "      - name: Verify RTL source policy",
        "      - name: Verify RTL source policy\n        continue-on-error: true",
      ),
    },
    {
      name: "real workflow rejects a decorative RTL policy verdict",
      needle: "RTL source policy must be self-tested and enforced exactly",
      source: replaceFrontend(
        "          node scripts/rtl-source-policy.mjs",
        "          true # node scripts/rtl-source-policy.mjs",
      ),
    },
    {
      name: "real workflow requires the unique frontend display context",
      needle:
        "frontend must match the complete exact current-source execution program",
      source: replaceFrontend("    name: zuuli / frontend\n", ""),
    },
    {
      name: "real workflow rejects a dynamically dead frontend job",
      needle:
        "frontend must run exactly when the fail-closed surface selector is true",
      source: replaceFrontend(
        `    if: ${REQUIRED_SURFACE_SELECTOR_CONDITION}`,
        "    if: false",
      ),
    },
    {
      name: "real workflow rejects a stale frontend checkout ref",
      needle:
        "frontend must have one exact current-source checkout without a ref override",
      source: replaceFrontend(
        `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1`,
        `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1\n        with:\n          ref: stale-release`,
      ),
    },
    {
      name: "real workflow rejects a stale-source reset after frontend checkout",
      needle:
        "frontend must match the complete exact current-source execution program",
      source: replaceFrontend(
        `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1`,
        `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1\n      - name: Substitute stale frontend source after checkout\n        run: cd ../.. && git reset --hard HEAD~1`,
      ),
    },
    {
      name: "real workflow rejects a stale-source checkout after frontend checkout",
      needle:
        "frontend must match the complete exact current-source execution program",
      source: replaceFrontend(
        `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1`,
        `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1\n      - name: Check out stale frontend source\n        run: cd ../.. && git checkout HEAD~1`,
      ),
    },
    {
      name: "real workflow rejects frontend source overwrite after checkout",
      needle:
        "frontend must match the complete exact current-source execution program",
      source: replaceFrontend(
        `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1`,
        `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1\n      - name: Overwrite checked-out frontend source\n        run: printf stale > src/main.tsx`,
      ),
    },
    {
      name: "real workflow rejects frontend build-script substitution after checkout",
      needle:
        "frontend must match the complete exact current-source execution program",
      source: replaceFrontend(
        `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1`,
        `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1\n      - name: Substitute the WASM build script\n        run: cp package.json scripts/wasm-build.mjs`,
      ),
    },
    {
      name: "real workflow rejects an extra unnamed frontend step",
      needle:
        "frontend must match the complete exact current-source execution program",
      source: replaceFrontend(
        `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1`,
        `      - uses: ${FRONTEND_CHECKOUT_REFERENCE} # v7.0.1\n      - run: true`,
      ),
    },
    {
      name: "real workflow rejects stale-source substitution inside dependency install",
      needle:
        "frontend must match the complete exact current-source execution program",
      source: replaceFrontend(
        "      - name: Install locked dependencies\n        run: |\n          npm ci\n          npm ci --prefix ../zuuallet",
        "      - name: Install locked dependencies\n        run: |\n          cd ../.. && git reset --hard HEAD~1 && cd wallet/zuuli && npm ci\n          npm ci --prefix ../zuuallet",
      ),
    },
    {
      name: "real workflow rejects a skipped Rust/WASM compiler install",
      needle:
        "frontend Rust/WASM installation must be exact, pinned, unconditional, and non-decorative",
      source: replaceFrontend(
        "      - name: Install the pinned Rust/WASM compiler",
        "      - name: Install the pinned Rust/WASM compiler\n        if: false",
      ),
    },
    {
      name: "real workflow rejects a skipped production WASM build",
      needle:
        "frontend production build must invoke the exact package contract unconditionally",
      source: replaceFrontend(
        "      - name: Build production frontend",
        "      - name: Build production frontend\n        if: false",
      ),
    },
    {
      name: "real workflow rejects a decorative production build wrapper",
      needle:
        "frontend production build must invoke the exact package contract unconditionally",
      source: replaceFrontend(
        "      - name: Build production frontend\n        run: npm run build",
        "      - name: Build production frontend\n        run: |\n          npm run build\n          true",
      ),
    },
    {
      name: "real workflow rejects environment injection around the production build",
      needle:
        "frontend production build must invoke the exact package contract unconditionally",
      source: replaceFrontend(
        "      - name: Build production frontend\n        run: npm run build",
        "      - name: Build production frontend\n        env:\n          BASH_ENV: ./bypass.sh\n        run: npm run build",
      ),
    },
    {
      name: "real workflow rejects alternate frontend working-directory defaults",
      needle:
        "required job frontend defaults.run.working-directory differs from its exact reviewed value",
      source: replaceFrontend(
        "        working-directory: wallet/zuuli",
        "        working-directory: wallet/zuuli/wasm-spike",
      ),
    },
    {
      name: "real workflow rejects a soft-failing changes policy",
      needle:
        "changes policy step must exactly self-test and enforce the current-source policy",
      source: source.replace(
        "      - name: Verify immutable actions and fail-closed required jobs",
        "      - name: Verify immutable actions and fail-closed required jobs\n        continue-on-error: true",
      ),
    },
    {
      name: "real workflow rejects a soft-failing required gate",
      needle:
        "job-level continue-on-error is forbidden on required-gate job gate",
      source: source.replace(
        "  gate:\n",
        "  gate:\n    continue-on-error: true\n",
      ),
    },
    {
      name: "real workflow rejects a syntax-only gate default shell",
      needle: "required job gate defaults.run.shell must be exactly bash",
      source: source.replace(
        `    timeout-minutes: 5\n    steps:\n${bootstrapStep}      # Re-run the workflow policy here`,
        [
          "    timeout-minutes: 5",
          "    defaults:",
          "      run:",
          "        shell: bash -n {0}",
          "    steps:",
          ...bootstrapStep.trimEnd().split("\n"),
          "      # Re-run the workflow policy here",
        ].join("\n"),
      ),
    },
    {
      name: "real workflow rejects a syntax-only workflow default shell",
      needle: "required workflow defaults.run.shell must be exactly bash",
      source: source.replace(
        "permissions:\n  contents: read",
        [
          "defaults:",
          "  run:",
          "    shell: sh -n {0}",
          "",
          "permissions:",
          "  contents: read",
        ].join("\n"),
      ),
    },
    {
      name: "real workflow rejects a syntax-only required step shell",
      needle: "required job changes step shell must be exactly bash",
      source: source.replace(
        "        shell: bash\n",
        "        shell: bash -n {0}\n",
      ),
    },
    {
      name: "real workflow rejects workflow-level SHELLOPTS noexec",
      needle:
        "required workflow environment differs from its exact reviewed allowlist",
      source: source.replace(
        "env:\n  NODE_OPTIONS: --use-openssl-ca\n  CARGO_TERM_COLOR: always\n",
        "env:\n  SHELLOPTS: noexec\n  CARGO_TERM_COLOR: always\n",
      ),
    },
    {
      name: "real workflow rejects gate-level NODE_OPTIONS startup injection",
      needle:
        "required job gate environment differs from its exact reviewed allowlist",
      source: source.replace(
        "  gate:\n",
        '  gate:\n    env:\n      NODE_OPTIONS: "--import=data:text/javascript,process.exit(0)"\n',
      ),
    },
    {
      name: "real workflow rejects gate-step imported node function",
      needle:
        "required job gate step Verify required jobs succeeded or legitimately skipped environment differs from its exact reviewed allowlist",
      source: source.replace(
        "        env:\n          POLICY_OUTCOME: ${{ steps.policy.outcome }}\n",
        "        env:\n          'BASH_FUNC_node%%': '() { return 0; }'\n          POLICY_OUTCOME: ${{ steps.policy.outcome }}\n",
      ),
    },
    {
      name: "real workflow rejects PATH injection on a required step",
      needle:
        "required job changes step Detect release-impacting ZUULI changes environment differs from its exact reviewed allowlist",
      source: source.replace(
        "        env:\n          BASE_SHA: ${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}\n",
        "        env:\n          BASE_SHA: ${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}\n          PATH: ./ci-shims\n",
      ),
    },
    {
      name: "real workflow requires its reviewed environment",
      needle:
        "required workflow environment differs from its exact reviewed allowlist",
      source: source.replace(
        "env:\n  NODE_OPTIONS: --use-openssl-ca\n  CARGO_TERM_COLOR: always\n  RUST_BACKTRACE: 1\n\n",
        "",
      ),
    },
    {
      name: "real workflow requires the schema job environment",
      needle:
        "required job zuuallet_schema environment differs from its exact reviewed allowlist",
      // Anchored on the schema job's own `defaults` block: the clippy jobs
      // carry the same CARGO_TARGET_DIR entry earlier in the file.
      source: source.replace(
        "        shell: bash\n    env:\n      CARGO_TARGET_DIR: ${{ github.workspace }}/target\n",
        "        shell: bash\n",
      ),
    },
    {
      name: "real workflow requires the shared clippy target environment",
      needle:
        "required job rust_clippy environment differs from its exact reviewed allowlist",
      source: source.replace(
        "    env:\n      CARGO_TARGET_DIR: ${{ github.workspace }}/target\n    steps:\n",
        "    steps:\n",
      ),
    },
    {
      name: "real workflow requires the ZUULI build nonce environment",
      needle:
        "required job rust_app step Build ZUULI Tauri backend environment differs from its exact reviewed allowlist",
      source: source.replace(
        [
          "        env:",
          "          # The build script watches this value. Changing it on every attempt",
          "          # forces schema generation even when Cargo artifacts were restored.",
          "          TAURI_SCHEMA_GENERATION_NONCE: ${{ github.run_id }}-${{ github.run_attempt }}",
          "          TAURI_PERMISSION_GENERATION_NONCE: ${{ github.run_id }}-${{ github.run_attempt }}",
        ].join("\n") + "\n",
        "",
      ),
    },
    {
      name: "real workflow requires the Zuuallet schema nonce environment",
      needle:
        "required job zuuallet_schema step Regenerate Zuuallet permissions and target schema environment differs from its exact reviewed allowlist",
      source: source.replace(
        [
          "        env:",
          "          # These values are build-script inputs, so restored Cargo artifacts",
          "          # cannot turn this freshness assertion into a no-op.",
          "          TAURI_SCHEMA_GENERATION_NONCE: ${{ github.run_id }}-${{ github.run_attempt }}",
          "          TAURI_PERMISSION_GENERATION_NONCE: ${{ github.run_id }}-${{ github.run_attempt }}",
        ].join("\n") + "\n",
        "",
      ),
    },
    {
      name: "real workflow requires the change-detector environment",
      needle:
        "required job changes step Detect release-impacting ZUULI changes environment differs from its exact reviewed allowlist",
      source: source.replace(
        "        env:\n          BASE_SHA: ${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}\n",
        "",
      ),
    },
    {
      name: "real workflow requires the gate verdict environment",
      needle:
        "required job gate step Verify required jobs succeeded or legitimately skipped environment differs from its exact reviewed allowlist",
      source: source.replace(
        "        env:\n          POLICY_OUTCOME: ${{ steps.policy.outcome }}\n          REQUIRED_JOBS_JSON: ${{ toJSON(needs) }}\n",
        "",
      ),
    },
    {
      name: "real workflow rejects Android job-level SHELLOPTS noexec",
      needle:
        "required job rust_android_32 environment differs from its exact reviewed allowlist",
      source: source.replace(
        "  rust_android_32:\n",
        "  rust_android_32:\n    env:\n      SHELLOPTS: noexec\n",
      ),
    },
    {
      name: "real workflow rejects Android typecheck-step SHELLOPTS noexec",
      needle:
        "required job rust_android_32 step Type-check the shared plugin on 32-bit Android environment differs from its exact reviewed allowlist",
      source: source.replace(
        "      - name: Type-check the shared plugin on 32-bit Android\n        run: |\n",
        "      - name: Type-check the shared plugin on 32-bit Android\n        env:\n          SHELLOPTS: noexec\n        run: |\n",
      ),
    },
    {
      name: "real workflow rejects required-container environment options",
      needle:
        "required job rust_clippy container cannot inject environment or runtime options",
      source: source.replace(
        "      image: ghcr.io/free2z/zuuli-linux-ci@sha256:bb07838e6e6c4a138943e1254a7f1613c4860e4bfabc87fd1e0d18073de1015f\n      credentials:\n",
        "      image: ghcr.io/free2z/zuuli-linux-ci@sha256:bb07838e6e6c4a138943e1254a7f1613c4860e4bfabc87fd1e0d18073de1015f\n      options: --env SHELLOPTS=noexec\n      credentials:\n",
      ),
    },
    {
      name: "real workflow rejects redirected Rust plugin tests",
      needle:
        "required job rust_plugin step Build and test shared Zcash plugin working-directory differs from its exact reviewed value",
      source: source.replace(
        "      - name: Build and test shared Zcash plugin\n        run: cargo test --locked --all-targets --features production-route-probe --manifest-path wallet/plugins/tauri-plugin-zcash/Cargo.toml\n",
        "      - name: Build and test shared Zcash plugin\n        working-directory: bypass\n        run: cargo test --locked --all-targets --features production-route-probe --manifest-path wallet/plugins/tauri-plugin-zcash/Cargo.toml\n",
      ),
    },
    {
      name: "real workflow rejects a changes-job default working directory",
      needle:
        "required job changes defaults.run.working-directory differs from its exact reviewed value",
      source: source.replace(
        "    timeout-minutes: 10\n    outputs:\n",
        "    timeout-minutes: 10\n    defaults:\n      run:\n        working-directory: bypass\n    outputs:\n",
      ),
    },
    {
      name: "real workflow rejects a redirected changes policy step",
      needle:
        "required job changes step Verify immutable actions and fail-closed required jobs working-directory differs from its exact reviewed value",
      source: source.replace(
        "      - name: Verify immutable actions and fail-closed required jobs\n        run: |\n",
        "      - name: Verify immutable actions and fail-closed required jobs\n        working-directory: bypass\n        run: |\n",
      ),
    },
    {
      name: "real workflow rejects a gate-job default working directory",
      needle:
        "required job gate defaults.run.working-directory differs from its exact reviewed value",
      source: source.replace(
        `    timeout-minutes: 5\n    steps:\n${bootstrapStep}      # Re-run the workflow policy here`,
        `    timeout-minutes: 5\n    defaults:\n      run:\n        working-directory: bypass\n    steps:\n${bootstrapStep}      # Re-run the workflow policy here`,
      ),
    },
    {
      name: "real workflow rejects a redirected gate policy step",
      needle:
        "required job gate step Recheck immutable actions and fail-closed required jobs working-directory differs from its exact reviewed value",
      source: source.replace(
        "      - name: Recheck immutable actions and fail-closed required jobs\n        id: policy\n",
        "      - name: Recheck immutable actions and fail-closed required jobs\n        id: policy\n        working-directory: bypass\n",
      ),
    },
    {
      name: "real workflow rejects an Android-job default working directory",
      needle:
        "required job rust_android_32 defaults.run.working-directory differs from its exact reviewed value",
      source: source.replace(
        "  rust_android_32:\n    name: Rust / Android 32-bit\n",
        "  rust_android_32:\n    name: Rust / Android 32-bit\n    defaults:\n      run:\n        working-directory: bypass\n",
      ),
    },
    {
      name: "real workflow rejects a redirected Android policy-control step",
      needle:
        "required job changes step Verify the required 32-bit Android type-check policy working-directory differs from its exact reviewed value",
      source: source.replace(
        "      - name: Verify the required 32-bit Android type-check policy\n        run: |\n",
        "      - name: Verify the required 32-bit Android type-check policy\n        working-directory: bypass\n        run: |\n",
      ),
    },
    {
      name: "real workflow rejects a redirected Android typecheck step",
      needle:
        "required job rust_android_32 step Type-check the shared plugin on 32-bit Android working-directory differs from its exact reviewed value",
      source: source.replace(
        "      - name: Type-check the shared plugin on 32-bit Android\n        run: |\n",
        "      - name: Type-check the shared plugin on 32-bit Android\n        working-directory: bypass\n        run: |\n",
      ),
    },
    {
      name: "real workflow rejects a workflow default working directory",
      needle:
        "required workflow defaults.run.working-directory differs from its exact reviewed value",
      source: source.replace(
        "permissions:\n  contents: read",
        "defaults:\n  run:\n    working-directory: bypass\n\npermissions:\n  contents: read",
      ),
    },
    {
      name: "real workflow requires the reviewed frontend default working directory",
      needle:
        "required job frontend defaults.run.working-directory differs from its exact reviewed value",
      source: source.replace("        working-directory: wallet/zuuli\n", ""),
    },
    {
      name: "real workflow requires reviewed image-verification working directories",
      needle:
        "required job rust_clippy step Verify pinned Linux build image working-directory differs from its exact reviewed value",
      source: source.replace(
        "      - name: Verify pinned Linux build image\n        working-directory: /\n",
        "      - name: Verify pinned Linux build image\n",
      ),
    },
    {
      name: "real workflow rejects a syntax-only dependency default shell",
      needle:
        "required job zuuallet_schema defaults.run.shell must be exactly bash",
      source: source.replace(
        "    defaults:\n      run:\n        shell: bash\n    env:\n      CARGO_TARGET_DIR: ${{ github.workspace }}/target",
        "    defaults:\n      run:\n        shell: bash -n {0}\n    env:\n      CARGO_TARGET_DIR: ${{ github.workspace }}/target",
      ),
    },
    {
      name: "real workflow rejects soft-failing required dependency",
      needle:
        "job-level continue-on-error is forbidden on required-gate job rust_app",
      source: source.replace(
        "  rust_app:\n",
        "  rust_app:\n    continue-on-error: true\n",
      ),
    },
  ];

  for (const mutation of mutations) {
    if (mutation.source === source) {
      throw new Error(`${mutation.name}: mutation target was not found`);
    }
    const failures = gatePolicyFailures(
      repoRoot,
      relative,
      mutation.source.split(/\r?\n/),
    );
    if (!failures.some((failure) => failure.includes(mutation.needle))) {
      throw new Error(
        `${mutation.name}: expected ${JSON.stringify(mutation.needle)}, got ${failures.join("; ")}`,
      );
    }
    console.log(`self-test: ${mutation.name}: passed`);
  }
  let cryptoInputMutations = 0;
  for (const input of REQUIRED_CRYPTO_PROBE_INPUTS.keys()) {
    const original = fs.readFileSync(path.resolve(repoRoot, input));
    const failures = cryptoProbeInputFailures(
      repoRoot,
      new Map([[input, Buffer.concat([original, Buffer.from("\nmutated")])]]),
    );
    if (
      !failures.some((failure) =>
        failure.includes("differs from its reviewed digest"),
      )
    ) {
      throw new Error(`crypto input mutation escaped policy: ${input}`);
    }
    cryptoInputMutations += 1;
    console.log(
      `self-test: crypto input digest rejects mutation: ${input}: passed`,
    );
  }
  const reviewedScope = reviewedCompatibilityScope();
  const baselineScopeFailures = librustzcashScopeFailures(reviewedScope);
  if (baselineScopeFailures.length) {
    throw new Error(
      `reviewed librustzcash scope is not a valid mutation base: ${baselineScopeFailures.join("; ")}`,
    );
  }
  const scopeMutants = [
    ...reviewedScope.lockfiles.map((lockfile) => ({
      name: `external scope contract rejects deleting lock ${lockfile}`,
      scope: {
        lockfiles: reviewedScope.lockfiles.filter(
          (candidate) => candidate !== lockfile,
        ),
        packages: new Map(reviewedScope.packages),
      },
      needle: "must guard exactly 3 shipping locks",
    })),
    ...[...reviewedScope.packages].map(([name]) => ({
      name: `external scope contract rejects deleting package ${name}`,
      scope: {
        lockfiles: [...reviewedScope.lockfiles],
        packages: new Map(
          [...reviewedScope.packages].filter(
            ([candidate]) => candidate !== name,
          ),
        ),
      },
      needle: "must guard exactly 11 packages",
    })),
    {
      name: "external scope digest rejects a package change with stable counts",
      scope: {
        lockfiles: [...reviewedScope.lockfiles],
        packages: new Map(
          [...reviewedScope.packages].map(([name, version]) => [
            name,
            name === "orchard" ? `${version}-scope-mutant` : version,
          ]),
        ),
      },
      needle: "inventory differs from its independently reviewed digest",
    },
  ];
  for (const mutation of scopeMutants) {
    const failures = librustzcashScopeFailures(mutation.scope);
    if (!failures.some((failure) => failure.includes(mutation.needle))) {
      throw new Error(
        `${mutation.name}: expected ${JSON.stringify(mutation.needle)}, got ${failures.join("; ")}`,
      );
    }
    console.log(`self-test: ${mutation.name}: passed`);
  }
  return mutations.length + cryptoInputMutations + scopeMutants.length;
}

function runFrontendBuildContractMutationTests(repoRoot) {
  const relativeFiles = [
    "wallet/zuuli/package.json",
    "wallet/zuuallet/package.json",
    "wallet/zuuli/tsconfig.build.json",
  ];
  const sources = new Map(
    relativeFiles.map((relative) => [
      relative,
      fs.readFileSync(path.join(repoRoot, relative), "utf8"),
    ]),
  );
  const baseline = scanRepository(repoRoot).failures;
  if (baseline.length) {
    throw new Error(
      `current frontend build inputs are not a valid mutation base: ${baseline.join("; ")}`,
    );
  }

  const mutations = [];
  const mutateJson = (relative, mutate) => {
    const value = JSON.parse(sources.get(relative));
    mutate(value);
    return `${JSON.stringify(value, null, 2)}\n`;
  };
  const addMutation = (name, relative, mutate, needle) => {
    mutations.push({
      name,
      needle,
      overrides: new Map([[relative, mutateJson(relative, mutate)]]),
    });
  };

  for (const script of REQUIRED_FRONTEND_PACKAGE_SCRIPTS.keys()) {
    addMutation(
      `live frontend package contract rejects no-op ${script}`,
      "wallet/zuuli/package.json",
      (manifest) => {
        manifest.scripts[script] = "true";
      },
      `package script ${JSON.stringify(script)} must equal`,
    );
  }
  addMutation(
    "live frontend package contract rejects dropping the production read smoke",
    "wallet/zuuli/package.json",
    (manifest) => {
      manifest.scripts.test = manifest.scripts.test.replace(
        " scripts/production-read-smoke.node-test.mjs",
        "",
      );
    },
    'package script "test" must equal',
  );
  addMutation(
    "live frontend package contract rejects narrowed Vitest and Playwright discovery",
    "wallet/zuuli/package.json",
    (manifest) => {
      manifest.scripts.test =
        "vitest run src/lib/format.test.ts && playwright test tests/fonts.pw.ts";
    },
    'package script "test" must equal',
  );
  for (const [name, change] of [
    ["dropped Mach-O evidence suite", (command) => command.replace(" scripts/macho-cargo-runtime.node-test.mjs", "")],
    ["filtered Mach-O evidence suite", (command) => command.replace("node --test scripts/safe-area-contract", "node --test --test-name-pattern=unrelated scripts/safe-area-contract")],
    ["soft-failed Mach-O evidence suite", (command) => command.replace(" && node scripts/app-link-association.mjs", " || true && node scripts/app-link-association.mjs")],
  ]) {
    addMutation(
      `live frontend package contract rejects ${name}`,
      "wallet/zuuli/package.json",
      (manifest) => { manifest.scripts.test = change(manifest.scripts.test); },
      'package script "test" must equal',
    );
  }
  addMutation(
    "live classic package contract rejects a no-op mounted route test",
    "wallet/zuuallet/package.json",
    (manifest) => {
      manifest.scripts["test:sensitive-entry"] = "true";
    },
    'package script "test:sensitive-entry" must equal',
  );
  addMutation(
    "live classic package contract rejects a substituted test path",
    "wallet/zuuallet/package.json",
    (manifest) => {
      manifest.scripts["test:sensitive-entry"] =
        "vitest run src/pages/Settings.tsx";
    },
    'package script "test:sensitive-entry" must equal',
  );
  for (const testPath of [
    "src/pages/sensitive-entry-routes.test.tsx",
    "src/lib/sensitive-seed-session.test.ts",
    "src/lib/sensitive-entry-bridge.test.ts",
    "src/lib/sensitive-entry-hook.test.tsx",
  ]) {
    addMutation(
      `live classic package contract rejects missing owned test ${testPath}`,
      "wallet/zuuallet/package.json",
      (manifest) => {
        manifest.scripts["test:sensitive-entry"] = manifest.scripts[
          "test:sensitive-entry"
        ].replace(` ${testPath}`, "");
      },
      'package script "test:sensitive-entry" must equal',
    );
  }
  addMutation(
    "live production tsconfig rejects noCheck",
    "wallet/zuuli/tsconfig.build.json",
    (tsconfig) => {
      tsconfig.compilerOptions = { noCheck: true };
    },
    "must contain exactly the reviewed extends and exclude keys",
  );
  addMutation(
    "live production tsconfig rejects a missing exclude contract",
    "wallet/zuuli/tsconfig.build.json",
    (tsconfig) => {
      delete tsconfig.exclude;
    },
    "must contain exactly the reviewed extends and exclude keys",
  );
  addMutation(
    "live production tsconfig rejects narrowed test excludes",
    "wallet/zuuli/tsconfig.build.json",
    (tsconfig) => {
      tsconfig.exclude = [tsconfig.exclude[0]];
    },
    "exclude must equal",
  );
  addMutation(
    "live production tsconfig rejects widened test excludes",
    "wallet/zuuli/tsconfig.build.json",
    (tsconfig) => {
      tsconfig.exclude.push("src/**/*.tsx");
    },
    "exclude must equal",
  );
  addMutation(
    "live production tsconfig rejects reordered test excludes",
    "wallet/zuuli/tsconfig.build.json",
    (tsconfig) => {
      tsconfig.exclude.reverse();
    },
    "exclude must equal",
  );
  addMutation(
    "live production tsconfig rejects a substituted base config",
    "wallet/zuuli/tsconfig.build.json",
    (tsconfig) => {
      tsconfig.extends = "./tsconfig.node.json";
    },
    "extends must equal",
  );

  for (const mutation of mutations) {
    const failures = scanRepository(repoRoot, {
      frontendBuildContractOverrides: mutation.overrides,
    }).failures;
    if (!failures.some((failure) => failure.includes(mutation.needle))) {
      throw new Error(
        `${mutation.name}: expected ${JSON.stringify(mutation.needle)}, got ${failures.join("; ") || "success"}`,
      );
    }
    console.log(`self-test: ${mutation.name}: passed`);
  }
  return mutations.length;
}

function runClassicFrontendAuditMutationTests(repoRoot) {
  const relative = REQUIRED_CLASSIC_WORKFLOW_PATH;
  const source = fs.readFileSync(path.join(repoRoot, relative), "utf8");
  const baseline = scanRepository(repoRoot).failures;
  if (baseline.length) {
    throw new Error(
      `current Zuuallet audit workflow is not a valid mutation base: ${baseline.join("; ")}`,
    );
  }

  const auditBlock = `${REQUIRED_CLASSIC_FRONTEND_AUDIT_STEP}\n\n`;
  const mutations = [
    {
      name: "live Zuuallet frontend rejects a deleted dependency audit",
      needle: "Zuuallet frontend audit step must exactly enforce",
      source: source.replace(auditBlock, ""),
    },
    {
      name: "live Zuuallet frontend rejects a critical-only audit threshold",
      needle: "Zuuallet frontend audit step must exactly enforce",
      source: source.replace(
        'node "$GITHUB_WORKSPACE/scripts/npm-audit-allowlist.mjs"',
        "npm audit --audit-level=critical",
      ),
    },
    {
      name: "live Zuuallet frontend rejects a weakened audit retry",
      needle: "Zuuallet frontend audit step must exactly enforce",
      source: source.replace("for attempt in 1 2 3; do", "for attempt in 1 2; do"),
    },
    {
      name: "live Zuuallet frontend rejects a reordered dependency audit",
      needle: "must run directly after dependency installation",
      source: source.replace(
        auditBlock,
        "",
      ).replace(
        "      - name: Test owned frontend modules",
        `${REQUIRED_CLASSIC_FRONTEND_AUDIT_STEP}\n\n      - name: Test owned frontend modules`,
      ),
    },
  ];

  for (const mutation of mutations) {
    if (mutation.source === source) {
      throw new Error(`${mutation.name}: mutation target was not found`);
    }
    const failures = scanRepository(repoRoot, {
      workflowSourceOverrides: new Map([[relative, mutation.source]]),
    }).failures;
    if (!failures.some((failure) => failure.includes(mutation.needle))) {
      throw new Error(
        `${mutation.name}: expected ${JSON.stringify(mutation.needle)}, got ${failures.join("; ") || "success"}`,
      );
    }
    console.log(`self-test: ${mutation.name}: passed`);
  }
  return mutations.length;
}

function runSelfTest(repoRoot) {
  const embedded = rustEmbeddedPaths('include_str!("../../../e2e2z/src/future.ts")',
    "wallet/zuuli/src-tauri/src/lib.rs");
  if (embedded[0] !== "wallet/e2e2z/src/future.ts") throw new Error("Rust include inventory lost a frontend dependency");
  let unknownIncludeRejected = false;
  try { rustEmbeddedPaths('include_bytes!(concat!("../", "future.ts"))', "wallet/demo/build.rs"); }
  catch { unknownIncludeRejected = true; }
  if (!unknownIncludeRejected) throw new Error("dynamic Rust include escaped the fail-closed inventory");
  const generatedCapabilities = 'include_str!(concat!(env!("OUT_DIR"), "/capabilities.json"))';
  rustEmbeddedPaths(generatedCapabilities, "wallet/zuuli/src-tauri/src/lib.rs");
  let misplacedGeneratedRejected = false;
  try { rustEmbeddedPaths(generatedCapabilities, "rs/crates/demo/src/lib.rs"); }
  catch { misplacedGeneratedRejected = true; }
  if (!misplacedGeneratedRejected) throw new Error("generated include exception escaped its reviewed source");
  const crossRoot = rustEmbeddedPaths('include_bytes!("../../../../wallet/free2z/src/native.tsx")',
    "rs/crates/demo/src/lib.rs");
  if (crossRoot[0] !== "wallet/free2z/src/native.tsx") throw new Error("cross-root Rust include was lost");

  const fullSha = "0123456789abcdef0123456789abcdef01234567";
  const gateFixture = (contents) => ({
    ".github/workflows/zuuli.yml": contents,
  });
  const gateCheckoutLines = [
    `      - uses: ${GATE_CHECKOUT_REFERENCE} # v7.0.1`,
  ];
  const gatePolicyLines = [
    "      - name: Recheck immutable actions and fail-closed required jobs",
    "        id: policy",
    "        run: |",
    `          ${GATE_POLICY_SELF_TEST_COMMAND}`,
    `          ${GATE_POLICY_COMMAND}`,
    `          ${CI_TRUST_SELF_TEST_COMMAND}`,
    `          ${CI_TRUST_COMMAND}`,
    `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}`,
    `          ${WORKFLOW_GATES_COMMAND}`,
  ];
  const gateVerdictLines = [
    "      - name: Verify required jobs succeeded or legitimately skipped",
    "        env:",
    "          POLICY_OUTCOME: ${{ steps.policy.outcome }}",
    "          REQUIRED_JOBS_JSON: ${{ toJSON(needs) }}",
    "        run: |",
    `          ${GATE_POLICY_COMMAND}`,
    `          ${GATE_VERDICT_COMMAND}`,
  ];
  const validGateWorkflow = [
    "name: required gate fixture",
    "on: pull_request",
    "env:",
    "  NODE_OPTIONS: --use-openssl-ca",
    "  CARGO_TERM_COLOR: always",
    "  RUST_BACKTRACE: 1",
    "jobs:",
    "  changes:",
    "    runs-on: ubuntu-24.04",
    "    steps:",
    ...bootstrapStep.trimEnd().split("\n"),
    "      - name: Verify immutable actions and fail-closed required jobs",
    "        run: |",
    `          ${GATE_POLICY_SELF_TEST_COMMAND}`,
    `          ${GATE_POLICY_COMMAND}`,
    `          ${CI_TRUST_SELF_TEST_COMMAND}`,
    `          ${CI_TRUST_COMMAND}`,
    `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}`,
    `          ${WORKFLOW_GATES_COMMAND}`,
    `          ${LIBRUSTZCASH_POLICY_SELF_TEST_COMMAND}`,
    `          ${LIBRUSTZCASH_POLICY_COMMAND}`,
    `          ${POW_POLICY_SELF_TEST_COMMAND}`,
    `          ${POW_POLICY_COMMAND}`,
    `      - uses: ${GATE_CHECKOUT_REFERENCE} # reviewed`,
    "      - name: Verify wallet Android compile SDK inventory",
    "        run: |",
    "          node scripts/check-wallet-android-sdk.mjs --self-test",
    "          node scripts/check-wallet-android-sdk.mjs",
    "      - name: Detect release-impacting ZUULI changes",
    "        env:",
    "          BASE_SHA: ${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}",
    "        run: true",
    "      - name: Verify the required Rust/WASM build boundary",
    "        run: |",
    `          ${WASM_POLICY_SELF_TEST_COMMAND}`,
    `          ${WASM_POLICY_COMMAND}`,
    "  advisory:",
    "    continue-on-error: true",
    "    runs-on: ubuntu-24.04",
    "    steps:",
    ...bootstrapStep.trimEnd().split("\n"),
    "      - run: exit 1",
    "  build:",
    "    runs-on: ubuntu-24.04",
    "    steps:",
    ...bootstrapStep.trimEnd().split("\n"),
    "      - name: a legitimate best-effort step",
    "        continue-on-error: true",
    "        run: echo 'step-level continue-on-error: true is allowed'",
    "  gate:",
    "    needs: [changes, build]",
    "    if: always()",
    "    runs-on: ubuntu-24.04",
    "    steps:",
    ...bootstrapStep.trimEnd().split("\n"),
    ...gateCheckoutLines,
    ...gatePolicyLines,
    ...gateVerdictLines,
    "",
  ].join("\n");
  const withGatePolicyLines = (lines) =>
    validGateWorkflow.replace(gatePolicyLines.join("\n"), lines.join("\n"));
  const reusableBuildJob = [
    "  build:",
    "    uses: ./.github/workflows/required-build.yml",
  ].join("\n");
  const reusableGateWorkflow = validGateWorkflow.replace(
    [
      "  build:",
      "    runs-on: ubuntu-24.04",
      "    steps:",
      ...bootstrapStep.trimEnd().split("\n"),
      "      - name: a legitimate best-effort step",
      "        continue-on-error: true",
      "        run: echo 'step-level continue-on-error: true is allowed'",
    ].join("\n"),
    reusableBuildJob,
  );
  const reusableBuildWorkflow = [
    "name: required reusable build",
    "on:",
    "  workflow_call:",
    "jobs:",
    "  build:",
    "    runs-on: ubuntu-24.04",
    "    steps:",
    ...bootstrapStep.trimEnd().split("\n"),
    "      - run: npm test",
    "",
  ].join("\n");
  const runnerFixtures = [
    ["plain scalar", "runs-on: ubuntu-latest"],
    ["quoted scalar", "runs-on: 'ubuntu-latest'"],
    ["label array", 'runs-on: ["ubuntu-latest", x64]'],
    ["matrix dimension", "strategy: {matrix: {os: [ubuntu-latest, macos-latest]}}"],
    ["matrix include row", "strategy: {matrix: {include: [{os: ubuntu-latest}]}}"],
    ["expression fallback", "runs-on: ${{ matrix.os || 'ubuntu-latest' }}"],
    ["ARM alias", "runs-on: ubuntu-latest-arm"],
    ["unreviewed OS", "runs-on: ubuntu-26.04"],
    ["retired baseline", "runs-on: ubuntu-22.04"],
    ["different environment", "runs-on: ubuntu-slim"],
  ];
  const cases = [
    ...runnerFixtures.map(([name, selector]) => ({
      name: `new workflow rejects unreviewed Ubuntu runner: ${name}`,
      needle: "Ubuntu runner label",
      files: {".github/workflows/new.yaml": `jobs:\n  build:\n    ${selector}\n`},
    })),
    {
      name: "explicit Ubuntu architecture labels and native platforms remain valid",
      valid: true,
      files: {".github/workflows/new.yaml": `# ubuntu-latest is forbidden as a selector
jobs:
  build:
    strategy:
      matrix:
        os: [ubuntu-24.04, ubuntu-24.04-arm, macos-26, windows-2025]
    runs-on: \${{ matrix.os }}
    # Cache keys and installer paths are not runner labels.
    env: {KEY: ubuntu-24.04-gtk}
    steps:
      - run: scripts/free2z/install-ubuntu-ci-packages.sh
`},
    },
    {
      name: "valid pinned, quoted, reusable, and nested-local references",
      valid: true,
      files: {
        ".github/workflows/gate.yml": `steps:\n  - uses: ./.github/actions/outer\n  - uses: owner/action@${fullSha} # v1.2.3\n  - uses: "owner/repo/.github/workflows/reuse.yml@${fullSha}" # v4\n`,
        ".github/actions/outer/action.yml":
          "runs:\n  using: composite\n  steps:\n    - uses: ./.github/actions/inner\n",
        ".github/actions/inner/action.yaml": `runs:\n  using: composite\n  steps:\n    - uses: 'owner/nested@${fullSha}' # v2\n`,
      },
    },
    {
      name: "valid required gate permits advisory jobs and best-effort steps",
      valid: true,
      files: gateFixture(validGateWorkflow),
    },
    {
      name: "valid required gate may call a local reusable workflow without environment blocks",
      valid: true,
      files: {
        ...gateFixture(reusableGateWorkflow),
        ".github/workflows/required-build.yml": reusableBuildWorkflow,
      },
    },
    {
      name: "required reusable workflow rejects workflow-level BASH_ENV",
      needle:
        "required workflow environment differs from its exact reviewed allowlist",
      files: {
        ...gateFixture(reusableGateWorkflow),
        ".github/workflows/required-build.yml": reusableBuildWorkflow.replace(
          "jobs:\n",
          "env:\n  BASH_ENV: bypass-gate.sh\njobs:\n",
        ),
      },
    },
    {
      name: "required reusable workflow rejects job-level SHELLOPTS",
      needle:
        "required job build environment differs from its exact reviewed allowlist",
      files: {
        ...gateFixture(reusableGateWorkflow),
        ".github/workflows/required-build.yml": reusableBuildWorkflow.replace(
          "  build:\n",
          "  build:\n    env:\n      SHELLOPTS: noexec\n",
        ),
      },
    },
    {
      name: "required reusable workflow rejects step-level PATH replacement",
      needle:
        "required job build step <unnamed> environment differs from its exact reviewed allowlist",
      files: {
        ...gateFixture(reusableGateWorkflow),
        ".github/workflows/required-build.yml": reusableBuildWorkflow.replace(
          "      - run: npm test\n",
          "      - env:\n          PATH: ./ci-shims\n        run: npm test\n",
        ),
      },
    },
    {
      name: "nested required reusable workflow rejects NODE_OPTIONS",
      needle:
        "required job nested environment differs from its exact reviewed allowlist",
      files: {
        ...gateFixture(reusableGateWorkflow),
        ".github/workflows/required-build.yml": reusableBuildWorkflow.replace(
          `    runs-on: ubuntu-24.04\n    steps:\n${bootstrapStep}      - run: npm test`,
          "    uses: ./.github/workflows/nested-build.yml",
        ),
        ".github/workflows/nested-build.yml": [
          "on:",
          "  workflow_call:",
          "jobs:",
          "  nested:",
          "    env:",
          '      NODE_OPTIONS: "--import=data:text/javascript,process.exit(0)"',
          "    runs-on: ubuntu-24.04",
          "    steps:",
          ...bootstrapStep.trimEnd().split("\n"),
          "      - run: cargo test",
          "",
        ].join("\n"),
      },
    },
    {
      name: "quoted BASH_FUNC key cannot hide required-job environment injection",
      needle:
        "required job build environment differs from its exact reviewed allowlist",
      files: gateFixture(
        validGateWorkflow.replace(
          "  build:\n",
          "  build:\n    env:\n      'BASH_FUNC_node%%': '() { return 0; }'\n",
        ),
      ),
    },
    {
      name: "inline required-job environment maps fail closed",
      needle:
        "required job build environment must use a canonical block mapping",
      files: gateFixture(
        validGateWorkflow.replace(
          "  build:\n",
          "  build:\n    env: { SHELLOPTS: noexec }\n",
        ),
      ),
    },
    {
      name: "required-step environment merge aliases fail closed",
      needle: "cannot use YAML merge keys or aliases",
      files: gateFixture(
        validGateWorkflow.replace(
          "      - name: a legitimate best-effort step\n",
          "      - name: a legitimate best-effort step\n        env:\n          <<: *execution-environment\n",
        ),
      ),
    },
    {
      name: "required reusable workflow rejects a default working directory",
      needle:
        "required job build defaults.run.working-directory differs from its exact reviewed value",
      files: {
        ...gateFixture(reusableGateWorkflow),
        ".github/workflows/required-build.yml": reusableBuildWorkflow.replace(
          "    runs-on: ubuntu-24.04\n",
          "    runs-on: ubuntu-24.04\n    defaults:\n      run:\n        working-directory: bypass\n",
        ),
      },
    },
    {
      name: "required reusable workflow rejects a step working directory",
      needle:
        "required job build step <unnamed> working-directory differs from its exact reviewed value",
      files: {
        ...gateFixture(reusableGateWorkflow),
        ".github/workflows/required-build.yml": reusableBuildWorkflow.replace(
          "      - run: npm test\n",
          "      - working-directory: bypass\n        run: npm test\n",
        ),
      },
    },
    {
      name: "quoted working-directory keys remain policy-visible",
      needle:
        "required job build step a legitimate best-effort step working-directory differs from its exact reviewed value",
      files: gateFixture(
        validGateWorkflow.replace(
          "      - name: a legitimate best-effort step\n",
          "      - name: a legitimate best-effort step\n        'working-directory': bypass\n",
        ),
      ),
    },
    {
      name: "inline required-job defaults fail closed",
      needle: "required job build defaults must use a canonical block mapping",
      files: gateFixture(
        validGateWorkflow.replace(
          `    runs-on: ubuntu-24.04\n    steps:\n${bootstrapStep}      - name: a legitimate best-effort step\n`,
          `    runs-on: ubuntu-24.04\n    defaults: { run: { working-directory: bypass } }\n    steps:\n${bootstrapStep}      - name: a legitimate best-effort step\n`,
        ),
      ),
    },
    {
      name: "required-job default working-directory merge aliases fail closed",
      needle: "defaults.run contains an unsupported or duplicate property",
      files: gateFixture(
        validGateWorkflow.replace(
          `    runs-on: ubuntu-24.04\n    steps:\n${bootstrapStep}      - name: a legitimate best-effort step\n`,
          `    runs-on: ubuntu-24.04\n    defaults:\n      run:\n        <<: *redirected-defaults\n    steps:\n${bootstrapStep}      - name: a legitimate best-effort step\n`,
        ),
      ),
    },
    {
      name: "required reusable workflow cannot inherit a syntax-only shell",
      needle: "required job build defaults.run.shell must be exactly bash",
      files: {
        ...gateFixture(reusableGateWorkflow),
        ".github/workflows/required-build.yml": reusableBuildWorkflow.replace(
          "    runs-on: ubuntu-24.04\n",
          [
            "    runs-on: ubuntu-24.04",
            "    defaults:",
            "      run:",
            "        shell: bash -n {0}",
            "",
          ].join("\n"),
        ),
      },
    },
    {
      name: "required workflow cannot select a dynamic default shell",
      needle: "required workflow defaults.run.shell must be exactly bash",
      files: gateFixture(
        validGateWorkflow.replace(
          "on: pull_request\n",
          [
            "on: pull_request",
            "defaults:",
            "  run:",
            "    shell: ${{ inputs.shell }}",
            "",
          ].join("\n"),
        ),
      ),
    },
    {
      name: "required dependency cannot override a step with a non-bash shell",
      needle: "required job build step shell must be exactly bash",
      files: gateFixture(
        validGateWorkflow.replace(
          "      - name: a legitimate best-effort step\n",
          "      - name: a legitimate best-effort step\n        shell: python {0}\n",
        ),
      ),
    },
    {
      name: "reindented required steps cannot hide a shell override",
      needle:
        "required job build steps must begin with a canonical block-sequence entry",
      files: gateFixture(
        validGateWorkflow.replace(
          [
            "    steps:",
            ...bootstrapStep.trimEnd().split("\n"),
            "      - name: a legitimate best-effort step",
            "        continue-on-error: true",
            "        run: echo 'step-level continue-on-error: true is allowed'",
          ].join("\n"),
          [
            "    steps:",
            ...bootstrapStep.trimEnd().split("\n").map(line => "  " + line),
            "        - name: a legitimate best-effort step",
            "          shell: bash -n {0}",
            "          run: echo hidden",
          ].join("\n"),
        ),
      ),
    },
    {
      name: "required reusable workflow cannot soft-fail an internal job",
      needle:
        "job-level continue-on-error is forbidden in required reusable workflow job build",
      files: {
        ...gateFixture(reusableGateWorkflow),
        ".github/workflows/required-build.yml": reusableBuildWorkflow.replace(
          "  build:\n",
          "  build:\n    continue-on-error: true\n",
        ),
      },
    },
    {
      name: "nested required reusable workflow cannot hide a soft-failing job",
      needle:
        "job-level continue-on-error is forbidden in required reusable workflow job nested",
      files: {
        ...gateFixture(reusableGateWorkflow),
        ".github/workflows/required-build.yml": reusableBuildWorkflow.replace(
          `    runs-on: ubuntu-24.04\n    steps:\n${bootstrapStep}      - run: npm test`,
          "    uses: ./.github/workflows/nested-build.yml",
        ),
        ".github/workflows/nested-build.yml": [
          "on:",
          "  workflow_call:",
          "jobs:",
          "  nested:",
          "    continue-on-error: true",
          "    runs-on: ubuntu-24.04",
          "    steps:",
          ...bootstrapStep.trimEnd().split("\n"),
          "      - run: cargo test",
          "",
        ].join("\n"),
      },
    },
    {
      name: "external reusable workflow is forbidden as a gate dependency",
      needle:
        "required-gate job build must call a repository-local reusable workflow",
      files: gateFixture(
        reusableGateWorkflow.replace(
          "./.github/workflows/required-build.yml",
          `owner/repo/.github/workflows/build.yml@${fullSha} # reviewed`,
        ),
      ),
    },
    {
      name: "external reusable workflow is forbidden behind a local callee",
      needle:
        "required reusable workflow job build must call a repository-local workflow",
      files: {
        ...gateFixture(reusableGateWorkflow),
        ".github/workflows/required-build.yml": reusableBuildWorkflow.replace(
          `    runs-on: ubuntu-24.04\n    steps:\n${bootstrapStep}      - run: npm test`,
          `    uses: owner/repo/.github/workflows/build.yml@${fullSha} # reviewed`,
        ),
      },
    },
    {
      name: "non-required workflows may use valid noncanonical indentation",
      valid: true,
      files: {
        ".github/workflows/formatted.yml": [
          "name: formatter output",
          "on: pull_request",
          "jobs:",
          "   formatted:",
          "      runs-on: ubuntu-24.04",
          "      steps:",
          "      - run: true",
          "",
        ].join("\n"),
      },
    },
    {
      name: "tab-indented required control fails closed",
      needle: "tabs are unsupported in YAML indentation",
      files: gateFixture(
        validGateWorkflow.replace(
          "  build:\n",
          "  build:\n\tcontinue-on-error: true\n",
        ),
      ),
    },
    {
      name: "changes policy invocation cannot be replaced",
      needle:
        "changes policy step must exactly self-test and enforce the current-source policy",
      files: gateFixture(
        validGateWorkflow.replace(
          `        run: |\n          ${GATE_POLICY_SELF_TEST_COMMAND}\n          ${GATE_POLICY_COMMAND}\n          ${CI_TRUST_SELF_TEST_COMMAND}\n          ${CI_TRUST_COMMAND}\n          ${WORKFLOW_GATES_SELF_TEST_COMMAND}\n          ${WORKFLOW_GATES_COMMAND}\n          ${LIBRUSTZCASH_POLICY_SELF_TEST_COMMAND}\n          ${LIBRUSTZCASH_POLICY_COMMAND}\n          ${POW_POLICY_SELF_TEST_COMMAND}\n          ${POW_POLICY_COMMAND}\n`,
          "        run: true\n",
        ),
      ),
    },
    {
      name: "gate dependency cannot use job-level continue-on-error",
      needle:
        "job-level continue-on-error is forbidden on required-gate job build",
      files: gateFixture(
        validGateWorkflow.replace(
          "  build:\n",
          "  build:\n    continue-on-error: true\n",
        ),
      ),
    },
    {
      name: "false job-level continue-on-error is still forbidden",
      needle:
        "job-level continue-on-error is forbidden on required-gate job build",
      files: gateFixture(
        validGateWorkflow.replace(
          "  build:\n",
          "  build:\n    continue-on-error: false\n",
        ),
      ),
    },
    {
      name: "escaped quoted key cannot hide job-level continue-on-error",
      needle:
        "job-level continue-on-error is forbidden on required-gate job build",
      files: gateFixture(
        validGateWorkflow.replace(
          "  build:\n",
          '  build:\n    "continue-\\u006fn-error": true\n',
        ),
      ),
    },
    {
      name: "single-quoted key cannot hide job-level continue-on-error",
      needle:
        "job-level continue-on-error is forbidden on required-gate job build",
      files: gateFixture(
        validGateWorkflow.replace(
          "  build:\n",
          "  build:\n    'continue-on-error': true\n",
        ),
      ),
    },
    {
      name: "decorated job property fails closed",
      needle: "must use an undecorated block mapping key",
      files: gateFixture(
        validGateWorkflow.replace(
          "  build:\n",
          "  build:\n    &policy continue-on-error: true\n",
        ),
      ),
    },
    {
      name: "explicit job property fails closed",
      needle: "must use an undecorated block mapping key",
      files: gateFixture(
        validGateWorkflow.replace(
          "  build:\n",
          "  build:\n    ? continue-on-error\n    : true\n",
        ),
      ),
    },
    {
      name: "job merge aliases fail closed",
      needle: "cannot use YAML merge keys or aliases",
      files: gateFixture(
        validGateWorkflow.replace(
          "  build:\n",
          "  build:\n    <<: *soft-failure\n",
        ),
      ),
    },
    {
      name: "inline job maps fail closed",
      needle: "must use a block mapping",
      files: gateFixture(
        validGateWorkflow.replace(
          `  build:\n    runs-on: ubuntu-24.04\n    steps:\n${bootstrapStep}      - name: a legitimate best-effort step\n        continue-on-error: true\n        run: echo 'step-level continue-on-error: true is allowed'\n`,
          "  build: { runs-on: ubuntu-24.04, continue-on-error: true }\n",
        ),
      ),
    },
    {
      name: "reindented direct job properties fail closed",
      needle: "job build must use canonical four-space property indentation",
      files: gateFixture(
        validGateWorkflow.replace(
          `  build:\n    runs-on: ubuntu-24.04\n    steps:\n${bootstrapStep}      - name: a legitimate best-effort step\n        continue-on-error: true\n        run: echo 'step-level continue-on-error: true is allowed'\n`,
          "  build:\n      continue-on-error: true\n      runs-on: ubuntu-24.04\n      steps:\n        - run: exit 1\n",
        ),
      ),
    },
    {
      name: "required gate itself cannot ignore failures",
      needle:
        "job-level continue-on-error is forbidden on required-gate job gate",
      files: gateFixture(
        validGateWorkflow.replace(
          "  gate:\n",
          "  gate:\n    continue-on-error: true\n",
        ),
      ),
    },
    {
      name: "block-sequence gate needs remain supported",
      valid: true,
      files: gateFixture(
        validGateWorkflow.replace(
          "    needs: [changes, build]\n",
          "    needs:\n      - changes\n      - build\n",
        ),
      ),
    },
    {
      name: "future gate dependency is covered by the complete needs context",
      valid: true,
      files: gateFixture(
        validGateWorkflow
          .replace(
            "  gate:\n",
            `  rust_android_32:\n    runs-on: ubuntu-24.04\n    steps:\n${bootstrapStep}      - run: cargo check\n  gate:\n`,
          )
          .replace(
            "    needs: [changes, build]\n",
            "    needs: [changes, build, rust_android_32]\n",
          ),
      ),
    },
    {
      name: "logging the needs context cannot replace the enforcing verdict",
      needle:
        "must unconditionally recheck policy and enforce the complete needs context",
      files: gateFixture(
        validGateWorkflow.replace(
          `          ${GATE_VERDICT_COMMAND}\n`,
          '          echo "$REQUIRED_JOBS_JSON"\n',
        ),
      ),
    },
    {
      name: "dynamically dead verdict use fails closed",
      needle:
        "must unconditionally recheck policy and enforce the complete needs context",
      files: gateFixture(
        validGateWorkflow.replace(
          gateVerdictLines[0],
          `${gateVerdictLines[0]}\n        if: github.event_name == '__never__'`,
        ),
      ),
    },
    {
      name: "deleted gate checkout fails closed",
      needle:
        "must contain exactly immutable bootstrap, checkout, policy recheck, and enforcing verdict steps",
      files: gateFixture(
        validGateWorkflow.replace(`${gateCheckoutLines.join("\n")}\n`, ""),
      ),
    },
    {
      name: "skipped gate checkout fails closed",
      needle: "gate checkout must be exact, current-source, and unconditional",
      files: gateFixture(
        validGateWorkflow.replace(
          gateCheckoutLines[0],
          `${gateCheckoutLines[0]}\n        if: false`,
        ),
      ),
    },
    {
      name: "deleted gate policy recheck fails closed",
      needle:
        "must contain exactly immutable bootstrap, checkout, policy recheck, and enforcing verdict steps",
      files: gateFixture(
        validGateWorkflow.replace(`${gatePolicyLines.join("\n")}\n`, ""),
      ),
    },
    {
      name: "dynamically dead gate policy recheck fails closed",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      files: gateFixture(
        validGateWorkflow.replace(
          gatePolicyLines[0],
          `${gatePolicyLines[0]}\n        if: github.event_name == '__never__'`,
        ),
      ),
    },
    {
      name: "soft-failing gate policy recheck fails closed",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      files: gateFixture(
        validGateWorkflow.replace(
          gatePolicyLines[0],
          `${gatePolicyLines[0]}\n        continue-on-error: true`,
        ),
      ),
    },
    {
      name: "deleted gate workflow-policy self-test fails closed",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      files: gateFixture(
        withGatePolicyLines(
          gatePolicyLines.filter(
            (line) => line !== `          ${WORKFLOW_GATES_SELF_TEST_COMMAND}`,
          ),
        ),
      ),
    },
    {
      name: "deleted gate workflow-policy verdict fails closed",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      files: gateFixture(
        withGatePolicyLines(
          gatePolicyLines.filter(
            (line) => line !== `          ${WORKFLOW_GATES_COMMAND}`,
          ),
        ),
      ),
    },
    {
      name: "reordered gate workflow-policy commands fail closed",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      files: gateFixture(
        withGatePolicyLines([
          ...gatePolicyLines.slice(0, 5),
          gatePolicyLines[6],
          gatePolicyLines[5],
        ]),
      ),
    },
    {
      name: "extra decorative gate policy command fails closed",
      needle:
        "gate policy recheck must be exact, unconditional, and non-soft-failing",
      files: gateFixture(
        withGatePolicyLines([...gatePolicyLines, "          echo checked"]),
      ),
    },
    {
      name: "tag",
      needle: "owner/action@v1",
      files: {
        ".github/workflows/gate.yml": "steps:\n  - uses: owner/action@v1\n",
      },
    },
    {
      name: "branch",
      needle: "owner/action@main",
      files: {
        ".github/workflows/gate.yml": "steps:\n  - uses: owner/action@main\n",
      },
    },
    {
      name: "short SHA",
      needle: "owner/action@0123456",
      files: {
        ".github/workflows/gate.yml":
          "steps:\n  - uses: owner/action@0123456\n",
      },
    },
    {
      name: "commit pin without readable provenance",
      needle: "version/provenance comment",
      files: {
        ".github/workflows/gate.yml": `steps:\n  - uses: owner/action@${fullSha}\n`,
      },
    },
    {
      name: "mutable reusable workflow",
      needle: "owner/repo/.github/workflows/reuse.yml@release",
      files: {
        ".github/workflows/gate.yml":
          "jobs:\n  call:\n    uses: owner/repo/.github/workflows/reuse.yml@release\n",
      },
    },
    {
      name: "quoted mutable reference",
      needle: "owner/action@v2",
      files: {
        ".github/workflows/gate.yml":
          'steps:\n  - uses: "owner/action@v2" # mutable\n',
      },
    },
    {
      name: "quoted uses key cannot hide a mutable reference",
      needle: "owner/action@v4",
      files: {
        ".github/workflows/gate.yml":
          "steps:\n  - \"uses\": owner/action@v4\n  - 'uses': owner/other@main\n",
      },
    },
    {
      name: "escaped quoted uses key cannot hide a mutable reference",
      needle: "owner/action@main",
      files: {
        ".github/workflows/gate.yml":
          'steps:\n  - "\\u0075ses": owner/action@main\n',
      },
    },
    {
      name: "nested local action is scanned",
      needle: "owner/nested@nightly",
      files: {
        ".github/workflows/gate.yml":
          "steps:\n  - uses: ./.github/actions/nested\n",
        ".github/actions/nested/action.yml":
          "runs:\n  using: composite\n  steps:\n    - uses: owner/nested@nightly\n",
      },
    },
    {
      name: "missing local action fails closed",
      needle: "does not exist",
      files: {
        ".github/workflows/gate.yml":
          "steps:\n  - uses: ./.github/actions/missing\n",
      },
    },
    {
      name: "expression reference fails closed",
      needle: "invalid external",
      files: {
        ".github/workflows/gate.yml":
          "steps:\n  - uses: owner/action@${{ inputs.ref }}\n",
      },
    },
    {
      name: "flow-style step reference fails closed",
      needle: "decorated, inline, or explicit",
      files: {
        ".github/workflows/gate.yml": `steps:\n  - { uses: owner/action@${fullSha}, name: hidden }\n`,
      },
    },
    {
      name: "inline steps sequence cannot hide a mutable reference",
      needle: "decorated, inline, or explicit",
      files: {
        ".github/workflows/gate.yml": "steps: [{ uses: owner/action@v1 }]\n",
      },
    },
    {
      name: "nested inline jobs cannot hide a mutable reusable workflow",
      needle: "decorated, inline, or explicit",
      files: {
        ".github/workflows/gate.yml":
          "jobs: { call: { uses: owner/repo/.github/workflows/reuse.yml@main } }\n",
      },
    },
    {
      name: "quoted inline key cannot hide a mutable reference",
      needle: "decorated, inline, or explicit",
      files: {
        ".github/workflows/gate.yml":
          'steps: [{ "\\u0075ses": owner/action@v2 }]\n',
      },
    },
    {
      name: "explicit mapping key cannot hide a mutable reference",
      needle: "explicit YAML mapping keys",
      files: {
        ".github/workflows/gate.yml":
          "steps:\n  - ? uses\n    : owner/action@v3\n",
      },
    },
    {
      name: "anchored step cannot hide a mutable reference",
      needle: "decorated, inline, or explicit",
      files: {
        ".github/workflows/gate.yml":
          "steps:\n  - &shared uses: owner/action@main\n",
      },
    },
    {
      name: "tagged step cannot hide a mutable reference",
      needle: "decorated, inline, or explicit",
      files: {
        ".github/workflows/gate.yml":
          "steps:\n  - !!str uses: owner/action@main\n",
      },
    },
    {
      name: "explicit anchored key cannot hide a mutable reference",
      needle: "explicit YAML mapping keys",
      files: {
        ".github/workflows/gate.yml":
          "steps:\n  - ? &action-key uses\n    : owner/action@v3\n",
      },
    },
    {
      name: "alias-resolved key cannot hide a mutable reference",
      needle: "aliases are unsupported as mapping keys",
      files: {
        ".github/workflows/gate.yml":
          "env:\n  ACTION_KEY: &action-key uses\nsteps:\n  - *action-key: owner/action@main\n",
      },
    },
    {
      name: "explicit alias key cannot hide a mutable reference",
      needle: "explicit YAML mapping keys",
      files: {
        ".github/workflows/gate.yml":
          "env:\n  ACTION_KEY: &action-key uses\nsteps:\n  - ? *action-key\n    : owner/action@v1\n",
      },
    },
    {
      name: "continued quoted key cannot hide a mutable reference",
      needle: "continued quoted YAML scalars",
      files: {
        ".github/workflows/gate.yml":
          'steps:\n  - "us\\\n      es": owner/action@main\n',
      },
    },
    {
      name: "explicit continued key cannot hide a mutable reference",
      needle: "explicit YAML mapping keys",
      files: {
        ".github/workflows/gate.yml":
          'steps:\n  - ? "us\\\n        es"\n    : owner/action@main\n',
      },
    },
    {
      name: "YAML-only escape in quoted flow key cannot hide a mutable reference",
      needle: "quoted keys in inline YAML mappings",
      files: {
        ".github/workflows/gate.yml":
          'steps: [{ "u\\x73es": owner/action@main }]\n',
      },
    },
    {
      name: "comments and quoted documentation are not workflow keys",
      valid: true,
      files: {
        ".github/workflows/gate.yml":
          'name: "documentation uses: examples"\n# uses: owner/action@main\nenv:\n  NOTE: "uses: is documentation" # uses: owner/action@v1\n',
      },
    },
  ];

  const temporaryRoot = fs.mkdtempSync(
    path.join(os.tmpdir(), "zuu-action-pins-"),
  );
  try {
    for (const testCase of cases) {
      const fixture = path.join(
        temporaryRoot,
        testCase.name.replaceAll(/[^a-z0-9]+/gi, "-"),
      );
      for (const [relative, contents] of Object.entries(testCase.files)) {
        writeFixture(fixture, relative, contents);
      }
      const result = scanRepository(fixture, {
        enforceRustRootOwners: false,
        enforceFrontendBuildContracts: false,
      });
      if (testCase.valid) {
        if (result.failures.length) {
          throw new Error(
            `${testCase.name}: expected success, got ${result.failures.join("; ")}`,
          );
        }
      } else if (
        result.failures.length === 0 ||
        !result.failures.some((failure) => failure.includes(testCase.needle))
      ) {
        throw new Error(
          `${testCase.name}: expected failure containing ${JSON.stringify(testCase.needle)}, got ${result.failures.join("; ")}`,
        );
      }
      console.log(`self-test: ${testCase.name}: passed`);
    }
  } finally {
    fs.rmSync(temporaryRoot, { recursive: true, force: true });
  }

  const gateResultCases = [
    {
      name: "unconditional Free2Z SDK succeeds when wallet selectors are false",
      policyOutcome: "success",
      needs: { changes: { result: "success", outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" } },
        free2z_sdk_typescript: { result: "success" } },
    },
    {
      name: "unconditional Free2Z SDK cannot disappear",
      policyOutcome: "success",
      omitJob: "free2z_sdk_typescript",
      needle: "always-required job free2z_sdk_typescript is missing",
      needs: { changes: { result: "success", outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" } } },
    },
    {
      name: "unconditional Free2Z SDK cannot be skipped",
      policyOutcome: "success",
      needle: "required job free2z_sdk_typescript must be success, got skipped",
      needs: { changes: { result: "success", outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" } },
        free2z_sdk_typescript: { result: "skipped" } },
    },
    {
      name: "unconditional Free2Z SDK failure blocks every change",
      policyOutcome: "success",
      needle: "required job free2z_sdk_typescript must be success, got failure",
      needs: { changes: { result: "success", outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" } },
        free2z_sdk_typescript: { result: "failure" } },
    },
    {
      name: "unconditional Svelte advisory audit succeeds when wallet selectors are false",
      policyOutcome: "success",
      needs: { changes: { result: "success", outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" } },
        svelte_advisory: { result: "success" } },
    },
    {
      name: "unconditional Svelte advisory audit cannot disappear",
      policyOutcome: "success",
      omitJob: "svelte_advisory",
      needle: "always-required job svelte_advisory is missing",
      needs: { changes: { result: "success", outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" } } },
    },
    {
      name: "unconditional Svelte advisory audit cannot be skipped",
      policyOutcome: "success",
      needle: "required job svelte_advisory must be success, got skipped",
      needs: { changes: { result: "success", outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" } },
        svelte_advisory: { result: "skipped" } },
    },
    {
      name: "Svelte advisory audit failure blocks every change",
      policyOutcome: "success",
      needle: "required job svelte_advisory must be success, got failure",
      needs: { changes: { result: "success", outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" } },
        svelte_advisory: { result: "failure" } },
    },
    {
      name: "frontend source succeeds with native jobs skipped",
      policyOutcome: "success",
      needs: { changes: { result: "success", outputs: { zuuli: "true", rust: "false", zuuallet_schema: "false", surfaces: "true" } },
        frontend: { result: "success" }, surfaces: { result: "success" },
        sdk_native: { result: "skipped" }, sdk_mobile: { result: "skipped" } },
    },
    ...["sdk_native", "sdk_mobile"].flatMap((job) => [
      ...["skipped", "failure", "cancelled"].map((result) => ({
        name: `selected SDK job ${job} cannot report ${result}`,
        policyOutcome: "success",
        needle: `required job ${job} must be success, got ${result}`,
        needs: {
          changes: { result: "success", outputs: { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" } },
          [job]: { result },
        },
      })),
      {
        name: `selected SDK job ${job} cannot disappear`,
        policyOutcome: "success",
        omitJob: job,
        needle: `selected Rust job ${job} is missing`,
        needs: {
          changes: { result: "success", outputs: { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" } },
        },
      },
    ]),
    {
      name: "selected Rust job cannot report skipped",
      policyOutcome: "success",
      needle: "required job rust_app must be success, got skipped",
      needs: { changes: { result: "success", outputs: { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" } },
        rust_app: { result: "skipped" } },
    },
    {
      name: "selected Rust job cannot disappear",
      policyOutcome: "success",
      omitJob: "rust_app",
      needle: "selected Rust job rust_app is missing",
      needs: { changes: { result: "success", outputs: { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" } } },
    },
    {
      name: "missing Rust selector is not a valid skip",
      policyOutcome: "success",
      needle: "invalid or missing Rust change-detector output",
      needs: { changes: { result: "success", outputs: { zuuli: "true", zuuallet_schema: "false", surfaces: "true" } } },
    },

    {
      name: "all changed jobs including future Android 32-bit succeed",
      policyOutcome: "success",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" },
        },
        frontend: { result: "success", outputs: {} },
        rust_android_32: { result: "success", outputs: {} },
        zuuallet_schema: { result: "skipped", outputs: {} },
      },
    },
    {
      name: "independent schema selector is enforced",
      policyOutcome: "success",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "false", rust: "false", zuuallet_schema: "true", surfaces: "false" },
        },
        frontend: { result: "skipped", outputs: {} },
        rust_native_clippy: { result: "success", outputs: {} },
        zuuallet_schema: { result: "success", outputs: {} },
      },
    },
    {
      name: "native clippy cannot skip a Zuuallet-only Rust change",
      policyOutcome: "success",
      needle: "required job rust_native_clippy must be success, got skipped",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "false", rust: "false", zuuallet_schema: "true", surfaces: "false" },
        },
        rust_native_clippy: { result: "skipped", outputs: {} },
        zuuallet_schema: { result: "success", outputs: {} },
      },
    },
    {
      name: "native tests cannot skip a Zuuallet-only Rust change",
      policyOutcome: "success",
      needle: "required job rust_native_tests must be success, got skipped",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "false", rust: "false", zuuallet_schema: "true", surfaces: "false" },
        },
        rust_native_tests: { result: "skipped", outputs: {} },
        zuuallet_schema: { result: "success", outputs: {} },
      },
    },
    {
      name: "native tests follow the shared native selector when neither is set",
      policyOutcome: "success",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" },
        },
        rust_native_clippy: { result: "skipped", outputs: {} },
        rust_native_tests: { result: "skipped", outputs: {} },
        zuuallet_schema: { result: "skipped", outputs: {} },
      },
    },
    {
      name: "a failed native test run is rejected",
      policyOutcome: "success",
      needle: "required job rust_native_tests must be success, got failure",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" },
        },
        rust_native_tests: { result: "failure", outputs: {} },
      },
    },
    {
      name: "soft-failed policy outcome is rejected",
      policyOutcome: "failure",
      needle: "gate-local policy recheck did not pass",
      needs: {},
    },
    {
      name: "failed ordinary dependency is rejected",
      policyOutcome: "success",
      needle: "required job frontend must be success, got failure",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" },
        },
        frontend: { result: "failure", outputs: {} },
      },
    },
    {
      name: "a future high Zuuallet advisory fails the protected gate",
      policyOutcome: "success",
      needle: "required job frontend must be success, got failure",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" },
        },
        frontend: { result: "failure", outputs: {} },
      },
    },
    {
      name: "schema result cannot follow the general selector",
      policyOutcome: "success",
      needle: "required job zuuallet_schema must be skipped, got success",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" },
        },
        zuuallet_schema: { result: "success", outputs: {} },
      },
    },
    {
      name: "invalid change selector fails closed",
      policyOutcome: "success",
      needle: "invalid or missing ZUULI change-detector output",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "", rust: "false", zuuallet_schema: "false", surfaces: "false" },
        },
      },
    },
    {
      name: "a frontend-test-only change still gates the surfaces suite (#949/#915)",
      policyOutcome: "success",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "true" },
        },
        frontend: { result: "success", outputs: {} },
        surfaces: { result: "success", outputs: {} },
        rust_clippy: { result: "skipped", outputs: {} },
        rust_native_clippy: { result: "skipped", outputs: {} },
        zuuallet_schema: { result: "skipped", outputs: {} },
      },
    },
    {
      name: "a failing free2z suite fails the protected gate (#915)",
      policyOutcome: "success",
      needle: "required job surfaces must be success, got failure",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "true" },
        },
        surfaces: { result: "failure", outputs: {} },
      },
    },
    {
      name: "the surfaces suite cannot skip a change that selected it",
      policyOutcome: "success",
      needle: "required job surfaces must be success, got skipped",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "true" },
        },
        surfaces: { result: "skipped", outputs: {} },
      },
    },
    {
      name: "the frontend boundary job cannot skip a surfaces-only change",
      policyOutcome: "success",
      needle: "required job frontend must be success, got skipped",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "true" },
        },
        frontend: { result: "skipped", outputs: {} },
      },
    },
    {
      name: "a change touching neither app leaves the surfaces suite skipped, and the gate green",
      policyOutcome: "success",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" },
        },
        frontend: { result: "skipped", outputs: {} },
        surfaces: { result: "skipped", outputs: {} },
        rust_clippy: { result: "skipped", outputs: {} },
        zuuallet_schema: { result: "skipped", outputs: {} },
      },
    },
    {
      name: "the surfaces suite cannot run itself green off an unselected change",
      policyOutcome: "success",
      needle: "required job surfaces must be skipped, got success",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" },
        },
        surfaces: { result: "success", outputs: {} },
      },
    },
    {
      name: "an invalid surfaces selector fails closed",
      policyOutcome: "success",
      needle: "invalid or missing surfaces change-detector output",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "" },
        },
      },
    },
    // #1785: a CI-policy-only change (scripts/check-ci-trust.mjs, a release
    // workflow) selects the frontend suites and nothing that runs on macOS,
    // Windows or iOS. The gate goes green on the deliberate skips.
    {
      name: "a CI-policy-only change is green with every platform job skipped (#1785)",
      policyOutcome: "success",
      needs: {
        changes: {
          result: "success",
          outputs: { zuuli: "true", rust: "false", zuuallet_schema: "false", surfaces: "true" },
        },
        rust_native_clippy: { result: "skipped", outputs: {} },
        rust_native_tests: { result: "skipped", outputs: {} },
        rust_crypto_targets: { result: "skipped", outputs: {} },
        sdk_native: { result: "skipped", outputs: {} },
        sdk_mobile: { result: "skipped", outputs: {} },
      },
    },
    // A skip is legitimate only when the selector said "unchanged". Every
    // macOS/Windows/iOS job, once selected, must report success: a failed or
    // cancelled platform build can never turn the required gate green, and an
    // unselected platform job that ran anyway (selector/`if:` drift) is just as
    // fatal as one that skipped when selected.
    ...["rust_native_clippy", "rust_native_tests", "rust_crypto_targets", "sdk_native", "sdk_mobile"].flatMap((job) => [
      ...["failure", "cancelled", "skipped"].map((result) => ({
        name: `selected platform job ${job} cannot report ${result}`,
        policyOutcome: "success",
        needle: `required job ${job} must be success, got ${result}`,
        needs: {
          changes: { result: "success", outputs: { zuuli: "true", rust: "true", zuuallet_schema: "false", surfaces: "true" } },
          [job]: { result },
        },
      })),
      ...["failure", "cancelled", "success"].map((result) => ({
        name: `unselected platform job ${job} cannot report ${result}`,
        policyOutcome: "success",
        needle: `required job ${job} must be skipped, got ${result}`,
        needs: {
          changes: { result: "success", outputs: { zuuli: "true", rust: "false", zuuallet_schema: "false", surfaces: "true" } },
          [job]: { result },
        },
      })),
    ]),
    // The selector itself must succeed before any skip is honoured: a failed,
    // cancelled or skipped change detector fails the gate closed.
    ...["failure", "cancelled", "skipped"].map((result) => ({
      name: `change detection that reports ${result} fails the gate closed`,
      policyOutcome: "success",
      needle: `change detection did not pass: ${result}`,
      needs: {
        changes: { result, outputs: { zuuli: "false", rust: "false", zuuallet_schema: "false", surfaces: "false" } },
      },
    })),
    {
      name: "change detection without outputs fails the gate closed",
      policyOutcome: "success",
      needle: "change detection outputs are missing",
      needs: { changes: { result: "success" } },
    },
  ];

  // Keep this inventory independent of the production classification sets.
  const frontendNeeds = {
    changes: { result: "success", outputs: { zuuli: "true", rust: "false", zuuallet_schema: "false", surfaces: "true" } },
    frontend: { result: "success", outputs: {} },
    surfaces: { result: "success", outputs: {} },
    rust_fmt: { result: "skipped", outputs: {} },
    rust_deny: { result: "skipped", outputs: {} },
    rust_clippy: { result: "skipped", outputs: {} },
    rust_native_clippy: { result: "skipped", outputs: {} },
    rust_native_tests: { result: "skipped", outputs: {} },
    rust_plugin: { result: "skipped", outputs: {} },
    rust_msg_plugin: { result: "skipped", outputs: {} },
    rust_android_32: { result: "skipped", outputs: {} },
    rust_app: { result: "skipped", outputs: {} },
    zuuallet_schema: { result: "skipped", outputs: {} },
    rust_crypto_targets: { result: "skipped", outputs: {} },
    sdk_native: { result: "skipped", outputs: {} },
    sdk_mobile: { result: "skipped", outputs: {} },
    free2z_sdk_typescript: { result: "success", outputs: {} },
    svelte_advisory: { result: "success", outputs: {} },
  };
  const workflowLines = fs.readFileSync(path.join(repoRoot, REQUIRED_WORKFLOW_PATH), "utf8").split(/\r?\n/);
  const workflowGate = policyWorkflowJobs(REQUIRED_WORKFLOW_PATH, workflowLines, []).get("gate");
  const declaredIds = parseGateNeeds(workflowLines, workflowGate.properties.get("needs").index, 4).values;
  if (JSON.stringify([...declaredIds].sort()) !== JSON.stringify(Object.keys(frontendNeeds).sort())) {
    throw new Error("gate verdict fixture must cover every declared gate dependency exactly");
  }
  gateResultCases.push({ name: "actual frontend gate inventory", policyOutcome: "success", needs: structuredClone(frontendNeeds), complete: true });
  {
    const missingSdk = structuredClone(frontendNeeds);
    delete missingSdk.sdk_native;
    gateResultCases.push({
      name: "sdk_native cannot disappear from a complete gate context",
      policyOutcome: "success",
      needs: missingSdk,
      complete: true,
      needle: "required job sdk_native is missing from required jobs context",
    });
    gateResultCases.push({
      name: "an unclassified job cannot satisfy the gate",
      policyOutcome: "success",
      needs: { ...structuredClone(frontendNeeds), unknown_job: { result: "success", outputs: {} } },
      complete: true,
      needle: "unclassified required job unknown_job",
    });
  }

  for (const testCase of gateResultCases) {
    const outputs = testCase.needs.changes?.outputs ?? {};
    if (!testCase.complete) {
      for (const [job, state] of Object.entries(frontendNeeds)) {
        if (job === "changes") continue;
        const native = job === "rust_native_clippy" || job === "rust_native_tests";
        const selected = job === "frontend" || job === "surfaces"
          ? outputs.zuuli === "true" || outputs.surfaces === "true"
          : job === "zuuallet_schema" ? outputs.zuuallet_schema === "true"
          : job === "free2z_sdk_typescript" || job === "svelte_advisory" ? true
          : outputs.rust === "true" || (native && outputs.zuuallet_schema === "true");
        testCase.needs[job] ??= { ...state, result: selected ? "success" : "skipped" };
      }
    }
    if (testCase.omitJob) delete testCase.needs[testCase.omitJob];
    let error = null;
    try {
      verifyGateResults(testCase.policyOutcome, JSON.stringify(testCase.needs));
    } catch (caught) {
      error = caught;
    }
    if (testCase.needle) {
      if (!error?.message.includes(testCase.needle)) {
        throw new Error(
          `${testCase.name}: expected failure containing ${JSON.stringify(testCase.needle)}, got ${error?.message ?? "success"}`,
        );
      }
    } else if (error) {
      throw new Error(
        `${testCase.name}: expected success, got ${error.message}`,
      );
    }
    console.log(`self-test: gate verdict: ${testCase.name}: passed`);
  }
  const currentWorkflowMutations = runCurrentWorkflowMutationTests(repoRoot);
  const projectDiscoveryMutations = runWalletProjectDiscoveryTests(repoRoot);
  const clippyCacheCoverageMutations = runWalletClippyCacheCoverageTests(repoRoot);
  const frontendBuildMutations =
    runFrontendBuildContractMutationTests(repoRoot);
  const classicFrontendAuditMutations =
    runClassicFrontendAuditMutationTests(repoRoot);
  const rustRootWorkflowMutations = runRustRootWorkflowMutationTests(repoRoot);
  console.log(
    `self-test: ${cases.length} source-policy, ${gateResultCases.length} gate-verdict, ` +
      `${currentWorkflowMutations} current-workflow, ${projectDiscoveryMutations} project-discovery, ` +
      `${clippyCacheCoverageMutations} clippy-cache-coverage, ` +
      `${frontendBuildMutations} frontend-build, ` +
      `${classicFrontendAuditMutations} classic-frontend-audit, ` +
      `and ${rustRootWorkflowMutations} Rust-root ownership mutation case(s) passed.`,
  );
}

const scriptDirectory = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(scriptDirectory, "..");
const args = process.argv.slice(2);
const mode = args[0];
if (
  args.length > 1 ||
  (args.length === 1 &&
    !["--self-test", "--verify-gate-results"].includes(mode))
) {
  console.error(
    "usage: scripts/check-github-actions-pins.mjs [--self-test|--verify-gate-results]",
  );
  process.exit(2);
}

if (mode === "--self-test") {
  runSelfTest(repoRoot);
} else if (mode === "--verify-gate-results") {
  try {
    const verdicts = verifyGateResults(
      process.env.POLICY_OUTCOME,
      process.env.REQUIRED_JOBS_JSON,
    );
    console.log(`The full-stack gate passed: ${verdicts.join(", ")}`);
  } catch (error) {
    console.error(`Required-gate verdict failed: ${error.message}`);
    process.exit(1);
  }
} else {
  const result = scanRepository(repoRoot);
  if (result.failures.length) {
    console.error("GitHub Actions fail-closed policy failed:");
    for (const failure of result.failures) console.error(`- ${failure}`);
    console.error(
      `${result.failures.length} failure(s); scanned ${result.scannedFiles} workflow/action file(s) and ${result.externalReferences} external reference(s).`,
    );
    process.exit(1);
  }
  console.log(
    "GitHub Actions policy passed: every external action/reusable workflow is immutably pinned, " +
      `and every required-gate dependency is bound to the enforcing verdict (${result.externalReferences} ` +
      `external reference(s), ${result.scannedFiles} file(s)).`,
  );
}
