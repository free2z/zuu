# Native host runtime

Free2Z host applications use a relocatable CPython runtime, the canonical
`rs/zcash-payment-hooks` daemon, and the isolated
`rs/zcash-wallet-recovery` executable. The package is derived from the exact
backend image selected by a signed website release. Deployment configuration,
receiving identities, service definitions, wallet paths, secrets, and activation
controls belong to the deployment repository.

The preparation protocol does not authorize activation. A consumer must verify
both releases independently, match their source commit and backend digest,
check its observed platform, and assemble an inactive candidate. Before service
activation, the deployment controller must separately prove its UID, inherited
producer-lock descriptors, wallet/WAL mounts, timeouts, process cleanup, source
guards, and readiness behavior. Packaging qualification cannot prove a live
service's configuration.

## Package construction

The build job reads a verified Linux amd64 backend image export without
extracting arbitrary archive paths. Image links resolve inside that image;
cycles and paths escaping its root fail. The CPython interpreter, standard
library, installed application dependencies, application source, certificates,
cached tokenizer data, and license files are copied into a new tree. A virtual
environment is not a supported input.

The package includes the backend image's timezone database and its Debian
copyright notice. Launchers set `PYTHONTZPATH` and `TZDIR` to the verified
`runtime/share/zoneinfo` directory, bind that directory read-only at
`/usr/share/zoneinfo`, and set `TZ=UTC` before importing application code.
Python uses `PYTHONTZPATH`, libc uses `TZDIR`, and Django validates timezone
names at `/usr/share/zoneinfo`. The binding must expose the selected bundle's
directory and files, not a copy or the host's timezone database. Launchers also
set `SSL_CERT_FILE` to `runtime/share/ca-certificates.crt` and
`TIKTOKEN_CACHE_DIR` to `runtime/share/tiktoken-cache`, using absolute paths in
the verified assembly. With Python's `-I`, the trusted launcher must explicitly
add that assembly's `py` directory to the import path; inherited `PYTHONPATH`
is ignored.

Both executables must be compiled from the same ZUU commit with the repository's
locked Rust toolchain and their independent Cargo lockfiles, inside the selected backend image.
The tool archive checksums in `build/free2z/host-tools.json` are build inputs.
No compiler, dependency installation, or package download runs on the receiving
host. Rust dependency license files and their package inventory accompany the
binary.

Crate license files for both Rust graphs are read from archives whose checksums match their lockfiles,
including author and notice files. Packages that omit separate license texts
use reviewed snapshots in `build/free2z/host-licenses/`, bound to the exact crate
version, archive checksum, upstream commit, and text digests. Supplements never
replace files present in the crate archive. The provenance record distinguishes
crate-supplied VCS identities from an explicitly documented repository/version
match. Every registered supplement must match the lockfile; only resolved
packages enter the output. Unknown missing texts and changed checksums fail
the build; no license material is downloaded during packaging.

The packager parses ELF program headers and dynamic strings without running
the loader or `ldd`. It copies every declared non-glibc dependency from the
image. Conflicting library names, unresolved dependencies, unsupported search
paths, and requirements newer than glibc 2.36 fail. Every native object receives
its own relative `DT_RUNPATH`; an executable's `RUNPATH` alone does not resolve
an extension's transitive dependencies. Derivation evidence records source and
patched hashes, dependency edges, and build input identities.

Psycopg 3's Python implementation locates `libpq` through system discovery
rather than `DT_NEEDED`. One byte-pinned relocation changes that resolver to
the bundled `runtime/lib/libpq.so.5`; missing files and symlinks fail. Its exact
upstream input hash and transformed output hash are recorded. A dependency
update requires reviewing that relocation again. Qualification requires an OS
loader cache with no `libpq` entry and verifies the selected bundle path; no
`LD_LIBRARY_PATH` or system-library fallback is supplied.

