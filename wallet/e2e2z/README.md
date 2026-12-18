# e2e2z — the messaging surface

`cash.free2z.e2e2z`. One of the three apps ZUULI is being split into (#904),
scaffolded by #906 and filled in by phase 3 — the messaging surface moved here
out of ZUULI, which no longer has a `/messages` route or a Messages nav entry.

| App | Role | Privileged plugins |
| --- | --- | --- |
| `cash.free2z.zuuli` | wallet authority | `zcash` |
| `cash.free2z.free2z` | content — articles, live, AI, creator, search | none |
| **`cash.free2z.e2e2z`** | **messaging** | **`f2zmsg`** |

## What this surface holds, and what it must never hold

It holds device keys and a device credential. It never holds the Zcash seed.

That is not a compromise, it is the existing design:
`docs/free2z/messaging/ARCHITECTURE.md` §4.2 already separates **account keys**
(seed-derived, restorable) from **device keys** (OS CSPRNG, never seed-derived,
never exported), bound by a `DeviceCredential` that
`rs/crates/f2z-msg-identity/src/credential.rs` already implements. **Ongoing
messaging therefore never needs the seed — only enrollment does.**

So `src-tauri/Cargo.toml` links `tauri-plugin-f2zmsg` and never
`tauri-plugin-zcash`, and the capability files carry no `zcash:*` entry.

### Since #1022: enrolling on a phone, and the chat link

The history below is kept because it explains why the boundary looks the way it
does, but three things it says are no longer the whole story:

- **On iPhone and Android the gap is closed.** The screen offers "Enroll with
  ZUULI" (`src/features/messages/Enrollment.tsx`): it asks the engine whether
  the typed username can be a handle (`check_handle_eligibility`), **opens this
  device's contact queue at the relay**, sends ZUULI an
  `issue-device-credential-v2` request carrying the endpoint the relay issued
  over the App Link transport, waits (with cancel, and the request's own
  two-minute deadline), and installs the answer. ZUULI answers that family only
  after it has published this device in the directory and verified the log's
  receipt (ADR 0017 §4.1), so an install here means an entry was submitted;
  "Handle active" still waits for this device's **own** verified lookup.
  Declined, expired, ZUULI not installed or not ready, a handle the signed-in
  free2z account does not hold (`INTENT_HANDLE_UNAVAILABLE`), a build with no
  relay, a credential for another handle (the engine compares it to the handle
  requested, ADR 0016 §4) and storage that cannot keep a key each get their own
  words (`src/lib/enrollment/outcome.ts`). The handle shown is labeled as a
  *request*: free2z's directory decides whether it belongs to the account.
- **The screen reads enrollment.** `e2e2z_enrollment_status` is a seed-free
  app-crate read of this device's store. `enroll` still reaches the wallet
  authority, and `unenroll` still refuses.
- **Desktop and browser builds keep the standing gap.** The deep-link
  association is mobile-only, so `installAppLinkIntentTransport` leaves them on
  the fail-closed transport and the screen says "Enrollment happens in the
  wallet app".

The chat link, Contract B of #1022, is
`https://free2z.com/bridge/e2e2z/chat/#peer=<handle>`
(`src/lib/chat/chatLink.ts`). It is read on a cold start (`getCurrent`) and a
warm one (`onOpenUrl`), parsed strictly, and only ever fills in first contact:
it never sends anything. If the device is not enrolled, or its handle is not
active yet, the handle waits (for up to a day, on this device only) and is
filled in once first contact is available. Its exact path cannot collide with
the intent reply route, `/bridge/e2e2z/#res=…&rid=…`, which is now matched
exactly too.

Proved in a real browser by `tests/enrollment-flow.pw.ts`,
`tests/chat-link.pw.ts` and `tests/enrollment-gap.pw.ts` (the desktop case).

### The enrollment trio is deliberately absent

ZUULI registers three app-crate commands — `f2zmsg_enrollment_status`,
`f2zmsg_enroll`, `f2zmsg_unenroll` — which borrow the wallet seed from
`tauri-plugin-zcash`'s managed state *in-process* so the mnemonic never crosses
IPC (`docs/free2z/messaging/CLIENT-CONTRACT.md` §2.2). They are plugin-less app commands, so
no capability entry grants them and none should try.

Here there is no seed to borrow. Enrollment becomes a bridge call into the
wallet authority, which issues the `DeviceCredential` (#905). Until that
protocol lands there is no honest in-process implementation, so this crate
registers none of the trio and no capability addresses one.

The one command this crate *does* register is
`e2e2z_device_credential_keys` (`src-tauri/src/device.rs`): the **public**
halves of this device's key set, plus the contact endpoint it just opened, which
are exactly what an `issue-device-credential-v2` request carries. It calls
`tauri_plugin_f2zmsg::engine::Engine::prepare_device_with_endpoint`, which
samples from the OS CSPRNG, opens the contact queue at the relay — the
`contact_addr` the entry publishes is the relay's to issue, and only this device
learns it (ADR 0017 §4.1) — keeps the private halves in that process and hands
back nothing else. It
is an app-crate command for §2.2's reason — no `plugin:` prefix, no capability
entry — and it is deliberately not part of the contract's §3 plugin surface,
because it grants nothing. Generating that keypair in the renderer instead would
mean a second cryptographic implementation and a private key in a
garbage-collected JavaScript heap; `src/lib/enrollment/deviceKeys.ts` says so at
the top and holds no `crypto.subtle`.

**And the frontend fails closed rather than pretending.** The ported
`src/lib/messaging/bridge.ts` keeps all three in its declared command
population — `WIRE_COMMANDS`, `RESULTS` and `BridgeMethod` are one population
that `parity.test.ts` and `wallet/zuuli/scripts/messaging-contract.node-test.mjs`
hold to §3 of the contract, so deleting them would silently shrink the contract
instead of recording what this app cannot do. Every call refuses with a typed
`EnrollmentUnavailableError` carrying
`reason: "enrollment-requires-wallet-app"`, without ever reaching Tauri IPC, and
the screen renders that as a standing "enrollment happens in the wallet app"
state: no claim control, no conversation list, no engine start/stop, nothing
that reads as enrolled. Nothing synthesizes an `EnrollmentStatus` — every field
of one is a claim about the key transparency directory, and a fabricated
`enrolled: true` would show a handle nobody published.

`#905`'s `issue-device-credential` intent is the way out, and it **does not ship
before #461**: a custom-scheme deep link is not an authenticated channel, so no
transport is invented here.

**The caller half of that intent is built, and it is what `enroll` now runs.**
`src/lib/enrollment/` reads this device's public keys, builds the request
through `@free2z/wallet-shared` — the single intent-bridge implementation, the
one `wallet/zuuli/scripts/project-boundary.mjs` forbids a second of — and hands
it to `transport.ts`, which is the whole seam and which **rejects**. It rejects
before a device key set is sampled, and it rejects again inside `dispatch`
without consulting its own availability flag, so no single edit turns the
refusal into a success. Response handling is implemented and tested against
hand-assembled hostile bytes even though nothing can deliver one: correlation,
family, window, status, framing and the credential's own encoding each get a
case.

**The step after the response is built too, since #928.** A credential that came
back is installed by `e2e2z_install_device_credential`
(`src/lib/enrollment/installDeviceCredential.ts`), an app-crate command that
needs no capability and no `zcash:*` grant — possible only because
[ADR 0016](../../docs/free2z/messaging/decisions/0016-enrollment-sealing-boundary.md) moved
the seal at rest from the seed-derived `BackupWrapKey` to a per-device
`DeviceWrapKey` the engine samples itself. Before that, installing needed a
seed-derived key this app must never hold, so the round trip could not have
completed even with a transport. The same decision gives this app
`e2e2z_retry_device_unlock`: a seed-free exit from `locked`, which matters here
because the exit it replaced was ZUULI re-deriving the wrap key from the
mnemonic. Two arguments cross into the install — the credential's bytes and the
handle *this session asked for* — and a wrap key is not among them, which
`src-tauri/src/device.rs` asserts rather than merely states. What that validation proves is that the responder saw the request; it does
**not** prove the responder was ZUULI, because
`docs/free2z/intent-bridge/CALLER-AUTHENTICATION.md` §5 records that there is no
signature over responses. That is #461's job, not this code's.

Proved by `src/lib/messaging/enrollment-gap.test.ts` (the bridge refuses, never
invokes, never resolves), `src/features/messages/index.enrollment-gap.test.tsx`
(the screen renders the gap and offers nothing enrolled), and
`tests/enrollment-gap.pw.ts`, which runs a real browser against the **default**
build with a Tauri IPC host that registers the plugin and not the trio — the
exact shape `src-tauri/src/lib.rs` ships — and asserts no `f2zmsg_*` command was
ever invoked. The intent path adds `src/lib/enrollment/*.test.ts`,
`src/lib/messaging/enroll-intent.test.ts` — which drives a *fulfilled* wallet
response through the shipping code and asserts `enroll` **still** refuses —
`src/lib/messaging/enroll-chunk-failure.test.ts`, which does the same for a
lazily imported chunk that never loads, and
`scripts/authority-boundary.node-test.mjs`, which judges the three routes seed
authority could arrive by **and** holds `setIntentTransport` to test files plus
one named production module — `src/lib/enrollment/appLinkTransport.ts`, #461's
reviewed App Link transport — so dispatch authority cannot be installed by one
call from anywhere else in the renderer. `docs/free2z/intent-bridge/CONFORMANCE.md` records the
mutation matrix, including the two mutations that survive and why.

## Capabilities: named commands, never the blanket grant

Both `src-tauri/capabilities/default.json` and `mobile.json` list the messaging
commands one by one — the same reviewed set
`wallet/zuuli/scripts/mobile-webview-authority.mjs` holds ZUULI's mobile webview
to, so the two cannot drift into disagreeing about what a messaging client
needs. `f2zmsg:default` is never used.

`f2zmsg:allow-set-relay-trust` is deliberately absent, for the same reason it is
absent from ZUULI's mobile grant: it is how a user opts in to a relay
advertising `transport_security: "none"`, the one grant in the set that is a
security downgrade. `add_relay` already refuses such a relay, so a build that
never grants the opt-in cannot be talked into routing messages in the clear.

Enforced by `wallet/zuuli/scripts/surface-capability-authority.mjs` (policy —
which commands this surface may hold) and
`scripts/check-tauri-plugin-permissions.mjs` (existence — that every identifier
is a command the plugin registers), both inside the required `gate`.

## What moved, and what came with it

- `src/features/messages/` — the screen, first contact, the transcript, and the
  browser-guarantee notice (§11.1).
- `src/lib/messaging/` — `bridge.ts`, `events.ts`, `types.ts`, `mock.ts`, the
  handle-eligibility fixtures and their tests.
- The five shared UI primitives the surface actually imports — `button`,
  `callout`, `input`, `skeleton`, `PageHeader` — plus `lib/utils.ts`, the
  Tailwind token layer and the bundled Plex faces. Copied, not imported:
  `wallet/zuuli/scripts/project-boundary.mjs` forbids one wallet project from
  reaching into another's tree, and a shared build config would be exactly that.

It brought **no** store, **no** wallet library and **no** session: the surface
never depended on them, which is what made the extraction a move.

Imports here are relative rather than `@/`-aliased, because this app has no
`vite.config.ts` (see below) and therefore no alias to resolve.

## CSP

As tight as ZUULI's, and it stays that way: this surface renders no remote
content, so `frame-src 'none'` costs nothing here and
`surface-capability-authority.mjs` asserts it. Unlike `wallet/free2z`, there is
no future relaxation planned.

## No `vite.config.ts`, on purpose

Same reason as `wallet/free2z` — see that README's section of the same name, and
the comment on `viteBuildsVerified` in
`wallet/zuuli/scripts/project-boundary.node-test.mjs`.

## Commands

Use Node.js 24.x (CI: `24.22.2`) or 22.x from 22.12.0 (CI: `22.23.4`)
for Vitest 5.

```bash
npm ci
npm run typecheck && npm run typecheck:tests
npx vitest run
node --test scripts/ui-copy-truncation.node-test.mjs
npx playwright test
npm run build
cargo check --locked --all-targets --manifest-path src-tauri/Cargo.toml
```

CI: `.github/workflows/wallet-surfaces.yml` (advisory build coverage) plus the
required `gate` in `.github/workflows/zuuli.yml`, whose change detector selects
`wallet/e2e2z/*`.

`npx playwright test` starts two dev servers on purpose, because this app has
two truthful states: `VITE_MOCK=1` for the fixture data layer, which is the only
way to reach a transcript without a running relay, and the default build, where
enrollment refuses and the screen has to say so rather than hang.

The app icon is a placeholder.

## Mobile release

The iOS and Android projects live under `src-tauri/gen/apple` and
`src-tauri/gen/android` and are **committed**, the way ZUULI's are. They are
generated by `tauri ios init` / `tauri android init`, but the tree carries a
handful of reviewed corrections on top of the generator's output; see
`scripts/release-identity.mjs`, which asserts each of them and fails the build
if one is lost.

The pipeline is `.github/workflows/e2e2z-release.yml`, mirroring
`.github/workflows/zuuli-release.yml`: it fires on a `push` to `main` that
changes `release.json`, or on manual dispatch against an exact source SHA. Every
platform is built by a credential-free job that attests what it produced, signed
by a separate job in the protected `e2e2z-app-stores` environment, and verified
again afterwards. The workflow's header comment explains why this app gets its
own environment rather than sharing ZUULI's.

**A merge never uploads.** The `push` path always resolves `target=ios`,
`dry_run=true` (#969, the same rule as `free2z-release.yml`): merging a build
bump builds, signs and runs `altool --validate-app`, then stops before the step
that would submit. Releasing to a store is a `workflow_dispatch` with
`dry_run: false` — a human choosing to publish. `scripts/release-path.node-test.mjs`
fails the gate if the push path's target or dry-run value drifts, or if a store
upload call appears outside a `DRY_RUN` guard.

`scripts/mobile-release.sh android [--upload]` is the operator path for the same
Android artifact from a workstation.

### Apple is ready; Play is not, and that still blocks Android

Neither store record could be created from an API, so both had to be made by
hand and then recorded in `store-identity.json`. One of them has been:

- **App Store Connect — created.** The app record exists for
  `cash.free2z.e2e2z`, and so does its App Store distribution profile,
  `e2e2z appstore ci` (UUID `ce910824-c3e3-44c0-b53e-435d15a4a091`), issued
  against the Corpora `F9AV5HKF6N` distribution certificate. A `target: ios`
  release therefore clears the `prepare` job's store preflight.
- **Google Play Console — missing.** e2e2z is going TestFlight-first, so no
  listing has been created and no upload key exists. `target: android` and
  `target: mobile` still stop in the first job, printing what a human must go
  and do.

`node scripts/store-identity.mjs --require=apple --require=android` prints the
remaining list; drop `--require=android` to see the iOS lane pass. The two lanes
are checked independently on purpose — recording one store's facts must never
quietly vouch for the other's, and `--self-test` pins that asymmetry so it
cannot drift silently.

Clearing `prepare` is not the same as being able to upload. A TestFlight run
also needs the Apple secrets in the protected `e2e2z-app-stores` environment:
`APPLE_PROVISIONING_PROFILE_BASE64`, `APPLE_DISTRIBUTION_CERTIFICATE_BASE64`,
its password, and `ASC_KEY_BASE64` are all installed there.

One field in `store-identity.json` is recorded but never read by this release
path: `google.appSigningCertificateSha256`, the fingerprint `assetlinks.json`
needs. Play App Signing generates it, so it is readable only from Play Console
(Setup → App integrity → App signing) once the listing exists. It is tracked in
#461.

### Android permissions

The manifest declares exactly one: `INTERNET`. e2e2z has no camera, no
microphone and no wallet, so none of ZUULI's other permissions apply, and
`release-identity.mjs` fails the build if a second one appears. The merged
manifest that ships also carries
`cash.free2z.e2e2z.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION`, a signature-level
self-permission `androidx.core` injects; the release workflow asserts that set
exactly, so a third entry is a red build.

Backups are off: `allowBackup=false` plus `backup_rules.xml` and
`data_extraction_rules.xml` excluding every domain, so device keys and the
message store cannot leave the device through a cloud backup or a
device-to-device transfer.

### Building the mobile artifacts locally

```bash
source scripts/android-toolchain-env.sh   # pins NDK 27.0.12077973, API 29
npm run build
./node_modules/.bin/tauri android build --ci --aab -- --locked
node scripts/normalize-generated-android-manifest.mjs && git diff --exit-code

./node_modules/.bin/tauri ios build --ci --no-sign --archive-only \
  --config '{"build":{"beforeBuildCommand":null}}' -- --locked
node scripts/normalize-generated-ios-project.mjs && git diff --exit-code
```

Both normalizers exist because the build rewrites generated files in ways that
are not changes — trailing whitespace from the deep-link plugin, quoting and
trailing newlines from xcodegen — and the release proves the committed project
is the one that was built with `git diff --exit-code`.
