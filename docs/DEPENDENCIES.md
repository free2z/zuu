# Fork & pin register

<!-- verified: 2026-11-14 -->

What this repository carries that is **not stock upstream**, and **what event
retires each one**.

This page is an index and an exit-condition tracker. It deliberately does *not*
restate the justifications — those live next to the declaration they justify,
which is where someone editing the declaration will actually read them. Every
row links out to its real home.

`scripts/check-dependency-register.mjs` enforces this page. Its offline half
runs on every pull request that touches the inputs; its network half runs weekly
from `.github/workflows/dependency-register.yml` and opens an issue when an exit
condition has fired, a fork has drifted behind its upstream, or a `.gitmodules`
`branch` names a ref that no longer exists. See
[Why a scheduled issue and not a gate](#why-a-scheduled-issue-and-not-a-gate).

Everything below was verified against the live sources on the date in the
marker above. Re-verify when you edit; a register of unverified restatements is
worse than no register.

**And "verified" has to mean re-read, not read once.** Two claims on this page
had already rotted by the time anyone looked: §3's `rand` row still said the
shipping lock carried "0.8, 0.9 and 0.10" after #855 collapsed the 0.9 island,
and the `sha2` correction still said moving off 0.10 "would add a second
SHA-256" long after the MLS half of the graph brought 0.11 in. The check passed
both times, because it was re-reading librustzcash's manifest — the right source
for *who forces a hold*, and no source at all for *what the graph contains*.
Every row in §3 now names the file that verifies it and every number in it is an
`evidence` entry the check re-reads; see
[How each row is re-read](#how-each-row-is-re-read).

---

## 1. `z/zcash/librustzcash` → `free2z/librustzcash`

| | |
|---|---|
| **Kind** | Reviewed submodule source bridge |
| **Points at** | `https://github.com/free2z/librustzcash`, branch `f2z/parameter-download-tls-nu8`, commit `b34d9fc589d84800936abff665044c73304f120f` |
| **Upstream** | `zcash/librustzcash`, `main` |
| **Base** | Upstream `main` at `50a7db4472` (2026-12-14), the same revision `rs/zcash-payment-hooks` pins. It carries the Mainnet NU8 activation height (3,685,000, branch `0x42E13092`, set in `e9a721412`), ZIP 248 v7 transactions, ZIP 317 Revision 3 fees and the ZIP 219 Sapling deposit rule, with no `zcash_unstable` cfg |
| **Delta** | Two commits: move proving-parameter downloads to minreq 3 on the maintained rustls 0.23 line and adapt the lazy response reader, with loopback tests; then reject an explicit URL port outside 1..=65535 before `download_http_request` constructs the minreq request. |
| **Exit condition** | Upstream ships a maintained parameter-download TLS client. Verify all incident chains and shipping wallet builds before returning to upstream. |
| **Security tracking** | `free2z/zuu#1235` |

The security overlay changes the downloader dependency and reader only.
HTTPS parameter downloads use the patched modern verifier; parameter size and
content hash checks are preserved. Installed applications require new builds.

The earlier second delta, removing the stale `block-buffer` / `crypto-common`
RC pins, is gone: upstream dropped those pins itself when it moved to
secp256k1 0.33 and the released `bip32 0.6` (`c1d750af45`), so
zcash/librustzcash#3010 no longer carries anything this bridge needs. The
upstream minreq proposal was discussed in issue #2334, which closed without the
port. No upstream PR for the port is claimed. This row was verified on
2026-12-23.

The previous pin `60e8e5a440` stays reachable on the fork's
`f2z/parameter-download-tls-nu7` branch. Its base `70310fe87b` had no Mainnet
NU8 height, so wallets built from it sign with the NU7 branch ID after
3,685,000 and cannot parse v7 transactions (free2z/zuu#1759).

The previous pin `473543ce22` stays reachable on the fork's
`fix/parameter-download-tls-trust` branch; it lacked mainnet NU7, so wallets
built from it could not decode post-NU7 transactions.

---

## 2. `[patch.crates-io] bip32` — retired

Retired on 2026-11-14. Both halves of its exit condition held: the registry
publishes `bip32 0.6.0`, and upstream librustzcash now requires `bip32 = "0.6"`
and `secp256k1 = "0.33"`. `wallet/zuuli/src-tauri` resolves the registry
`bip32 0.6.0`, and the `free2z/crates` source allowance is gone from
`wallet/deny.toml` and the runtime SBOM binder.

---

## 2a. Fixed OpenMLS provider awaiting a registry release

Verified separately on 2026-10-11. Upstream [PR2261](https://github.com/openmls/openmls/pull/2261)
merged the fixed libcrux train, but crates.io's latest provider remains 0.4.0
with DRBG 0.0.1 and HPKE 0.7 (KEM exactly 0.0.9). These requirements cannot
resolve the fixes for [RUSTSEC-2026-0329](https://rustsec.org/advisories/RUSTSEC-2026-0329.html),
[0330](https://rustsec.org/advisories/RUSTSEC-2026-0330.html) and
[0331](https://rustsec.org/advisories/RUSTSEC-2026-0331.html).

All four independent shipping roots carry the same exact registered fork:
`https://github.com/free2z/openmls` @ `6850ccec24f7395af8c0ac52dea0f1c170d039d1`,
vendored in `z/openmls/openmls` on `f2z/strict-ed25519-small-order`.
This is upstream `e0b21a70a55a9014b8de2772b36bf3d638adad51` plus the two-line
manifest-only feature selection from [openmls/openmls#2265](https://github.com/openmls/openmls/pull/2265)
and the strict Ed25519 provider guard under upstream review in
[openmls/openmls#2266](https://github.com/openmls/openmls/pull/2266).
The previous pin `6e96a4411ea2669f05ac22dd0e0424c1c93f5055` remains the tip of
that branch on `0bkevin/openmls`. `free2z/openmls`'s `f2z/strict-ed25519-small-order`
is `6850ccec24f7395af8c0ac52dea0f1c170d039d1`. A `0.0.9` caret cannot select
`libcrux-ecdsa` 0.0.10, so this commit requires 0.0.10 for
[RUSTSEC-2026-0625](https://rustsec.org/advisories/RUSTSEC-2026-0625).
That requirement also resolves a second copy of `libcrux-hacl-rs`,
`libcrux-p256`, `libcrux-secrets`, `libcrux-sha2` and `libcrux-traits`; the
older line stays for the rest of the provider. The patched commit is not
pushed to `0bkevin/openmls`. This row was re-checked on 2026-12-01.
The fixed HPKE 0.8 default changed derivation for an unchanged deployed MLS
draft suite; actual old/new clients fail update processing. The supported
`draft-connolly-cfrg-hpke-mlkem` flags retain the old derivation in both HPKE
frontend and backend. The provider also rejects small-order Ed25519 public keys
and signature `R` points as `InvalidSignature` before equation verification;
its error mapping and supported-scheme dispatch are bound by the source census.
The executable shipping comparator proves both upgrade directions and a queued
old commit received after upgrade, with original independently locked old clients
and actual persisted SQLite state (14 process steps).

The patched packages are `openmls_libcrux_crypto`, `openmls_traits`,
`openmls_memory_storage` and lock-only `openmls_rust_crypto`: the provider's workspace
path dependencies require matching Cargo source identities. The disabled
RustCrypto provider otherwise retains HPKE 0.7 and vulnerable KEM in the lockfile;
its runtime ban remains.

* `rs/Cargo.toml`
* `wallet/e2e2z/src-tauri/Cargo.toml`
* `wallet/plugins/tauri-plugin-f2zmsg/Cargo.toml`
* `wallet/zuuli/src-tauri/Cargo.toml`

**Retirement:** both openmls/openmls#2265 and #2266 must merge before the
provider-source security bridge can retire. The weekly checker also flags a
stable `openmls_libcrux_crypto` release **0.4.1 or later**; verify its published
manifest includes the fixed DRBG/KEM requirements, preserves deployed draft
derivation, and rejects small-order Ed25519 inputs before removing all four
patches and returning `z/openmls/openmls` to upstream `main`. Update the narrow
Git source allowances and exact identity policy, then re-run shipping lock
parity, standards KATs, real old/new interoperability and clean Linux tests.
A release version alone is a review trigger, not proof that these fixes shipped.

---

## 2b. `[patch.crates-io] minreq` → `free2z/minreq`

| | |
|---|---|
| **Kind** | Reviewed `[patch.crates-io]` source bridge |
| **Points at** | `https://github.com/free2z/minreq`, commit `d95a0f3f94d888f8e0cd3445dfc912ae15fbcb09` |
| **Patch sites** | `wallet/plugins/tauri-plugin-zcash/Cargo.toml`, `wallet/zuuallet/src-tauri/Cargo.toml`, `wallet/zuuli/src-tauri/Cargo.toml` — the three roots that resolve `zcash_proofs`'s parameter downloader |
| **Upstream** | `neonmoe/minreq`, `master` |
| **Delta** | Upstream `master` (two unreleased upstream commits after 3.0.0) plus a bounds check: explicit URL and proxy ports must be decimal and at most 65535, and are carried as `u16`, so an out-of-range port is an `InvalidInput` error instead of being truncated. |
| **Exit condition** | crates.io publishes minreq 3.0.1 or later that rejects those ports itself. The upstream proposal, neonmoe/minreq#131, was closed unmerged; the weekly check watches for the release instead. |

Registry minreq 3.0.0 parses an explicit port as `u32` and casts it to `u16`
when it opens the socket, so a URL naming port `p + 65536` connects to port
`p`. The parameter downloader's own URLs are fixed, but minreq follows
redirects, so a redirect can supply such a URL. The fork rejects it before any
connection. `wallet/plugins/tauri-plugin-zcash/tests/minreq_port_bounds.rs`
fails if the shipping graph resolves a truncating minreq again. With the proxy
feature (not enabled here) a malformed `*_proxy` environment value now fails
the request with `BadProxy` instead of being silently ignored.

All three patch sites carry the same revision; retire them together. This row
was verified on 2026-12-14.

---

## 3. Deliberate version holds that look stale but are not

Every row was re-read on 2026-11-14 when the librustzcash bridge moved to
upstream `main` with mainnet NU7: `secp256k1`, `rand` and `bip0039` followed
upstream's new requirements, `chacha20poly1305` stopped being forced by Zcash,
and the `sha2` counts were re-measured.

**Every row names the file that verifies it, and
`scripts/check-dependency-register.mjs` re-reads exactly that file.** Most are
[`z/zcash/librustzcash/Cargo.toml`](../z/zcash/librustzcash/Cargo.toml)'s
`[workspace.dependencies]`; two are not, and that difference is the point —
see [How each row is re-read](#how-each-row-is-re-read) below.

The check requires this table and its registry to agree row for row in both
directions. A hold cannot be dropped from the page while the version is still
pinned in the tree, and a row cannot be **added** to the page unless something
re-reads it: a row nobody re-reads is worse than no row, because it wears the
same badge as the ones that are checked.

| Crate | Held at | Who forces it | Where the reason lives |
|---|---|---|---|
| `rusqlite` | 0.37 | **Upstream librustzcash** (`z/zcash/librustzcash/Cargo.toml:157`) *and* the wallet-linked singleton: `libsqlite3-sys` declares `links = "sqlite3"` and Cargo rejects two versions in one graph. Paymentd remains a separate patched-3.54 graph. The isolated wallet-recovery executable stays on 0.37 because `zcash_client_sqlite` 0.23.0 still requires it, and it opens a wallet only from an owner-only directory with no less-trusted writable ancestor and owner-only database/WAL files. | [`rs/Cargo.toml`](../rs/Cargo.toml) (`rusqlite` entry), `wallet/plugins/tauri-plugin-zcash/Cargo.toml`, [`rs/zcash-wallet-recovery/Cargo.toml`](../rs/zcash-wallet-recovery/Cargo.toml), upstream's own CocoaPods note |
| `secrecy` | 0.8 | **Upstream librustzcash** workspace, `z/zcash/librustzcash/Cargo.toml:150` (`secrecy = "0.8"`). `wallet/zuuli/src-tauri` names it only to match what `tauri-plugin-zcash` already resolves | `wallet/zuuli/src-tauri/Cargo.toml` |
| `secp256k1` | 0.33 | **Upstream librustzcash** workspace, `z/zcash/librustzcash/Cargo.toml:82`. `src/wallet/keys.rs` signs with keys whose types must match what `zcash_transparent` and `bip32` resolve, so ours follows upstream's line | `z/zcash/librustzcash/Cargo.toml`; `wallet/plugins/tauri-plugin-zcash/Cargo.toml` (`secp256k1` entry) |
| `rand` | 0.10 | **Upstream librustzcash** workspace, `z/zcash/librustzcash/Cargo.toml:94-95` (`rand = "0.10"`, `rand_core = "0.10"`). `WalletDb` takes our RNG as a type parameter bounded by rand 0.10's `Rng`, so ours must be on the same line. The shipping wallet lock carries **0.8.7, 0.9.5 and 0.10.2** (`rand_core` 0.6.4, 0.9.5 and 0.10.1): 0.8 is `zbus`/`secret-service`'s and 0.9 is secp256k1 0.33's, neither ours | `z/zcash/librustzcash/Cargo.toml`; `wallet/plugins/tauri-plugin-zcash/Cargo.toml` (`rand` entry) |
| `sha2` | 0.10 | **Upstream librustzcash** workspace, `z/zcash/librustzcash/Cargo.toml:103` (`sha2 = "0.10"`) — see the correction below | [`rs/Cargo.toml`](../rs/Cargo.toml) (`sha2` entry) |
| `ripemd` | 0.1 | **Upstream librustzcash** workspace, `z/zcash/librustzcash/Cargo.toml:81`. `zcash_transparent` and `zcash_script` resolve to `ripemd 0.1.3`, and so does ours. Bumping to 0.2 adds no copy — `bip32` already carries 0.2.0 — but 0.2 is on `digest 0.11`, so `hash160`'s `Ripemd160` and its `Sha256` would be on **two different `digest` traits in the same function** | `wallet/plugins/tauri-plugin-zcash/Cargo.toml` (`ripemd` entry) and `src/wallet/keys.rs`'s `hash160` |
| `nonempty` | 0.11 | **Upstream librustzcash** workspace, `z/zcash/librustzcash/Cargo.toml:90`. This one crosses an API boundary rather than merely duplicating: `send/native.rs` returns `nonempty::NonEmpty<TxId>` straight out of a librustzcash call, so a second `nonempty` is a type mismatch, not a bigger binary. Single copy (0.11.0), shared by 8 packages in the wallet lock | `wallet/plugins/tauri-plugin-zcash/Cargo.toml` (`nonempty` entry) |
| `base64` | 0.22 | **Upstream librustzcash** workspace, `z/zcash/librustzcash/Cargo.toml:109`. 0.22.1 is the **shared** copy — 10 packages, including `zcash_client_backend`, `zip321`, `reqwest`, `tonic` and ZUULI itself (ADR 0017's Contract C client). Bumping ours would not retire it; it would move our crate onto the 0.23 copy used by `ureq`, `ureq-proto`, `tauri-codegen` and `wry` while losing alignment with the Zcash graph | `wallet/plugins/tauri-plugin-zcash/Cargo.toml` (`base64` entry) |
| `bip0039` | 0.14 | **Upstream librustzcash** workspace, `z/zcash/librustzcash/Cargo.toml:187`. Weaker than the rows above, deliberately: upstream declares it only `optional`, behind `zcash_keys`'s `zcashd-compat` and a `zcash_client_sqlite` feature, and neither is on — so today exactly 1 package resolves `bip0039` in the wallet lock, and it is ours (`tauri-plugin-zcash`). Matching 0.14 is what keeps turning either feature on from adding a second BIP-39 | `wallet/plugins/tauri-plugin-zcash/Cargo.toml` (`bip0039` entry) |
| `chacha20poly1305` | 0.10 | **Our own choice**, no longer forced by Zcash: the shipping wallet now resolves `zcash_note_encryption 0.5.1`, which is on 0.11. Every wallet lock carries 0.10.1 and 0.11.0. In the shipping ZUULI lock, 0.10 is shared by 2 packages, `tauri-plugin-zcash` and `tauri-plugin-f2zmsg`; they move to 0.11 together or not at all, and the f2zmsg half is covered by the messaging KATs | `wallet/plugins/tauri-plugin-zcash/Cargo.toml` and `wallet/plugins/tauri-plugin-f2zmsg/Cargo.toml` (`chacha20poly1305` entries) |
| `getrandom` | 0.3 | **A registry crate, not a vendored one.** `tauri 2.13.1` declares `getrandom = "0.3"` unconditionally in its own published manifest, so 0.3 is in the shipping graph whatever we choose; `wallet/zuuli/src-tauri/Cargo.lock` records the edge as `tauri 2.13.1 → getrandom 0.3.4`. Our single call site is `oauth.rs`'s PKCE randomness. Bumping to 0.4 would not retire tauri's copy — the lock already carries 0.2.17, 0.3.4 and 0.4.3 — it would only move us off the copy the framework links. This hold retires when **tauri** moves, not when we decide to | `wallet/zuuli/src-tauri/Cargo.toml` (`getrandom` entry); the edge in `wallet/zuuli/src-tauri/Cargo.lock` |
| `hkdf` | 0.12 | **Our own choice.** `hkdf` is absent from the registered upstream manifest. 0.12 is the line that pairs with `sha2` 0.10 (both on `digest` 0.10), so it moves only when `sha2` does | [`rs/Cargo.toml`](../rs/Cargo.toml) (`hkdf` entry) |

### How each row is re-read

The first version of this check re-read one file, librustzcash's
`[workspace.dependencies]`. That is why it caught `sha2`'s justification being
wrong — and it is also why the two rows above that are **not** librustzcash's
were, until now, exactly the thing that rotted before: a claim wearing a
checked-looking badge that nothing re-read.

Each hold now names its own constraint source, and the checker reads whichever
is named:

| Kind | Rows | What is re-read | Strength |
|---|---|---|---|
| Manifest | `rusqlite`, `secrecy`, `secp256k1`, `rand`, `sha2`, `ripemd`, `nonempty`, `base64`, `bip0039` | `z/zcash/librustzcash/Cargo.toml`'s `[workspace.dependencies]` | Strongest — it reads the *requirement* the upstream author wrote, so a bump is caught the moment the submodule moves |
| Lockfile | `getrandom` | `wallet/zuuli/src-tauri/Cargo.lock`: `tauri` must still resolve to **2.13.1**, and that package must still pull `getrandom` on the 0.3 line | Weaker, and labelled so. A lockfile is a resolution, not a requirement |
| Negative | `hkdf`, `chacha20poly1305` | The registered upstream manifest, asserting each is absent | "Our own choice" stops being true the moment an upstream takes a position |

And separately from *who forces a hold*, every **number** this page states —
"0.8.7 and 0.10.2", "11 packages", "5 packages", "0.2.17, 0.3.4 and 0.4.3" — is
an `evidence` entry re-read from the resolved lockfile it was measured in, and
the check requires the **sentence** to carry the number it measured. Both halves
matter. Verifying the lock while letting the prose say something else is exactly
how the `rand` row and the `sha2` correction stayed wrong through a green check:
the measurement had no reader, and then the sentence had no link to it. A stale
number now fails the pull request that carries it.

The `getrandom` row is the honest edge case. `tauri` is a registry crate with
no manifest in this tree, so there is nothing here to re-read for its
*requirement* — only its resolution. The requirement (`[dependencies.getrandom]
version = "0.3"` in tauri 2.13.1's published manifest) was re-verified on
2026-12-14 (first read for 2.12.5 on 2026-11-06). Pinning the check to that exact version is what makes the
staleness visible: **the next tauri bump turns this row red**, which is not the
check crying wolf but the check saying nobody has re-read tauri's requirement
since. Re-read it, and move the version in the registry.

### Correction: the `sha2` hold's stated reason was wrong

`rs/Cargo.toml` used to justify `sha2 = "0.10"` as resolving "to the copy
`akd_core`'s graph already carries". **`akd_core` 0.13.0 does not depend on
`sha2` at all** — its digest is `blake3`, and it reaches `sha2 0.10.9` only
transitively through `ed25519-dalek 2`. The hold is still right; the reason was
not. The real one, read off the shipping lock:

`f2z-msg-identity` is linked into **`wallet/zuuli/src-tauri`**, and in that
binary `sha2 0.10.9` is what `zcash_primitives`, `zcash_transparent`,
`zcash_script`, `tauri-plugin-zcash` and `bs58` all resolve to — because librustzcash's workspace declares `sha2 = "0.10"`.
That is the constraint, and it is upstream's, not `akd_core`'s.

The comment in `rs/Cargo.toml` has been corrected to say so.

**Second correction, 2026-08-31; counts refreshed 2026-11-14.** This
section used to finish "Moving `f2z-msg-identity` to 0.11 would add a second
SHA-256 to the shipped wallet." It would not. The wallet lock already carries
**0.10.9 and 0.11.0**: the MLS half of the graph brought 0.11 in through
`bip32`, `bip0039`, `ed25519-dalek`, `hpke-rs-rust-crypto` and
`openmls_rust_crypto`, and nothing re-read the sentence that said otherwise.
11 packages resolve `sha2` on 0.10 and 9 packages on 0.11 (tauri 2.13 moved `tauri-codegen` and
`wry` to 0.11 on 2026-12-14). So the real cost of moving `f2z-msg-identity` is
*defection* — it would leave the copy every Zcash crate in the binary shares —
not a new copy. Both numbers, and both edges, are now `evidence` entries in
`scripts/check-dependency-register.mjs`, so the next time this drifts the check
says so rather than a reader eventually noticing.

---

## 4. `openmls_memory_storage`

| | |
|---|---|
| **Kind** | **Linked-but-unreachable** storage dependency; now part of the fixed upstream bridge in §2a |
| **How it gets here** | a hard, non-optional dependency of `openmls_libcrux_crypto 0.4.0`, whose `Provider` owns a `MemoryStorage` field. Nothing in this tree ever hands it to OpenMLS |
| **Exit condition** | an `openmls_memory_storage` release **newer than 0.6.0** whose `clear_proposal_queue` carries [openmls/openmls#2163](https://github.com/openmls/openmls/pull/2163) |
| **Why, in full** | the `openmls_memory_storage` block in [`rs/deny.toml`](../rs/deny.toml), and the module header of `rs/crates/f2z-msg-store/src/storage_impl.rs` |

Recorded here only because it is an exit condition and exit conditions belong in
one place. Do not duplicate the prose — `rs/deny.toml` explains why it is
deliberately *not* banned, and #850 is the PR that wrote it down.

**Historical state on 2026-08-31:** #2163 merged upstream 2026-08-31T07:18:26Z; latest
`openmls_memory_storage` release is 0.6.0, published 2026-08-25 — before the
fix. No release carries it. Read the release's source, not its version number.

**2026-10-11 update:** the exact upstream bridge in §2a includes #2163's
fixed storage source. Our runtime continues to use `f2z-msg-store`, not this
memory provider. Its registry-release retirement observation remains useful
when dropping the source bridge.

> Two upstream numbers, and they are not alternatives:
> [openmls/openmls#2188](https://github.com/openmls/openmls/issues/2188) is the
> **issue** — ours, "`clear_proposal_queue` removes a key nothing was stored
> under, leaking every proposal body", closed as completed 2026-08-31 with
> "Fixed by #2163" — and
> [openmls/openmls#2163](https://github.com/openmls/openmls/pull/2163) is the
> **pull request** that fixed it. PR #850's title cites the issue and
> `rs/deny.toml` cites the PR; both are correct. The exit condition is keyed to
> **#2163**, because a release either contains that commit or does not, whereas
> a closed issue says nothing about what was published.

---

## 5. `z/` submodule policy

`z/` vendors Zcash-ecosystem repositories so we can depend on them **in source**
and move the ecosystem forward (`AGENTS.md`, "The prime directive"). The build
consequence is narrow:

**Only `z/zcash/librustzcash` is a Cargo path dependency.** It is named by
`wallet/plugins/tauri-plugin-zcash/Cargo.toml` (nine path deps) and reaches
`wallet/zuuli/src-tauri` and `wallet/zuuallet/src-tauri` through that plugin. No
other manifest in the tree points into `z/`. Bumping any other submodule cannot
break a build.

Two nuances that make "nothing else consumes `z/`" not strictly true, and one
piece of housekeeping:

* **`py/experiments/zcash-rag/store.py` records a legacy source/data relationship.**
  Its former ingestion path loaded `../../../z/ZcashFoundation/zebra/` (`.rs`,
  `.toml`, `.yaml`, `.md`, `.json`, `.proto`) and `../../../z/zcash/zips/`
  (`.rst`) into a Chroma vector store. The source remains for reference, but
  #1534 retired its unsupported installable environment; no CI, deployment, or
  shipping application consumes it. These paths are not current build inputs.
* **`z/zcash/zcash` is archived upstream** (`archived: true`, last push
  2026-07-19, the zcashd EOL merge). It is a **frozen artifact, not a tracked
  upstream** — "stay on HEAD" does not apply, and `git submodule update
  --remote` will never move it again.
* **`z/hhanh00/warp` is dormant**: last push 2024-12-22, ~20 months ago, not
  archived. Reference-only, and nobody should expect it to move.
* **`z/hhanh00/zwallet` is recently touched, but the touch was a deprecation
  notice.** Its last commit is 2026-08-23, `Update README to reflect Zcash
  deprecation (#274)`; the one before it is 2026-06-04, a release chore. So
  neither "dormant" nor "actively maintained" is the useful word — the fact a
  reader needs when deciding whether to keep vendoring it is that its most
  recent act upstream was to announce it is winding down.

Both are reference-only, so neither can break a build; the distinction matters
only to whether we keep carrying them.

### `.gitmodules` `branch` fields

Every submodule declares a `branch`, and `git submodule update --remote`
resolves it against the remote. A `branch` naming a ref that no longer exists on
the remote makes that submodule un-updatable, silently, forever — which is
exactly what happened to `z/ZcashFoundation/z3` when upstream renamed `dev` to
`main` on 2026-05-30 and nobody noticed for months (fixed in #847). The check's
`--upstream` mode `git ls-remote`s every `branch` in `.gitmodules`; it is the
cheapest of the three rules and the one that would have caught that.

---

## Why a scheduled issue and not a gate

The offline half of `scripts/check-dependency-register.mjs` — this page agreeing
with `.gitmodules`, the `[patch.crates-io]` set, every constraint source §3's
holds name, and the four wallet lockfiles its measured numbers came from —
depends on nothing outside this repository, so it is safe to run on a pull
request and it does.

The network half is deliberately **not** a required check. Every one of its
verdicts is a statement about somebody else's repository: whether `zcash/librustzcash`
merged a PR, how many commits upstream `main` has gained, whether a remote still
publishes a branch. Wiring that into branch protection hands a third party's
merge queue — or an api.github.com outage — the ability to redden `main` for a
contributor who touched none of it. Upstream merging #3010 is *good news*; it
must not be an incident for whoever happens to open a PR that hour.

So it runs weekly and on `workflow_dispatch`, and files (or updates) a single
issue. The action item lands in the tracker where fork retirement belongs,
nobody is blocked, and the thing that failed for months — nobody looking — is
the thing that is now automated.
