# Releasing ZUULI

ZUULI ships from one reviewed commit under one immutable identity. Do not copy a
"current" version or build number from this runbook: read and verify the
canonical identity from the release source every time:

```bash
npm run release:verify
jq -er '.version + "+" + (.build | tostring)' release.json
```

The verifier prints the identity only after proving that the marketing version,
Apple build, Android `versionCode`, application identifier, and every other
generated representation agree.

## Pre-merge execution evidence for release steps

Every new or materially changed step in `.github/workflows/zuuli-release.yml`
must be backed before its implementation PR merges by at least one of these
reviewable dispositions:

1. successful execution through a non-publishing dry-run path that reaches the
   step without weakening its normal failure policy;
2. a mutation-sensitive fixture or checker that exercises the step's pure
   computation and is proven to reject a deliberately corrupted input; or
3. an explicit entry in [`../STATUS.md`](../STATUS.md) naming the untested path,
   why it cannot safely execute before release, and the decision to ship or
   defer the affected target.

A credential-free packaging smoke proves only the equivalent package-building
and inspection logic it actually runs. It is not proof that a protected
credential-bearing job, external signing/notarization service, cleanup path, or
store transaction ran. Cross-compilation likewise proves compilation, not
target-native execution. Record those boundaries without upgrading fixture or
packaging evidence into protected-release evidence.

Workflow run links record job conclusions, but uploaded evidence is deliberately
retention-bounded rather than permanent: credential handoffs expire after 1 day,
packaging artifacts after 14 days, and protected finalizer and release-index
artifacts after 90 days. Record artifact identities and retention limits without
describing these expiring uploads as durable archives.

## SBOM scope and artifact binding

An SBOM name must state what was actually scanned. `*.artifact.sbom.cdx.json`
documents an unpacked shipped payload; `*.source.sbom.cdx.json` documents the
checkout and is not evidence about package contents. Both carry
`free2z:inventory-scope` metadata so downstream automation need not infer scope
from a filename.

The packaging smoke workflow scans the unsigned Android AAB, iOS app ZIP,
Linux AppImage/deb/rpm packages, macOS app ZIP, and macOS layout DMG. The
protected release scans the signed Android AAB, iOS IPA, Linux
AppImage/deb/rpm packages, notarized macOS app ZIP, and notarized macOS DMG.
For each artifact the release train:

1. validates archive member paths and unpacks the actual package;
2. runs Syft on that unpacked root;
3. adds a complete, digest-bearing inventory of every regular file and a
   target-bearing inventory of every safe symlink;
4. writes a separate binding record containing the exact artifact and SBOM
   SHA-256 digests and byte counts; and
5. independently re-extracts the exact digest-bound archive into a fresh
   private temporary root and re-inventories that payload before the release
   manifest and build-provenance attestation are created. Verification never
   accepts the mutable root that Syft scanned as evidence of shipped bytes.

ZIP extraction rejects escaping symlinks. DMGs are mounted read-only at a
private mountpoint, copied with a walker that never follows symlinks (including
the canonical absolute `/Applications` link), and detached before Syft runs.
AppImages are parsed as ELF without invoking their runtime; checked arithmetic
over every section extent locates the Type 2 payload, and the SquashFS v4
boundary and UTF-8 member listing are validated before extraction. `dpkg-deb`
and `rpm2archive` emit data archives without running package scripts. Normalized
DEB control fields and RPM header-query fields are captured in the Syft scan
root and bound as package components, while the release verifier parses and
materializes tar members itself rather than invoking package installers.
Any omitted, altered, duplicate, escaping, or unsupported payload entry fails
closed. Archive size, entry-count, and expanded-byte ceilings bound extraction
resource use. The release manifest then hashes the artifact, SBOM, and binding
record, and protected jobs attest every member of `release-artifacts`.

`wallet/zuuli/syft.yaml` is only the labeled source inventory. It excludes
`node_modules`, `target`, `dist`, and `release-artifacts` and selects no file
metadata, so it is a lockfile inventory. The workflow policy fails if an
artifact scan uses that config, scans `wallet/zuuli` itself, or if
`syft-artifact.yaml` grows the same excludes. Windows has no job in
`zuuli-packaging.yml` or `zuuli-release.yml`, so there is no Windows package
to scan and the source inventory is not used in its place.

One #379 acceptance item remains separate from artifact fidelity: the release
train does not yet reconcile each source-declared dependency set with the
components discovered in every Android, iOS, Linux, and macOS artifact SBOM.
Until a fail-closed cross-inventory policy and positive/negative fixtures cover
every platform boundary, the exact artifact inventories must not be described
as declared-dependency reconciliation.

The reusable `scripts/macho-cargo-runtime.mjs` reader is groundwork for
**Refs #379**. It is not wired into packaging or release scans.
`collectMachOCargoRuntime({ executable, cargoManifest, cargoLock, targets })`
accepts explicit `{ target, features }` entries, recovers `.dep-v0` from every
thin/fat slice, and reconciles each slice against its own target-filtered,
locked Cargo runtime graph. `verifyMachOCargoRuntime({ binding, ...options })`
independently repeats that collection and rejects any binding difference.
The binding includes the whole executable, slice ranges/digests, recovered
compressed/JSON evidence digests, Cargo.lock digest, and per-target graph.
The reader does not execute or modify binaries. It deliberately accepts only
64-bit little-endian baseline arm64/x86_64 executables with `LC_BUILD_VERSION`
for macOS, iOS device, or iOS simulator; arm64e, legacy platform commands,
32-bit images and dylibs fail closed. Fat32/fat64 tables in either byte order
must contain exactly the requested targets, with consistent platform, CPU
headers, non-overlapping slices, and one bounded regular evidence section per
slice. Limits are 256 MiB per binary, 8 slices, 4096 load commands/4 MiB of
commands per slice, 1 MiB compressed/8 MiB decoded evidence, and 10,000 packages.