The receiving host supplies only the glibc 2.36 ABI and its loader. The explicit
library names are `ld-linux-x86-64.so.2`, `libc.so.6`, `libdl.so.2`, `libm.so.6`,
`libmvec.so.1`, `libpthread.so.0`, `libresolv.so.2`, and `librt.so.1`.
PyAV's bundled x265 library uses `libmvec.so.1`, the vector math library from
the host's glibc installation. It must resolve on the receiving system; it is
not copied from the backend image. Bundling it would introduce glibc's private
ABI into the payload, which the ELF parser rejects. Missing host vector math
support fails native import qualification. Consumers must admit this exact
library list and independently qualify the receiving namespace before activation.
This is not an arbitrary Linux portability
claim. Libraries loaded dynamically by application code require qualification
coverage as well as static dependency inspection.

Host admission must observe `/etc/nsswitch.conf` and installed name-service
providers. The qualified profile uses only `files dns` for host lookup.
Additional modules such as systemd or SSS require an explicitly reviewed
matching profile or rejection before activation. Qualification performs a
synthetic `/etc/hosts` lookup with networking disabled; it cannot establish the
receiving host's live DNS or NSS behavior without that host observation.

## Qualification

`scripts/free2z/host-runtime-qualify.py` runs under the bundled interpreter with
`-I`, an empty starting environment, a read-only payload, a non-root receiving
UID, and no network. The qualification container must not contain the source
image, another Python installation, credentials, or real wallet data. Invoke it
at two unrelated absolute payload prefixes to exercise relocation.

It checks Python's resolved prefix and import paths, `pip check`, Django's
application registry, application/native imports, the bundled certificate
store, and loaded native mappings. It executes the daemon's help command,
verifies the read-only timezone binding's directory and file identities,
resolves UTC and Asia/Tokyo through Python and libc using the bundle,
rejects installed timezone-package fallback, and exercises Django REST
Framework timestamp serialization. It
proves a flock survives direct Python exec with the receiving UID, checks
SIGTERM delivery/reaping, and reads a synthetic SQLite WAL database through a
read-only connection. These checks exercise the bundled interpreter and
libraries; they do not replace the daemon's lifecycle tests or the deployment
controller's activation rehearsal.

The archive is deterministic USTAR with only regular files, sorted paths,
zero ownership/timestamps, and modes `0444` or `0555`. It contains no links,
host configuration, deployment entrypoint, or environment secrets. Every file
is inventoried by path, SHA-256 digest, size, and mode.

## Preparation manifest, version 2

The manifest has exactly these top-level fields:

| Field | Contract |
| --- | --- |
| `schema_version` | Integer `2` |
| `protocol` | `free2z-host-preparation-v2` |
| `source` | `repository: free2z/zuu`, exact 40-character `commit` |
| `build` | `workflow: .github/workflows/free2z-host-release.yml`, decimal-string `run_id`, integer `run_attempt` |
| `web_release` | `release_id` hashes the retained website manifest bytes; `backend_digest` identifies its exact backend OCI manifest |
| `platform` | Linux, Debian 12, x86_64, glibc 2.36, loader path and explicit system-library allowlist |
| `runtime` | Bundled CPython implementation/version/SOABI and `evidence: runtime/derivation.json` |
| `archive` | `name: host-runtime.tar`, SHA-256, byte size, and SHA-256 of `host-files.json` |

The host's system Python is not part of `platform`. A host with Python 3.11 can
execute a qualified bundle carrying CPython 3.12 because the bundle supplies
that interpreter and its dependencies. Consumers must reject unknown fields
and protocols rather than inferring compatibility from a version string.