The section name/segment and format-8 expectations were checked against the
[checksum-pinned cargo-auditable 0.7.5 crate](https://static.crates.io/crates/cargo-auditable/cargo-auditable-0.7.5.crate)
(`src/object_file.rs`, `src/sbom_precursor.rs`; SHA-256
`cd121127b91d68074770a620544182345d7db56d03dcbd85316ab11e54a5b1bc`).
`npm run test:artifact-sbom` includes checkable synthetic binary mutations and
real Cargo target-filtered reconciliation. With `clang`, `ld64.lld-18`, and
`llvm-lipo-18` available it also links tiny thin/universal Mach-O executables
containing fixture audit JSON and verifies those exact bytes. Those fixtures
prove parser/reconciliation behavior, not that a shipped Apple binary kept
`.dep-v0` through link, lipo, sign, or archive. The shared decoder also retains
real ELF/objcopy coverage. Android, iOS, and macOS package and release builds
pass the pinned `scripts/run-with-cargo-auditable.sh` wrapper, as the Linux
package and release builds already did, so Cargo can embed dependency metadata.
Mach-O `.dep-v0` verification, Android Cargo runtime evidence, Gradle
`runtimeClasspath` reconciliation, and Vite/Rollup bundle-graph reconciliation
are not done. No source sidecar or source-SBOM equality substitutes for
embedded shipped data.

`release.json` schema v2 is the source of truth. It must remain valid UTF-8 and
byte-canonical pretty-printed JSON; the verifier uses fatal UTF-8 decoding and
compares the original bytes with the canonical serialization, rejecting invalid
bytes plus duplicate or escaped property names before their last-value-wins
semantics can hide ambiguity. `npm run
release:verify` fails if the npm, Cargo, Tauri, generated Xcode, or generated
Gradle representation disagrees. Never fix a release mismatch with Tauri's
`--ignore-version-mismatches` switch. The same contract pins
`iosUsesNonExemptEncryption` to `false`; verification requires both the source
and generated iOS plists to carry the matching Boolean.

`build-info.json` separately pins the release channel embedded in the app and
recorded in artifact provenance. It is canonical, schema-bound build metadata,
not a version/build decision and not a store-release trigger. The bundle loader
and release manifest both read this same file; `npm run release:verify` rejects
channel/schema drift. Version and build remain exclusively owned by
`release.json`, while each artifact's full source SHA distinguishes its exact
bytes.

The train pins Node `24.22.2`, Rust `1.97.1`, Java `21.0.12`, Xcode `26.6`,
Android SDK/build tools `36`/`36.0.0`, Android NDK `27.0.12077973`, Gradle
`8.14.3` with its distribution checksum, Bundletool `1.18.3` by its published
SHA-256 digest, Fastlane `2.243.0` through a checksum-bearing Bundler `4.0.3`
lockfile, and Syft `1.50.0`. Action dependencies are commit-SHA pinned. Upgrade
these together in a reviewed dependency PR.

## Build cache trust boundary

Packaging and protected release share target-specific Rust dependency caches so
reruns do not rebuild the entire Zcash graph. Cache identity includes the host,
Rust environment, Cargo manifests/lockfiles, and an explicit Xcode or Android
NDK/ABI discriminator in the action's effective `shared-key`. Cargo validates
its fingerprints when restored artifacts are used. The action prunes crates in
the configured `wallet/zuuli/src-tauri` workspace root before saving; path
dependencies outside that root, including the shared Zcash plugin and vendored
Zcash crates, may be restored when their fingerprints still match. Every final
package is freshly produced. Caches are an optimization, not release evidence
or a trust substitute; the cache-free canary proves the complete graph from
source.

Only credential-free `ZUULI / packaging smoke` pushes on `main` may save these
caches. Pull requests and manual runs restore only, preventing large native PR
entries from evicting the release families.
Protected source-build jobs explicitly restore without saving. The separate
credential-bearing Android and Apple jobs do not restore or save any cache and
never receive a source build tree. Never cache `node_modules`,
frontend output, Gradle/Xcode native build trees, packages, `release-artifacts`,
provisioning profiles, Keychains, keystores, API keys, or runner-temporary
directories. `node scripts/verify-ci-cache-policy.mjs` enforces this topology.

The scheduled packaging run skips all Rust caches and rebuilds the Android,
iOS-device, Linux, and macOS release targets cold. Manual operators can dispatch
the same proof with `cold_rust_cache=true`. Pull-request cache entries are scoped
by GitHub to that PR merge ref; the cache cleanup workflow runs from trusted base
code when the PR closes and deletes only entries returned for that exact ref. A
daily recovery sweep handles missed close events and older npm/Gradle entries,
but deletes an entry only after its ref matches `refs/pull/<number>/merge` and GitHub's pull
request API confirms that exact PR is closed. Repository cache eviction may make
a release build cold, but must never affect correctness.

## One-time owner bootstrap

The owner has created both store records and the dedicated automation
principals. Their current state is recorded here so a fresh operator does not
repeat bootstrap work or substitute unrelated credentials.

### App Store Connect (Corpora Inc)

1. The explicit App ID `cash.free2z.zuuli` exists under team `F9AV5HKF6N`.
2. App Store Connect app `6799322201` is `ZUULI`, bundle
   `cash.free2z.zuuli`, SKU `zuuli-ios`, with `en-US` localization.
3. The protected environment currently contains an Admin ASC key, dedicated
   ZUULI Apple Distribution certificate, and profile `ZUULI App Store CI`. CI
   verifies the profile's team, application identifier, UUID, and certificate
   linkage before it signs. Admin is not accepted as the final least-privilege
   state: an owner must replace it with the minimum App Store Connect role that
   passes upload, build-status reconciliation, and internal-group assignment,
   then record that protected-run evidence. Repository tests cannot prove the
   external role, so Apple publication and issue closure remain blocked until
   that owner-side evidence exists.
4. Maintain exactly one internal TestFlight group named `ZUULI Internal Testers`.
   The name and internal-only requirement are fixed in
   `scripts/asc-testflight.mjs`; ordinary release and read-only recovery refuse
   a missing, duplicate, or external group. The protected bootstrap transaction
   below is the only automation allowed to create it. Group membership remains
   an owner-managed App Store Connect concern. Automation never reads or logs
   tester resources or email addresses. The exempt-encryption declaration
   described below is embedded in each package; do not answer the same question
   differently in App Store Connect.

### Google Play (Corpora)

1. In Play Console **All apps → Create app**, create `ZUULI` for
   `cash.free2z.zuuli`, accept Play App Signing, and finish the mandatory app,
   policy, data-safety, and tester setup pages.
2. Generate a dedicated upload key, back it up offline, and retain the same key
   for future updates. Play App Signing protects the app-signing key; CI holds
   only the replaceable upload key.
3. Create a dedicated Google Cloud service account, enable the Android Publisher
   API, and grant that principal release permission to ZUULI only. The dedicated
   principal is
   `corpan-play-verifier@corpora1.iam.gserviceaccount.com`; the release script
   rejects a different service-account document.
4. Let the protected workflow attempt the first signed AAB through the Publisher
   API. If Google returns its package-initialization blocker, upload that exact
   signed AAB to the internal-testing release once in Play Console; subsequent
   protected uploads use the API.

The Play app record already exists for `cash.free2z.zuuli`, and the dedicated
principal has been granted ZUULI admin access. Fastlane's Play JSON-key
validation succeeds for this account. Build `0.1.0+1` completed the first API
upload to the internal track, and `0.1.0+2` confirmed the repeatable protected
path. Subsequent protected releases use the same dedicated principal and upload
key. Do not weaken the account check or upload a debug key.

Internal tester eligibility remains in the owner-selected Play Console
email-list mode during 0.1.x testing (#296). No repository workflow adds,
migrates, or removes testers. The Publisher API cannot enumerate or manage the
Console email-list membership. The protected read-only store audit reports the
owner-declared mode and whether the API exposes a conflicting Google Groups
configuration, without emitting addresses or claiming email-list eligibility
was verified. Run the offline boundary tests before changing this path:

```bash
npm run test:store-listing
```

Primary references:

- Apple: https://developer.apple.com/help/app-store-connect/manage-builds/upload-builds/
- Apple distribution: https://developer.apple.com/documentation/xcode/distributing-your-app-for-beta-testing-and-releases
- Apple exact-build query: https://developer.apple.com/documentation/appstoreconnectapi/get-v1-builds
- Apple internal-state values: https://developer.apple.com/documentation/appstoreconnectapi/internalbetastate
- Apple group relationship: https://developer.apple.com/documentation/appstoreconnectapi/post-v1-betagroups-_id_-relationships-builds
- Android signing: https://developer.android.com/studio/publish/app-signing
- Google Publisher tracks: https://developers.google.com/android-publisher/tracks
- Tauri iOS/App Store: https://v2.tauri.app/distribute/app-store/
- Tauri Google Play: https://v2.tauri.app/distribute/google-play/

### Store listing source and protected audit

`store/manifest.json` and `store/locales/` are the canonical locale mapping,
proposed copy, classification proposals, and exact media contract. Phase B has
four source- and hash-pinned screenshot candidates for every required device
class, but `publicationReady` remains false while unshipped backend dependencies
tracked internally, owner verification of the minimum Apple credential role
required by #371, the repository Actions policy required by #373, plus
owner/legal copy and visual approval. The candidates are not assertions about
live store media. Run:

```bash
npm run store:validate
npm run test:store-listing
node scripts/store-screenshot-capture.mjs --verify-reproducible # immutable image, two passes
npm run store:validate -- --publish  # must fail during Phase B
```

Capture builds the production Vite bundle with all `VITE_*` overrides removed
and refuses Vite environment files that a production build would load, serves
it only on loopback, and intercepts a narrow allowlist of exact anonymous
public API reads using explicitly fictional locale fixtures. It never enables
application mock mode. The immutable image digest, browser version, UTC/fixed
clock, viewport/DPR, safe areas, rendered-text hashes, image hashes, source
digest, and contract digest live in `store/{capture,capture-record}.json`.
Unexpected external requests, loading states, overflow, wrong dimensions,
duplicate pixels, stale source, private identities, or mock/debug disclosure
fail closed. `node scripts/store-screenshot-capture.mjs --write` is the only
writer and does two identical
passes before replacing candidate files. Source and contract digests are checked
before and after config parsing, build, both capture passes, and replacement, so
concurrent input drift fails instead of being attributed to the wrong source.
It has no store credential or upload path.

The attempted creator-profile surface failed its real 800px/tablet geometry and
was corrected in #432, and Search clear-control duplication was corrected in
#254. Both surfaces must be revalidated in
the final readable-scale visual review rather than hidden with capture-only CSS.

The protected `ZUULI / Store listing read-only audit` workflow compares current
App Store Connect and Play state with an exact current `main` source SHA. Apple
requests are GET-only. Google requires an ephemeral edit to read listings and
images; the audit always deletes it and never sends PUT or commit. Its evidence
contains locale/media counts and status booleans only—never remote copy, image
URLs, Google Group addresses, or tester identities. A provider failure still
uploads this sanitized evidence when available, including a fixed operation
stage such as `listings`, `internal-track`, or `images:phoneScreenshots`. Stages
come from a code allowlist, never a provider URL or response. If a primary audit
failure is followed by failure to delete its temporary Play edit, evidence also
sets `temporaryEditCleanupFailed: true` while retaining the primary stage. The
workflow then fails after credential cleanup; an artifact is not a successful
audit verdict.

The Publisher API does not expose Play Console email-list membership. An exact
empty `Testers` resource therefore means zero API-visible Google Groups, not
zero internal testers; the audit preserves the owner-declared email-list mode
and never reads or changes tester identities.

Dispatch only after the source has merged:

```bash
source_sha=$(git rev-parse origin/main)
gh workflow run zuuli-store-audit.yml --ref main \
  -f "source_sha=$source_sha" \
  -f provider=both
```

The public App Store lookup returning no record or the public Play page
returning 404 does not prove anything about protected/internal listing state.
Only the authenticated audit is authoritative. Its Play tester-mode result can
detect an API-visible Google Groups configuration but cannot enumerate Console
email-list membership; that limitation is part of the evidence, not success
claimed by inference.

`ZUULI / Store listing publication gate` is protected by the same serialized
environment. Phase B intentionally contains no store writer and no publication
credentials: exact current SHA, release identity, locale allowlist, offline
tests, and `--publish` validation all precede a terminal fail-closed stop. A
later reviewed publication phase must add mocked provider writes and
fresh readback before that stop can be replaced. Never dispatch it as evidence
of publication while `publicationReady` is false.

### Native Checkout return gate

The shipping mobile manifests register two exact private-use routes under the
existing `cash.free2z.zuuli` scheme: OAuth at `oauth/callback` and Checkout at
`checkout/return`. Android must contain separate browsable intent filters for
those host/path pairs; iOS registers the scheme and the TypeScript parser
enforces host/path. `src-tauri` tests pin that generated configuration.

Before releasing card purchase changes, use signed-in staging accounts on both
iOS and Android and verify all four cases: success and cancel with ZUULI warm,
then success and cancel after terminating ZUULI while Checkout is open. The
system browser must first land on the canonical Free2Z HTTPS page; its fallback
may open only
`cash.free2z.zuuli://checkout/return?code=<signed-claim>`. Every return must
navigate to Wallet funding and refresh the authoritative session and balance.
Cancel says cancelled; success says processing until the verified
webhook-authored credit exists, then reports the confirmed 2Z amount. A
correlated processing token is non-authoritative and cannot itself produce a
payment-success message. A browser redirect alone is never success evidence.

The current build does not claim the Free2Z HTTPS host as an iOS universal link
or Android app link (`appLink: false`). Do not enable that capability until the
production signing identifiers/fingerprints are served from both platform
association files on every canonical environment. The HTTPS page plus exact
private-use fallback is the supported path meanwhile. Native return readiness
depends on an unshipped backend capability tracked internally. Until that
capability is available, the app falls back to the `web` return mode, so card
checkout returns to the Free2Z HTTPS page instead of into ZUULI. Treat a native
return that never arrives as a possible external readiness gap before
suspecting the client.

## Local release dry run

Credentials are paths or environment values; never paste a private key, service
account document, seed phrase, or password into a command line. Disable shell
tracing (`set +x`) before loading them. The scripts reject symlink credential
paths, a partial Android signing setup, and dirty source trees. Python 3 is a
release prerequisite: the standard-library plist verifier preserves duplicate
evidence that Apple's semantic plist tools discard.

Store signing is intentionally separated from source builds. The protected
workflow first runs every source/dependency-controlled step in jobs that cannot
access the protected environment: Android produces one unsigned universal AAB
containing all four shipped ABIs, iOS produces a `--no-sign --archive-only`
archive, and macOS produces a `--no-sign` universal app plus the Tauri-created
DMG layout. Those exact-SHA artifacts carry closed member inventories,
checksums, source records, and GitHub provenance attestations before entering a
signing job.

The signing jobs do not check out source and never run npm, Cargo, Tauri,
CocoaPods, an Xcode build/archive action, or a project build hook. iOS uses only
`xcodebuild -exportArchive`; macOS uses `codesign`, `hdiutil`, `notarytool`, and
`stapler`, replacing the app inside the reviewed unsigned DMG so the Tauri
layout is preserved. Distribution and App Store Connect credentials are
materialized as separate classes immediately before their operation and are
unconditionally destroyed before artifact upload. Separate credential-free
jobs then verify the shipped packages, generate SBOM/checksum/provenance files,
and attest the result. Android's protected job independently verifies the
attested checksum manifest, fixed application/version/build identity, member
inventory, and exact arm64-v8a/armeabi-v7a/x86/x86_64 set with a digest-pinned
Bundletool carried inside that same attested artifact; the protected job does
not fetch dependencies and deletes the verifier before materializing
credentials. The same inspection re-asserts the declared permission allowlist
and runs `scripts/android-self-permission.sh` (installed verbatim, since the job
cannot check out source) on Bundletool's decoded manifest: the only
`<permission>` must be `cash.free2z.zuuli.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION`
at exactly protection level signature. Bundletool prints that compiled value as
`0x00000002`, not the source string `signature`; flag bits such as
`privileged` or `knownSigner` are rejected, not masked (#1016). It signs the already-built AAB with `jarsigner`, proves that every
non-signature member is unchanged, rechecks the upload certificate and ABI set,
and retries only the Play bundle upload—not a build. Credentials are destroyed before the
one-day internal signed artifact is handed to the credential-free finalizer;
the protected job always deletes its local signed output afterward.

The iOS generated project is still prepared in its validated manual-signing
shape before the unsigned archive and restored to the committed
Automatic-debug shape byte-for-byte afterward. The signed IPA is unpacked and
its exact protected-profile digest, distribution signature, certificate
linkage, signed entitlements, and packaged encryption declaration are verified
before Apple validation or upload. The plist verifier rejects
duplicate root keys before semantic decoding: it walks XML dictionary entries
directly and, for binary plists, inspects the raw object table and dictionary key
references. This matters because `plutil` and ordinary plist decoders collapse
duplicate keys and can disagree about which value wins. Both same-value and
conflicting duplicates are invalid; no binary duplicate ambiguity is accepted.
Each credential operation uses a dedicated temporary keychain/directory and
fails if any keychain, installed profile, or credential directory survives.

The implicit-format import regression is reported upstream as
[`tauri-apps/tauri#15843`](https://github.com/tauri-apps/tauri/issues/15843).
Remove this workaround only after the fixed Tauri release is upgraded here and
the protected path has proved the replacement import and cleanup behavior.

Tauri still performs a full optimized build of the first Android target solely
to initialize plugins before Gradle compiles that target again. The CLI exposes
no safe plugin-initialization-only contract, so the release split deliberately
does not patch or skip that internal step. The upstream fix, including the
required plugin and multi-ABI regression coverage, is tracked in
[`tauri-apps/tauri#15910`](https://github.com/tauri-apps/tauri/issues/15910).

Android variables:

```text
ANDROID_KEYSTORE_PATH        path to the upload-key JKS
ANDROID_KEYSTORE_PASSWORD
ANDROID_KEY_ALIAS
ANDROID_KEY_PASSWORD
ANDROID_UPLOAD_CERT_SHA256   uppercase colon-delimited SHA-256 certificate fingerprint
PLAY_SERVICE_ACCOUNT_JSON   path to the JSON file; upload only
```

Keep both credential files outside the repository with owner-only permissions.
After installing the locked bundle below, verify the Play hook through its path;
the command does not print or copy the document:

```bash
chmod 600 "$PLAY_SERVICE_ACCOUNT_JSON"
FASTLANE_SKIP_UPDATE_CHECK=1 bundle exec fastlane run \
  validate_play_store_json_key json_key:"$PLAY_SERVICE_ACCOUNT_JSON"
```

From a clean worktree at a commit on `origin/main`, with locked dependencies
installed:

```bash
npm ci
/opt/homebrew/opt/ruby/bin/bundle install # Android upload tooling on this Mac
npm run release:verify
scripts/mobile-release.sh android
```

If and only if the Publisher API returns its first-package initialization
blocker, produce the signed AAB locally without granting that process upload
authority:

```bash
scripts/mobile-release.sh android
```

Then upload
`release-artifacts/ZUULI-<VERSION>+<BUILD>-android.aab` once through Play Console
to the internal track. Do not use the `z/hhanh00/zwallet/docker/*.jks` samples:
ZUULI needs its own backed-up upload key. After Google accepts that first
AAB, releases use the exact audited command:

```bash
export ZUULI_RELEASE_SOURCE_SHA="$(git rev-parse HEAD)"
export ZUULI_CONFIRM_UPLOAD="$(jq -er '.version + "+" + (.build | tostring)' release.json)"
scripts/mobile-release.sh android --upload
```

These commands sign and validate without uploading. To make the irreversible
store call locally, the exact full `origin/main` source SHA and release identity
must both be confirmed:

```bash
export ZUULI_RELEASE_SOURCE_SHA="$(git rev-parse HEAD)"
export ZUULI_CONFIRM_UPLOAD="$(jq -er '.version + "+" + (.build | tostring)' release.json)"
scripts/mobile-release.sh android --upload
```

The protected iOS upload job does not stop at Transporter acceptance. After `altool`
accepts the IPA, it polls the exact app `6799322201`, bundle
`cash.free2z.zuuli`, marketing version, iOS platform, and build number for at
most 45 minutes. It records `uploaded`, `processed`, and
`internal_group_available` as distinct transitions; invalid binaries,
processing exceptions, missing or contradictory export compliance, expired
builds, unknown states, duplicate exact identities, and bounded timeouts fail
with sanitized diagnostics. Once valid, it idempotently adds the build to
`ZUULI Internal Testers` only when absent and reads the group's build
relationship back before the protected job can succeed. The resulting
`ZUULI-<VERSION>+<BUILD>-testflight.json` is sanitized release evidence and
contains no tester resources.

## Protected GitHub release

The GitHub environment `zuuli-app-stores` holds the dedicated mobile signing and
store credentials. In founder mode it has no required reviewer or wait timer;
add a required environment approver when another operator is consistently
available. Ordinary PR workflows have read-only permissions and never reference
this environment or its secrets.

Environment variables:

```text
APPLE_TEAM_ID
ASC_KEY_ID
ASC_ISSUER_ID
ANDROID_UPLOAD_CERT_SHA256
APPLE_DEVELOPER_ID_IDENTITY
```

Environment secrets:

```text
ASC_KEY_BASE64
APPLE_DISTRIBUTION_CERTIFICATE_BASE64
APPLE_DISTRIBUTION_CERTIFICATE_PASSWORD
APPLE_PROVISIONING_PROFILE_BASE64
ANDROID_KEYSTORE_BASE64
ANDROID_KEYSTORE_PASSWORD
ANDROID_KEY_ALIAS
ANDROID_KEY_PASSWORD
PLAY_SERVICE_ACCOUNT_JSON_BASE64
APPLE_DEVELOPER_ID_CERTIFICATE_BASE64
APPLE_DEVELOPER_ID_CERTIFICATE_PASSWORD
APPLE_DEVELOPER_ID_PROVISIONING_PROFILE_BASE64
```

Create the protected environment before installing credentials. Feed the Play
JSON through standard input so neither the JSON nor its base64 encoding appears
in shell history or process arguments:

```bash
gh api --method PUT repos/free2z/zuu/environments/zuuli-app-stores \
  --input - <<<'{"wait_timer":0,"prevent_self_review":false}' >/dev/null
base64 < "$PLAY_SERVICE_ACCOUNT_JSON" | tr -d '\n' | \
  gh secret set PLAY_SERVICE_ACCOUNT_JSON_BASE64 \
    --repo free2z/zuu --env zuuli-app-stores
```

The final three are needed only for direct-download macOS signing/notarization.
The Developer ID provisioning profile must authorize
`F9AV5HKF6N.cash.free2z.zuuli` and its Keychain access group; macOS requires a
profile to authorize that restricted entitlement. The signer embeds the profile
and rejects a wrong team, application identifier, access-group allowlist, or
signing certificate before it signs the app.

Installing the *right-looking* certificate is the failure this warns about. A
provisioning profile authorizes specific certificates by embedding them; a
`.p12` holding any other identity imports cleanly, resolves a perfectly valid
signing identity, builds an archive, and fails only at
`xcodebuild -exportArchive` twenty minutes later with a message that never names
the mismatch. Two Apple Distribution certificates exist for `F9AV5HKF6N`, and
the one `security find-identity -v -p codesigning` returns on a developer
machine is **not** the one the profiles embed — the authorized certificate's
private key is in no Keychain, only in the `.p12`. Do not derive the secret from
the Keychain; export the archive whose leaf SHA-1 appears in
`DeveloperCertificates`. Both iOS and macOS signing jobs now run
`scripts/verify-signing-identity.mjs` (carried into the job inside the attested
unsigned payload, since a credential job may not check the repository out)
before they sign or export, asserting that pairing plus the archive's own
certificate/key coherence, the bundle id, the team, and both expiry dates —
which are not the same date, and the certificate's is the earlier one. Verify a
newly installed pair locally with:

```bash
node scripts/verify-signing-identity.mjs \
  --profile ZUULI_App_Store_CI.mobileprovision \
  --p12 zuuli-distribution.p12 --p12-password-env P12_PASSWORD \
  --bundle-id cash.free2z.zuuli --team-id F9AV5HKF6N
```
Base64 values are decoded only inside the system-tool credential jobs into
mode-0700 runner-temporary directories and destroyed even when a job fails.
Dependency-controlled build jobs neither reference the protected environment
nor contain secret expressions. GitHub never exports store secrets into a PR.
`scripts/apple-credential-boundary.mjs` parses the workflow as YAML nodes,
rejects aliases, anchors, tagged/explicit/duplicate keys, and permits only the
named secret set for each credential job. The Android and three Apple
credential jobs are also sealed by reviewed whole-job digests: changing a
step, action input, shell,
or command requires reviewing the complete credential execution program and
updating its digest. The workflow root is a closed authority envelope: its
trigger, permissions, serialization, inherited environment, and exact job set
are bound, and reusable-workflow jobs or inherited secret forwarding are
forbidden. The credential-free release-index job is likewise parsed as an exact
job object: its runner, timeout, permissions, dependencies, condition, and five
ordered steps admit no extra key or execution path. Its publisher script is
sealed as a complete program and separately allowlists the exact GitHub CLI
publication commands while rejecting `curl` and shell command indirection, so a
reviewed digest update cannot by itself authorize a second release mutation.
Their downloaded payloads must contain exactly the
canonical manifested members before any credential is materialized; the
separately attested TestFlight reconciliation helper is the sole project script
allowed to execute in a credential-bearing job.

1. Re-derive [`../STATUS.md`](../STATUS.md) from the candidate source and current
   production/native evidence. Every visible **known broken/incomplete** path
   must either be fixed and evidenced or be removed/disabled for that target
   with its reviewed disposition linked in the matrix. Mock, compile, package,
   upload, and listing evidence cannot satisfy an operation that the matrix
   requires to run. Do not start promotion with a stale commit/date or an
   undispositioned non-ready row.

   Also re-derive the [#396 product readiness audit](product-readiness-396.md)
   for the candidate, target and owning app. A visible known broken path is a
   release stop until fixed and evidenced or removed/disabled on that target;
   an internal-test disposition does not make it ready. The checked Zuuli
   inventory blocks promotion for every visible `blocked` or `unverified` row;
   `disabled` is reserved for a path hidden or disabled on every target.
   Current authenticated, production and signed-device evidence must cover
   each claimed operation; an anonymous read or mocked contract cannot
   establish it.

   The recorded `origin/main` SHA is the exact candidate tree against which the
   evidence was re-derived, immediately before committing the `STATUS.md`
   update. It is deliberately not the commit containing that update (a commit
   cannot honestly name its own SHA) or the later release-identity commit. For
   a real promotion, the protected workflow reads the marker from the immutable
   release source and requires all of the following:
   - the recorded SHA is on the release commit parent's first-parent history;
   - between that SHA and the release parent, the required ZUULI gate's
     release-impacting surface changed only in `STATUS.md`; and
   - the release commit itself changes that surface only in `STATUS.md` and the
     generated files owned by `release:bump`.

   The re-derivation commit also records the document's new digest in
   `../scripts/status-evidence-seals.json`, beside this document's own. That
   file is excluded from the release-impacting surface exactly as `STATUS.md`
   is, so recording the seal does not make the audit it seals stale: the
   marker keeps naming the pre-edit `origin/main` SHA, and no later commit has
   to re-point it. The checker's code in `../scripts/status-freshness.mjs`
   stays inside the surface.

   Unrelated trunk merges therefore do not invalidate a completed audit. A
   merged application, shared-plugin, toolchain, packaging, or protected-release
   change does: re-run the affected evidence and record the new pre-edit
   `origin/main` SHA and real date. Never advance either field merely to satisfy
   the guard. Dry runs remain available for packaging validation, but neither a
   dry run nor this source-bound check creates production/native evidence. A
   stale immutable release source also cannot be made eligible for real recovery
   by editing `STATUS.md` later; re-derive first and advance the release identity.

2. Merge only with the required `gate` and `ZUULI / packaging smoke` green.
3. From a clean version worktree run
   `npm run release:bump -- --version=<VERSION> --build=<BUILD>`, review every
   generated change, run `npm run release:verify`, and merge the version PR.
4. A push to `main` that changes an existing `release.json` automatically pins
   the exact pushed SHA, proves that `build` strictly increased and `version`
   did not decrease, builds/signs both mobile artifacts, and uploads them to
   TestFlight and Play internal. Adding `release.json` for the first time is a
   no-upload baseline, so merging the release infrastructure itself is safe.
   Do not infer the current identity or latest store state from a prose build
   narrative. The selected immutable milestones below explain prior release
   fixes; omission of a later build does not mean it does not exist. For a new
   release, read `release.json`, inspect that identity's exact protected run,
   and confirm both stores directly.

   | Identity   | Durable protected-run evidence                                            | Historical result                                                                                                                                                    |
   | ---------- | ------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
   | `0.1.0+2`  | [run 31245152190](https://github.com/free2z/zuu/actions/runs/31245152190) | Play internal succeeded; iOS exposed the PKCS#12 import failure.                                                                                                     |
   | `0.1.0+3`  | [run 31248731230](https://github.com/free2z/zuu/actions/runs/31248731230) | Play internal succeeded; iOS again stopped before upload.                                                                                                            |
   | `0.1.0+4`  | [run 31253299730](https://github.com/free2z/zuu/actions/runs/31253299730) | Play internal succeeded; iOS signing/export passed, then generated-plist ordering failed.                                                                            |
   | `0.1.0+5`  | [run 31254971614](https://github.com/free2z/zuu/actions/runs/31254971614) | Play internal succeeded; Apple rejected a bundled static archive with error 90171.                                                                                   |
   | `0.1.0+6`  | [run 31257912883](https://github.com/free2z/zuu/actions/runs/31257912883) | Both protected jobs succeeded after the static archive became link-only; App Store Connect required the build-specific exempt-encryption answer before beta testing. |
   | `0.1.0+7`  | [run 31270095364](https://github.com/free2z/zuu/actions/runs/31270095364) | iOS upload succeeded with the declaration packaged; Android exposed the 32-bit app-data-migration compile error.                                                     |
   | `0.1.0+8`  | [run 31293265075](https://github.com/free2z/zuu/actions/runs/31293265075) | Play internal succeeded and Apple accepted the iOS upload after the cross-ABI fix; the historical workflow did not prove TestFlight group availability.              |
   | `0.1.0+9`  | [run 31301302280](https://github.com/free2z/zuu/actions/runs/31301302280) | Play internal succeeded and Apple accepted the iOS upload; the historical workflow did not prove TestFlight group availability.                                      |
   | `0.1.0+10` | [run 31323759501](https://github.com/free2z/zuu/actions/runs/31323759501) | Play internal succeeded and Apple accepted the iOS upload; use the protected read-only recovery below for current processing/group evidence.                         |

   Packaging is a separate credential-free signal. Query the
   [scheduled packaging runs](https://github.com/free2z/zuu/actions/workflows/zuuli-packaging.yml?query=event%3Aschedule)
   for the release commit instead of calling a fixed run "latest"; for example,
   [run 32006817573](https://github.com/free2z/zuu/actions/runs/32006817573)
   is the cache-free, all-target success recorded for the commit audited by
   issue #389.

5. Inspect the signed packages, SBOMs, checksum manifests, and GitHub
   attestations. For a dry run or partial-failure recovery, dispatch **ZUULI /
   protected release** with the exact full SHA, identity, missing target, and
   the appropriate `dry_run` value. A real manual recovery requires the same
   exact-SHA and identity confirmations as automatic release: the SHA must be
   the commit that introduced that identity, and it must be monotonic relative
   to its first parent. It must also match the current `origin/main` release
   identity, so a superseded build cannot be recovered after a newer release.
   The initial `release.json` baseline is the only no-previous-identity
   exception. This current-main restriction applies to a protected release that
   can rebuild or upload. The read-only TestFlight observation below
   intentionally accepts an exact identity-establishing SHA that remains on
   `main`, including a superseded build, because it cannot change App Store
   Connect. Desktop `dry_run=true` still signs and notarizes the macOS packages,
   because notarization is part of shipped-artifact validation; it suppresses
   publication of the draft GitHub release, not Apple credential use or contact
   with Apple's notarization service.
6. Optionally create an annotated (preferably signed) tag on that exact remote
   commit as `zuuli-v<VERSION>+<BUILD>`. If the matching tag exists before a
   manual recovery run, the workflow also maintains an idempotent draft GitHub
   release. Store upload authority does not depend on a tag.
7. Require the iOS job's sanitized state evidence to show all three Booleans:
   `uploaded`, `processed`, and `availableToInternalTesters`. A successful upload
   alone is not TestFlight delivery. Confirm the Play internal release is
   available to the tester list.

### Read-only TestFlight recovery

To inspect an already-uploaded build without rebuilding, re-uploading, or
changing App Store Connect, dispatch **ZUULI / TestFlight read-only recovery**
from `main`. For Build 10 use source
`6359bbe8ddbb23a5024383b1ce780a00b76c5e3f` and identity `0.1.0+10`. The workflow
requires that exact commit to be on `main` and to be the commit that established
the identity. It uses the protected ASC key only to read the fixed app, exact
build, TestFlight build detail, internal groups, and the configured group's
build relationship. The workflow has no ensure/upload option and never requests
tester resources.

The recovery succeeds only if the exact build is processed, export compliance
is resolved as the packaged `false` declaration, and the group relationship is
visible on a fresh read. If it reports `INTERNAL_GROUP_MISSING` for the current
release identity, use the protected bootstrap transaction below. Future uploads
then have no setup gap: the protected release performs the idempotent
relationship transaction and readback itself.

### Protected TestFlight group bootstrap

The one-time **ZUULI / TestFlight protected bootstrap** workflow is a narrowly
scoped write transaction for the current release identity. It requires the
exact identity-establishing commit to remain on `main`, requires that identity
to still equal `origin/main`'s current `release.json`, and runs the complete
offline mock suite before loading the protected ASC credential. It creates
`ZUULI Internal Testers` only after a fresh lookup proves the name absent, with
`isInternalGroup=true` and `hasAccessToAllBuilds=false`; a duplicate or external
group fails closed. A run makes at most one create request; an ambiguous response
switches permanently to bounded readback polling instead of risking a duplicate.
It then relates only the exact processed build and requires
fresh group and build-relationship readback. An ambiguous create or relationship
response is accepted only when that readback proves the requested state landed.
The workflow never requests tester membership or identities and emits only the
sanitized state evidence.

For Build 10, after the bootstrap workflow is merged and its required gate is
green, dispatch it once and then repeat the read-only proof:

```bash
gh workflow run zuuli-testflight-bootstrap.yml --repo free2z/zuu --ref main \
  -f source_sha=6359bbe8ddbb23a5024383b1ce780a00b76c5e3f \
  -f identity=0.1.0+10
gh workflow run zuuli-testflight-recovery.yml --repo free2z/zuu --ref main \
  -f source_sha=6359bbe8ddbb23a5024383b1ce780a00b76c5e3f \
  -f identity=0.1.0+10
```

The create contract follows Apple's [Create a Beta Group](https://developer.apple.com/documentation/appstoreconnectapi/post-v1-betagroups)
API and its required app relationship. Do not use this workflow for a superseded
identity; read-only recovery may still inspect historical builds.

Store build numbers are append-only. Signed packages are not bit-reproducible:
timestamps and signatures can change on a rebuild, while neither store permits a
different package to replace an uploaded version/build. Never change source under
an existing identity. Every protected store transaction shares one concurrency
lane across all identities, and GitHub's **rerun failed jobs** preserves
already-successful platform jobs. After a partial failure, inspect both stores
and the draft GitHub release, then
rerun only the missing target; an existing release asset is accepted only when
its checksum matches and is never overwritten. If an upload is ambiguous or a
different artifact is required, increment `build`, merge, and let the exact new
source run automatically.

## Kick-the-tires gate

Before widening either tester cohort:

- install TestFlight on a physical iPhone/iPad and Play internal on API 29 and a
  current Android device;
- create a new 24-word wallet, back it up offline, and prove restore in an
  isolated profile;
- migrate the legacy development wallet and compare its expected address;
- sync to tip, receive a tiny amount, restart during sync, send a tiny amount,
  and confirm the durable-send recovery UI after forced interruption;
- exercise Free2Z login/deep-link return, article playback, AI, and live media;
- verify denial paths for camera/microphone, offline startup, app upgrade with
  wallet data intact, and delete/reinstall behavior;
- record device/OS/build, checksums, transactions, failures, and stop/go decision
  on issue #238 without recording secrets or seed words.

Any seed-recovery, signing, wallet-consistency, store-validation, or ambiguous
broadcast failure stops promotion. Disable the workflow environment or remove
tester availability while investigating; never reuse that build identity for a
fix.

## Release records for cryptography

ZUULI contains cryptography; `ITSAppUsesNonExemptEncryption=false` means the app
uses only encryption exempt from Apple's documentation requirement, not that the
app uses no cryptography. The recorded basis for the current App Store answer is
that ZUULI's non-OS cryptography uses published, non-proprietary algorithms and
is limited to its Zcash wallet and financial-transaction functionality. Build 6
proved this answer through App Store Connect, and Build 7 makes it package data.

Apple directs apps that use no encryption _or only exempt encryption_ to set the
Boolean to `NO`; omitting the key causes the export-compliance questions to recur
for each upload. Apple also says the developer remains responsible for the
classification and may have separate reporting obligations. See Apple's
[`ITSAppUsesNonExemptEncryption` property-list reference](https://developer.apple.com/documentation/bundleresources/information-property-list/itsappusesnonexemptencryption),
[`Overview of export compliance`](https://developer.apple.com/help/app-store-connect/manage-app-information/overview-of-export-compliance),
and [`Complying with Encryption Export Regulations`](https://developer.apple.com/documentation/security/complying-with-encryption-export-regulations).

Re-evaluate this declaration before shipping any proprietary or non-standard
cryptography, or any material change to how encryption is used. Store
export-compliance checkboxes are declarations, not an export classification.
Before public production distribution, Corpora should retain a concise
export-classification memo covering the applicable EAR, encryption, and
mass-market analysis. Record the conclusion and supporting facts without
asserting a specific ECCN in this runbook.