The release producer requires a successful signed website release whose commit
is its trusted protected-main workflow commit or an ancestor of it. The workflow,
website verifier and publisher always run from the protected-main dispatch
checkout, fetched with full history. Before reading anything from the selected
commit, the producer proves `git merge-base --is-ancestor <commit> <checkout>`
with replacement refs disabled; a shallow checkout fails closed. It then
extracts that commit's tree (`git archive`, no `.git`) and builds and qualifies
the native code from it: every recorded build input must equal its blob at the
selected commit. Pull request, fork and unmerged commits are rejected even when
GitHub can serve their objects. The manifest `source.commit` and the host
release tag name the application commit. The signing certificate's source
digest is the workflow checkout, so consumers verifying an older application
commit must accept a workflow digest that descends from it on `main`.
The preparation build has
read-only permissions. A separate publishing job may attest and upload the
opaque archive and manifest; it must never execute the artifact, application,
or a dependency installer. Publication does not activate a service: promotion
requires an independent consumer that verifies the signed evidence.

### Automatic publication and recovery

A successful **Free2Z website release** on protected `main` triggers **Free2Z
paired publication** after the website workflow completes. The dispatcher
checks the exact successful run attempt, published release asset, source tag,
retained Actions artifact, and that the source commit is protected `main` or
already merged into it. It dispatches
`free2z-host-release.yml` on `main` with the immutable
`free2z-web-<commit>-<run>-<attempt>` tag. Changes to the payment daemon, Rust
toolchain, root license, and host publisher also trigger website publication so both halves
can use the same source commit.

The dispatcher executes only its trusted default-branch helper. It does not
execute release contents, application code, or dependency installers. Its job
has `contents: read` and `actions: write`; no deployment credentials are needed.
GitHub permits `workflow_dispatch` events created with the repository's
[`GITHUB_TOKEN`](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow),
and the [dispatch API](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)
requires Actions write permission. The host producer retains its protected-main
`workflow_dispatch` identity and independently verifies website signatures,
image provenance, and exact source before image use.

A merge to `main` while a website release is building no longer strands that
release: the dispatcher still pairs it, and the host build compiles the website's
own commit with the current protected-main producer. Each website invocation
has its own host concurrency group, so preparations for successive merges do not
cancel each other's pending runs. Changes outside the website publisher's path
filters may still require a manual full publication.

For a dispatcher retry, an existing host run with the exact website tag in its
run title suppresses another dispatch, whether queued, running, successful, or
failed. Recover a failed host preparation with **Re-run all jobs** on that host
run. The dispatcher inspects at most 100 artifacts and the host runs created
since the website run started (at most 100); larger histories fail closed. GitHub's dispatch API has no idempotency
key: a transport failure can occur after acceptance. Inspect host runs before
retrying an uncertain dispatch; the helper never retries its POST automatically.

To pair a host with a named website release (for example one that finished
after another merge, or whose automatic dispatch was skipped), run **Free2Z
paired publication** on `main` with the website `web_run_id` and
`web_run_attempt`. It applies the same evidence and duplicate checks:

```sh
gh workflow run free2z-web-host-dispatch.yml --repo free2z/zuu --ref main \
  -f web_run_id=<website run id> -f web_run_attempt=<attempt>
```

Dispatching `free2z-host-release.yml` on `main` directly with the tag as
`web_release_tag` also works, without the duplicate check. The host release publishes the manifest, archive,
inventory, separate attestation bundles, and retained website evidence as
`website-*` assets. The Actions artifact preserves website evidence under
`web-release/`.

Publication creates a draft, uploads and checks every asset's server-reported
digest, then publishes the complete release. A failed upload leaves an
unpublished draft. To retry a failed publishing job, choose **Re-run all jobs**
or start a new dispatch. A publish-only retry is rejected because its attempt
number no longer matches the qualified build; it cannot relabel an earlier
artifact with a new invocation identity.

The build requires at least 14 GiB of free scratch disk. Rust compilation and
tests run with two CPUs, a 6 GiB memory limit, bounded process counts, a
read-only source/image filesystem, and writable scratch directories. Downloaded
tools are checksum-verified before use. The build container can fetch locked
public Cargo dependencies; qualification containers have no network.

Run the data-only regression suite without Docker or downloads:

```sh
python3 -m unittest discover -s scripts/free2z/tests -p test_host_runtime.py -v
```

This suite verifies rejection behavior and deterministic packaging. Only a
successful Linux qualification run establishes native runtime compatibility.
