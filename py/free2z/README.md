# Free2Z backend

This directory contains the Django API, background workers, database migrations,
and supporting Python libraries for the Free2Z website. The application source
uses the `dj`, `f2z`, `gcp`, `twatter`, and `zcashrpc` Python namespaces.

Use Python 3.12. From this directory:

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --require-hashes -r requirements/main.txt
python -m pip install --require-hashes -r requirements/test.txt
export PYTHONPATH="$PWD"
```

Regenerate a dependency lock from the repository root with
`scripts/free2z/compile-python-requirements-lock.sh main` or
`scripts/free2z/compile-python-requirements-lock.sh test`. The helper uses the
pinned Linux image and hash-verified compiler tools. Test dependencies are
constrained by the production lock. CI tool locks use the same helper with
`ci-audit`, `ci-lint`, or `ci-policy`. Each has a direct input constrained by the
production lock; these tools are installed in separate environments.

Website CI audits all seven Python locks and checks every applicable package
and version in the report. It separately installs compiler and language-data
tools with required artifact hashes. Tool installations use `--ignore-installed`
so packages supplied by virtual-environment bootstrap cannot bypass hash checks.
To verify a developer lock locally with Python 3.12, run
`python scripts/free2z/install-python-tool-lock.py lock-tools --verify-only`
from the repository root; `language-data` selects the CLDR tool environment.

The background worker [recovery contract](../../docs/free2z/jobs/recovery.md)
describes lease fencing, conservative healing latency, and process exit after
a confirmed lease-thread stall.

Connected-app low-balance notices are off by default. A refused admission
coalesces pending work under the creator lock; the existing `ledger.expire_holds`
worker claims at most one delivery attempt per account per 24 hours. The
worker calls the single `events.low_balance_notice.drain` seam; event delivery
and mail policy are owned by `events`, while the ledger retains enqueue SQL.
The cooldown starts at claim, not enqueue, and remains in force after off/on.
Changing the preference clears pending work and increments its generation, so
a claimed job from prior consent cannot send after re-consent. An ambiguous
email attempt is never retried or replaced by a site notice: a worker crash or
provider failure can therefore lose an informational notice. A confirmed
address receives mail only when the existing email-notification and opt-out
policy permits it; otherwise the account gets an in-site event. No email is
required. Email delivery runs while the creator lock is held so opting out
serializes with the send; provider timeouts bound that wait.
The first-party preference API binds both reads and writes to the displayed
account ID. A write also rechecks the authenticated account epoch and active
state under the creator lock; a changed account or session returns 409.

Deploy `g12f.0123` and `ledger.0008` before updated gateway and worker pods.
Old workers ignore pending notices until the new worker is live. Old gateways
enqueue ledger hold refusals after the migration; pre-hold refusals need the
new gateway, so that portion begins only after its rollout. Reverse migrations
are bounded and refuse to discard saved consent or cooldown state; roll forward
once any such state exists.

The test suite uses PostgreSQL with the pgvector extension. Give each checkout
its own database and port, then set `DBHOST`, `DBPORT`, `DBNAME`, `DBUSER`, and
`DBPASS` for that disposable database. Run `python -m pytest` here. Test fixtures
replace external Pub/Sub calls; paid provider credentials are not required for
the ordinary application tests. Tests that exercise external binaries describe
their prerequisites beside the test.

Website CI cuts the suite into twelve shards by the times in `.test_durations`; a
test without a record counts as an average one. Every shard uploads what its
tests took. When shards drift apart, or a shard warns that it used 85% of its
ten minutes, refresh the file from a run in which every backend shard finished
and commit it:

```sh
shards="$(mktemp -d)"
gh run download RUN_ID --repo free2z/zuu --pattern 'backend-durations-*' --dir "$shards"
python ../../scripts/free2z/merge-pytest-durations.py "$shards"
```

If evenly cut shards still pass 85% on slow runners, add shards in
`.github/workflows/free2z-web-ci.yml` and `scripts/free2z/check-ci-contract.py`
rather than raising the time budget.

The native payment-delivery tests combine the Rust journal and executable hooks
with the isolated PostgreSQL database. Install the repository's pinned Rust
toolchain and the crate's build prerequisites, precompile the harness, then run
these tests explicitly from this directory:

```sh
cargo test --locked --manifest-path ../../rs/zcash-payment-hooks/Cargo.toml --test financial_delivery --no-run
PAYMENTD_NATIVE_BRIDGE_TEST=1 python -m pytest dj/apps/g12f/test_paymentd_native_credit.py -q
```

The harness uses synthetic receiving events and test database state. It does not
scan a live wallet or establish production host custody or deployment evidence.

The website entrypoint is `dj/free2z/manage.py`; set
`DJANGO_SETTINGS_MODULE=dj.free2z.dev_settings` for local development. Run migrations
before starting the server:

```sh
python dj/free2z/manage.py migrate
python dj/free2z/manage.py runserver 127.0.0.1:8000
```

Web reauthentication is enabled per provider through
`SOCIAL_WEB_REAUTH_PROVIDERS`, a comma-separated list of `google`, `github`,
and `x`; `twitter` is accepted as an environment alias for `x`. The default is
empty. Register the exact first-party `/oauth/reauth-callback` URL with each
provider before enabling it. Native OAuth configuration alone does not establish
web callback readiness; the separate legacy-X login path is unchanged.

Production uses `dj.free2z.prod_settings`. It requires explicitly provisioned
credentials and signing keys; generated test keys are not production keys.
Deployment, infrastructure configuration, and secret provisioning are maintained
separately. Application images contain no production credentials.

`CHANNEL_REDIS_HOST` and `CHANNEL_REDIS_PORT` configure Redis for the caches and
the WebSocket channel layer; the development defaults are localhost and 6379.
Three optional variables apply to the same connections. `CHANNEL_REDIS_PASSWORD`
is sent with `AUTH`. `CHANNEL_REDIS_TLS=true` connects with TLS and verifies both
the server's certificate chain and that it names `CHANNEL_REDIS_HOST`.
`CHANNEL_REDIS_TLS_CA` holds the CA certificates to trust as PEM text. Unset or
empty leaves each one off.

The Redis caches store JSON (`dj/free2z/cache_values.py`), so a cached value must
be a string, number, bool, `None`, or a list or string-keyed dict of those. The
backend tests check every value written to the local cache against that rule.
`CACHE_FORMAT_VERSION` in that module is part of each key; change it whenever the
stored format changes, so pods of two releases never read each other's values.

A renamed account's old username stays reserved for that account. The optional
`USERNAME_HOLD_DAYS` (default 90; 0 stops new holds) sets for how long, and
`USERNAME_HOLD_MAX_PER_ACCOUNT` (default 10) how many names one account may hold
before it must go back to one or wait. Meanwhile the name has no profile page
and nobody else can register it, rename to it, or use it as a page address.
Staff free a name early by deleting its row under **Username holds** in the
admin.

`PROJECT_ID` and `GS_BUCKET_NAME` select optional
Google Cloud resources. `STATIC_ROOT` overrides the collected static-file
location for production builds. Keep these values in the deployment environment.

Payment host operations require separately supplied deployment configuration.
`FREE2Z_DEPLOYMENT_ROOT` selects an absolute directory containing the approved
host authority and guard under `zcash/pipeline`. The application compares that
guard with the installed root-managed guard before accepting financial events;
missing configuration refuses the operation. `NODE_HEALTH_SUPPORT_TABLE` and
`NODE_HEALTH_FLOOR_POLICY` select node-monitoring policy files. The
`guarded_release()` maintenance check expects the legacy host bundle layout
(`py/dj`, `py/zcashrpc`, and `zcash/pipeline`); a website image alone is not a
payment-host release bundle.

The API schema is `dj/free2z/openapi/f2z.yaml`. The Svelte website generates its
client from that file. `BUILD_SHA` identifies application source;
`DEPLOYMENT_SHA` and `APP_RELEASE_ID` identify deployment configuration and the
selected artifact set. `/api/healthz` exposes those three identities without
contacting a database or external service.

First-party source in this project is MIT licensed. Third-party data and code
retain the notices supplied with their files.

## Job admission and poster backfills

Poster admission counts each owner's `todo`, `doing`, and `aborting` job
until terminal, even with a stale lease. Unlike the original early-release
proposal, this reserves the slot across recovery: requeueing an abandoned job
must not oversubscribe an owner after another job has filled its slot. The
upload and sweep paths use the cap; already queued work is not displaced.

Higher Procrastinate priorities are fetched first. Export cleanup uses
`RECOVERY`, between `INTERACTIVE` and `DEFAULT`, rather than `MAINTENANCE`:
expired archives and abandoned exports need timely cleanup, while interactive
requests retain precedence. Poster backfills use fixed `BACKFILL`, below all
other named classes. Priority cannot interrupt a running job, and sustained
higher-priority traffic can delay lower-priority work.

For poster bulk enqueue, inspect first and then choose a small slice:

```sh
python dj/free2z/manage.py backfill_video_posters --dry-run
python dj/free2z/manage.py backfill_video_posters --limit 50 --rate 40 --max-inflight 100
```

Enqueue requires `--limit` or `--all`, plus `--rate` (jobs per minute) and
`--max-inflight`. Priority is fixed by the command, not a command-line option.
The in-flight check counts nonterminal poster jobs before each serialized
batch; concurrent upload and sweep admissions can exceed that snapshot. The
backfill bypasses per-owner admission, so it can delay new work for those owners.

We accept scheduled pacing rather than add a runtime rate limiter for the
documented single-worker configuration: the repository's [compose example](../../build/free2z/compose.yml)
sets worker concurrency to one, the command limits its queued additions, and
the lower priority lets eligible live work be fetched first. Before enqueueing,
operators must verify the actual worker replica count and concurrency; the
example does not establish the current deployment configuration or protect an
external service's rate. `schedule_at` only sets a not-before time: after downtime overdue
jobs can start back-to-back, and neither the snapshot limit nor worker
concurrency guarantees a rate or protects an external service from bursts.
Operators should use smaller slices and a conservative in-flight limit when
that matters. Revisit runtime limiting if worker concurrency increases or a
strict downstream rate is required; priority also cannot preempt a long decode.

Language display names are generated by `scripts/free2z/gen-language-names.py`
from the repository root. Use a separate Python environment with the hash-locked
`py/free2z/requirements/language-data.txt`; the CLDR data and trie dependency do
not belong in the runtime image. Regeneration preserves the curated language
sets defined in `f2z/languages.py`.

See [Content languages](../../docs/free2z/web/languages.md) for registry changes,
translation evidence, catalog behavior and the limits derived from the offering.

From the repository root, `PYTHONPATH=py/free2z DJANGO_SETTINGS_MODULE=pytest_settings python scripts/free2z/economy-writer-register.py --write` refreshes the model and
writer source inventory using the installed locked backend dependencies. This
inventory identifies call sites requiring review; it is not financial approval
or evidence about a deployed service.

### Cantonese language repair (g12f 0122, #1284)

The storage inventory is `g12f_zpage.source_language`,
`g12f_zpage.detected_language` (the latest detector label),
`g12f_zpagetranslation.language` (legacy reads/dual writes), and
`g12f_zpagevariant.language` (source, human and AI variants). These four
columns are repaired together. `language_source` records provenance, not a
language tag. `g12f_zpagemutationactor.language` is immutable historical actor
evidence and stays verbatim, as do deletion/export snapshots, job payloads,
translation cache/quote state, idempotency hashes and financial history. A
`TranslationQuote` is an in-memory dataclass, not another language column.

The repair considers only bare `yue` and `yue-*` primary tags (case and edge
whitespace included) that the current registry accepts. For example `yue` and
`YUE` become `yue-Hant`, `yue-hant` becomes `yue-Hant`, and `yue-hans-cn`
becomes `yue-Hans-CN`. Already canonical `yue-Hans`, `yue-Hant-HK` and
`yue-Latn` remain unchanged; regions are not discarded or guessed. Invalid or
unknown labels, NULL, empty values and all other languages are untouched.

**Collision policy: abort, never choose a winner.** Before writing anything,
check each affected page for two variants or two legacy translations that
would have the same canonical language, and for a source/legacy-translation
collision even without a variant mirror. Also check the page source against
human/AI variants, even when both the source mirror and legacy translation
are missing: neither rewriting a bare source onto a canonical translation nor
rewriting a bare translation onto a canonical source is allowed. This includes
two different aliases mapping to one destination, not only an existing
`yue-Hant` destination. The
source and its source-variant mirror, and a translation and its variant mirror,
are intentionally allowed across tables. Only an `origin="source"` variant
may mirror the page source; a human/AI variant at that identity is distinct
content and blocks the repair whenever either label would change.
Pre-existing collisions unaffected by the repair are not reconciled. Errors identify page, model, row IDs and labels;
no content is printed. Owners must explicitly reconcile conflicting content
outside this migration; no row is silently merged, overwritten or deleted.

Deployment owners can run this read-only, repeatable preflight in their own
environment before applying migrations:

```sh
python dj/free2z/manage.py plan_yue_language_migration --database default
```

It uses a repeatable-read, read-only transaction, reports field counts by
old/new label, and exits unsuccessfully on collisions. It is advisory: actual
migration 0122 repeats preflight while holding PostgreSQL SHARE ROW EXCLUSIVE
locks on the three tables, blocking writers but permitting ordinary readers.
A three-second lock acquisition budget fails/retries rather than waiting
indefinitely. Plan a quiet deployment window and pause/drain writers and paid
translation jobs first: old in-flight payloads must not recreate aliases after
the repair. Apply via the normal `migrate` deployment step, rerun the preflight
(expect zero updates), and check both published variant URL spellings. Capture
counts, collision resolutions, deployment and URL-check evidence in the
operators' external deployment record; repository tests are not that evidence.
No cloud access or external execution is needed to implement this change.

Only language columns change, in one transaction. IDs, slugs/addresses, content,
publication/lifecycle dates, timestamps, model provenance, source digests,
paid balances, reservations, receipts and audit rows stay intact. Thus old
`/variants/yue/` links and canonical `/variants/yue-Hant/` links both resolve
through existing URL normalization after migration. Rerunning is a no-op.
Reversing the migration leaves canonical labels in place: there is no safe
way to infer which spelling an originally canonical row used.

### Dependency reconciliation (issue #1338)

The backend image uses Python 3.12; its runtime authority is `requirements/main.in`
plus the generated hash lock. `django-dbbackup` 5.4.0 and `google-cloud-pubsub`
2.43.0 were already present in both. This update moves PyAV 19.0.1 to 19.0.2,
certifi 2026.10.19 to 2026.10.23, OpenAI 3.29.0 to 3.38.0, and Autobahn
26.10.1 to 26.10.2; the constrained audit-tool lock follows certifi. PyAV's
[release](https://github.com/PyAV-Org/PyAV/releases/tag/v19.0.2) includes a
channel-layout double-free fix and a CPython 3.12 Linux wheel. Autobahn's
[changelog](https://github.com/crossbario/autobahn-python/blob/master/docs/changelog.rst)
identifies the peer-certificate fix for newer pyOpenSSL. OpenAI's
[release notes](https://github.com/openai/openai-python/releases/tag/v3.38.0)
record its SDK changes; provider streaming and usage must remain compatible for
OpenAI-compatible services, not just OpenAI. Certifi's [release](https://github.com/certifi/python-certifi/releases/tag/2026.10.23)
updates the trust bundle. The main lock and CI audit lock are regenerated with
the pinned lock tools; no other tracked requirements lock contains these pins.

The separate local media test server moves Flask 3.0.0 to 3.1.3 and Flask-CORS
4.0.0 to 6.0.0. Flask 3.1 drops Python 3.8; the backend contract is 3.12.
The server intentionally retains its all-origin CORS policy and loopback bind.
[Flask's release](https://github.com/pallets/flask/releases/tag/3.1.3) and
[Flask-CORS advisory](https://github.com/advisories/GHSA-8vgw-p6qm-5gr7)
describe fixes included by these versions.


### Host participant retirement rollout

`DYTE_HOST_EVICTION_JOBS_ENABLED` is a strict boolean environment setting that
is false by default. First deploy the release with this setting false everywhere
and verify that every worker which can consume the `default` queue registers
`dyte.retire_host_evictions`. Only a later reviewed deployment may enable the
setting for producers and workers. Do not combine these two release phases.

While disabled, host eviction obligations remain in `CreatorMeeting.host_evictions`;
HTTP handlers and task retries cannot enqueue retirement jobs. An existing host
can keep broadcasting and send heartbeats. A first host can start when there is
no retained participant, in-flight claim or pending retirement. Reconnection
mints a new provider participant, so reconnects and takeovers that require
retirement return a retryable 503 while the gate is disabled.
Normal start–stop–start usage is also restricted after the first release of the
seat. Treat this phase as a temporary broadcast maintenance interval: the
separate enablement deployment is required to restore repeat starts and
reconnections. A 60-second retry alone cannot end this maintenance restriction.

After enablement, the existing live-room sweep inspects up to 100 obligation
rows and queues at most one retirement job per tick using a primary-key cursor
stored in Postgres (`dyte.SweepCursor`), including released and non-live
meetings.
Each retirement invocation attempts one provider obligation and retains the
rest for later jobs. Backoff belongs only to the obligation that failed; other
due obligations receive an immediate follow-up. Persisted retry deadlines
coalesce matching work without delaying a shorter retry behind a longer one.
Cursor progress is independent of cron cadence and of
the shared cache, whose production configuration swallows Redis errors; catch-up
therefore keeps advancing past manual-review rows during a Redis outage. A
database failure reading the cursor is logged and leaves the obligations for a
later tick. Apply migration `dyte.0024_sweepcursor` before the release that
reads it; until then the catch-up logs the failed read and does nothing. It coalesces
retirement jobs by meeting and preserves manual review states. Delayed
start-claim recovery, fresh revocations and failed-attempt retries use separate
queueing locks so delayed work cannot hold back a newly actionable eviction.
Disabling the gate again stops execution and retries without
clearing obligations; a subsequent enabled sweep recovers them. Do not roll back
to worker code without the task registration while queued jobs can still exist.

### Recovery mail consent — draft, rollout held

Issue #1288 remains open pending an owner product decision. The proposed rule
is option 2: retain the existing opt-out for confirmation, password reset,
notifications and other mail. A confirmed address is disclosed as suppressed
only to its authenticated account; an unconfirmed address proves no control of
the mailbox and must not reveal the global list. Support and the account holder
can use a different address. This proposal is not owner approval and must remain
on draft/rollout hold until that decision and the remaining review are complete.

The ledger and API are unchanged. New recovery senders lock Creator, Email,
then the address gate, recheck the current account, address, credential and
opt-out, and start the provider invocation while holding the gates. A committed
unsubscribe, removal or ownership change that wins those locks prevents a new
invocation. An invocation that wins first is already in flight: a subsequent
change cannot recall it, and provider acceptance is not proof of delivery.
The gate has a wall-clock deadline. On timeout the provider process is killed
and reaped before the gates are released, but a request already accepted by the
provider can still be delivered; its outcome is unknown and its issuance is not
refunded as a known failure. Supported ORM opt-out inserts, including bulk inserts, take the same
address gate; raw SQL, bulk address rewrites and uncoordinated writers are not
part of this protocol and must not be used during its rollout.

The provider worker requires Linux `PR_SET_PDEATHSIG`: it refuses to send on
other platforms or when parent binding fails, and checks for parent death both
before and after installing the signal. Recovery lock waits use transaction-local
limits and the anonymous reset response remains generic when a gate is busy.
The existing expiring reset-quota counter is not claim-specific: a refund
after expiry and recreation can affect a later claim. That inherited limitation
is outside this change and is not a guarantee of claim-specific refunds.

There is no schema migration. Old replicas read the same opt-out ledger but do
not take this gate, and rolling back to them removes the ordering guarantee.
**Keep the draft and rollout hold until all old mail senders and opt-out writers
have drained and the replacement fleet has been verified.** Source tests do
not establish that deployment condition.

### Free2Z TOTP token issuance and rollout ([#369](https://github.com/free2z/zuu/issues/369))

The mounted password contract is `POST /api/auth/login[/]` with password,
CAPTCHA and `otp_token` in the same request. It issues a session only after
consuming the code; there is no password-only challenge credential to replay,
expire or exchange across users. Basic headers authenticate neither it nor the
normal Knox endpoint. `/api/token/login/` exchanges an authenticated credential; for
an enrolled account it now requires that credential's current, user-bound,
unexpired AuthContext to carry `otp` and the binding earned by verifying
the currently enrolled seed. Disable/re-enrolment or seed rotation cannot
upgrade an old session or token to the new factor. It inherits that context without
refreshing its authentication time. Routes that sign in or issue a credential
share a five-attempt, five-minute account budget; turning two-factor on or off
has another of the same size, so neither delays the other. Both fail closed on
cache failure, and every accepted code burns its time step under the
account-then-OTP row locks. The account lock also
serializes absent and pending enrolment through credential issuance. Production uses the shared Redis cache.

Native clients use `POST /api/token/password/`: password and, when enrolled,
`otp_token` in one request, verified write-free (no hash upgrade) and
re-checked under the account lock before a Knox token exists; Knox's
five-live-token limit is enforced there before a code is spent. A native app
cannot show reCAPTCHA and there is no app attestation, so its stuffing control
is two counters not keyed on the caller's address
([`otp/password_admission.py`](dj/apps/otp/password_admission.py)): ten
failed passwords per username per 15 minutes (429
`password_attempts_exhausted`, the same for unknown names), and a global cap
of `PASSWORD_TOKEN_GLOBAL_FAILURE_LIMIT` failed passwords (default 100) per
`PASSWORD_TOKEN_GLOBAL_WINDOW_SECONDS` (default 600), both read from the
environment, past which the route refuses every password attempt (503
`temporarily_unavailable`, logged as `password_token_global_brake`). Both
fail closed when the counter store is down. Either lock can be triggered on
purpose; it pauses native password sign-in only, never the website, social,
Zcash or passkey sign-in. Changing a password and turning two-factor off with a
password share a counter of the same size per signed-in account, separate from
both of those: past it the route answers 429 without checking the password. The
OIDC consent POST takes the consenting accounts'
locks before reading the factor and holds them through code issuance.

Historical Knox rows have no reliable “OTP completed” marker. Their source
field `knox_authtoken.created` permits conservative retirement of all tokens
created before a fixed rollout cutoff for currently enrolled accounts:

1. Deploy the enforcement release to **all** serving pods and verify health.
   Record the deployed source SHA and the aware UTC time at which the last
   old pod stopped serving. Do not run revocation during `migrate` or a mixed
   fleet, and do not infer that a source commit timestamp is a deployment time.
2. Dry-run `manage.py revoke_pre_totp_tokens --before <recorded-UTC-time>`.
3. Under the existing deployment approval, add `--apply`; each invocation
   retires at most 500 rows (configurable from 1 to 5000). Repeat with the
   **same cutoff** until `Retired 0 tokens`. The command prints counts only.
   A rollback does not restore retired credentials; users must sign in again.

This is idempotent bounded cleanup, not an ownership event: it also forgets
those tokens' AuthContexts, preserves newer and unenrolled accounts' tokens,
and does not bump account epochs, remove sessions, recovery codes or OAuth
grants. No production mutation is part of development or tests. Legacy
sessions without OTP context cannot mint replacement bearers for enrolled
accounts. Existing tests cover the other session issuers and deletion gates;
[`otp/test_token_issuance.py`](dj/apps/otp/test_token_issuance.py) covers
the public password/Knox chain;
[`otp/test_enrollment_issuance_races.py`](dj/apps/otp/test_enrollment_issuance_races.py)
proves PostgreSQL enrolment serialization, factor replacement refusal and
concurrent bounded cleanup. Password, OTP, social, Zcash and email password
change/reset issuers retain these locks through issuance in the request-wide
POST transaction; the legacy Twitter GET callback retains its explicit
transaction. The binding follows the proved factor, including when password
recovery reauthenticates a fresh user object.

The additive AuthContext column has a database default for old-pod inserts.
Legacy contexts have no binding and require fresh OTP login to exchange a
token. Revocation tests and local implementation do not establish production
acceptance; keep #369 open until the approved rollout is verified.

Enrollment membership is read by each cleanup batch, not frozen at the
cutoff. Accounts disabled at that snapshot are excluded, and enrollment
changes between batches can change membership. `Retired 0` describes that
invocation only. Capture counts and enrollment conditions in the deployment
record and repeat the approved fixed-cutoff audit after concurrent enrollment
changes settle. Cleanup does not claim to revoke every historic credential
of accounts that are no longer enrolled.

### Free2Z RealtimeKit v4 migration (#1275)

Provider documentation reviewed **2026-11-10**:

- [Web Core release notes](https://developers.cloudflare.com/realtime/realtimekit/release-notes/web-core/): 2.0 removes `joinRoom`/`leaveRoom`, deprecated chat and permission APIs, and server-discovered iframe plugins. Use `join`/`leave` and client-declared plugin components.
- [Web UI release notes](https://developers.cloudflare.com/realtime/realtimekit/release-notes/web-ui-kit/): UI 2.x requires Core 2.x; 2.0.3 repairs reconnect audio and participant rendering. Prejoin errors supersede join errors.
- Re-reviewed **2026-11-15** for the move to the latest stable set: Core/React **2.0.4** (2026-10-19) is fixes only (mobile earpiece-vs-speaker selection, an audio-activity reporter leak after `leave()`, waitlisted requests lost across reconnects); its type declarations are byte-identical to 2.0.3 and its endpoint set is unchanged. UI/React UI **2.0.3** and Recording SDK **0.0.4** remain the latest stable releases. Core 2.0.3 moved signaling, logs and telemetry onto `api.realtime.cloudflare.com` (`wss://…/ws`, `/logs`, `/telemetry`); the UI kit loads assets from `rtk-assets.realtime.cloudflare.com`.
- [Create meeting](https://developers.cloudflare.com/api/resources/realtime_kit/subresources/meetings/methods/create/) and [RealtimeKit API inventory](https://developers.cloudflare.com/api/resources/realtime_kit/): account/app v4 routes, Bearer authorization, and `success`/`data` envelopes. SDK versions do not determine REST API versions.
- [Webhook signatures](https://developers.cloudflare.com/realtime/realtimekit/webhooks/): public RSA key distribution remains at `https://api.realtime.cloudflare.com/.well-known/webhooks.json`, outside the authenticated control plane.
- Re-reviewed **2026-12-14** when the legacy v2 Basic mode was retired. REST API targeted: **Cloudflare API v4**, `https://api.cloudflare.com/client/v4/accounts/{account_id}/realtime/kit/{app_id}/…`, `Authorization: Bearer` (the reference labels these endpoints Beta and shows no page date). Documented shapes used by the injected tests: success `{"success": true, "data": {…}}` (create meeting → `data.id`/`status`; add participant → `data.id`/`token`; active session → `data.id`/`status` `LIVE`|`ENDED`/`live_participants`; kick → `data.action`/`participants[].id`) and errors `{"success": false, "error": {"code": <http status>, "message": …}}`, e.g. active-session 404 `No active session found for meeting_id …`. The legacy `api.realtime.cloudflare.com/v2` REST surface is not documented in the current reference. SDKs on `main` on that date: Svelte and classic React Core/UI (and React wrappers) **2.1.0**; native Free2Z Core/React **2.0.4**, React UI **2.0.3**. Latest stable published: Web Core and Web UI Kit **2.2.0** (2026-12-02; UI 2.2.0 requires Core 2.2.0), still arriving as paired dependency bumps.

Svelte (`ts/svelte/free2z`), classic React (`ts/react/free2z`), and native Free2Z's React WebView (`wallet/free2z`) target the latest stable set: Core and the React wrapper **2.0.4**, UI and React UI **2.0.3**. Native Free2Z does not use the React Native SDK. The React 2.0.4 wrapper depends exactly on Core 2.0.4; React UI 2.0.3 depends exactly on UI 2.0.3 (npm manifests reviewed 2026-11-15). Pre-release `staging`/`agent` dist-tags are never used. Classic remains supported; its public/private routes are retained. No application declares provider plugins or uses removed chat/permission methods. Unused classic recording/addon/background package declarations are removed; the Svelte custom recorder retains its independent 0.0.4 recording SDK.

The backend has one injectable control-plane boundary in `dj/apps/dyte/client.py`, and every RealtimeKit REST call (including the producer adapter in `producer_provider.py`, which passes its own app and token) goes through it. It speaks only the Cloudflare v4 API. Configure these **server-only** values in the `free2z` Kubernetes secret (namespaces `stage` and `prod`) — never a Vite/public env:

```dotenv
# Cloudflare API v4, Bearer token (Realtime or Realtime Admin permission)
RTK_ACCOUNT_ID=<32-hex Cloudflare account ID>
RTK_APP_ID=<RealtimeKit app ID>
RTK_API_TOKEN=<Cloudflare API token>
DYTE_CONNECT_TIMEOUT_SECONDS=3
DYTE_READ_TIMEOUT_SECONDS=10
```

A missing or malformed value fails closed without sending a request. The legacy Dyte-compatible v2 mode (HTTP Basic `DYTE_ORG:DYTE_KEY` at `RTK_API_BASE_URL/v2/…`, selected by `RTK_API_MODE`) was retired in #1275; its credentials stopped working in November 2026 and those variables are now ignored, so they can be dropped from the secret.

Each serving process logs one `event=rtk_api_mode_selected` line (`auth_mode` = `v4`, `v4_keys_present`, `keys_present`; WARNING when any v4 value is missing). Every failed provider call logs one `event=rtk_provider_request_failed` line with `operation`, `status` (HTTP status; `0` when no response was received or credentials are unusable), `auth_mode` (`v4`), `reason` (`http_status`|`transport`|`invalid_response`|`not_configured`|`invalid_request`) and, when the error envelope has an integer one, `provider_code`. ERROR for 401/403 and `not_configured`, WARNING otherwise. Documented "no active session"/"already gone" 404s that the client then confirms against the meeting are not failures and are not logged. No body, header, URL or credential is ever logged. Both lines are a single JSON message, which Cloud Logging stores as `jsonPayload`.

`python manage.py rtk_check_credentials` makes one read-only list-meetings call and prints the auth mode and HTTP status as JSON (exit 1 unless accepted) — run it as a detached Job to prove a new credential before relying on it. `--mode auto|v4` is still accepted for existing runbooks; both probe the v4 credential.

Preserve the existing app, `webinar1` host and `webinar-participant` viewer presets, webhook registration, and recorder origin; this code does not create or activate deployment configuration. Existing meeting IDs and participant claims remain unchanged. The client disables redirects and automatic retries; mutation timeouts remain ambiguous outcomes. Recording controls retain their shorter `(2, 3)` deadlines and admission policy. The public signing-key fetch sends no API credential. Recording file downloads and the same-origin recorder readiness probe are separate bounded HTTP boundaries, not control-plane calls.

No live credentials, remote configuration changes, recording starts, or billed provider calls are part of local verification. Injected HTTP tests can prove request construction and failure classification; browser mocks can prove UI transitions. Neither establishes signed participant-token acceptance, SFU connectivity, real reconnect/media recovery, webhook delivery, recording success, or installed native WebView behavior. Those require a separately authorized integration run. Streaming lifecycle #1334, webhook settlement #1335, and CI gate selection #1528 are independent; this migration changes no schemas, activation holds, or workflows.

Operation payloads reviewed on the same date: [kick participants](https://developers.cloudflare.com/api/resources/realtime_kit/subresources/active-session/methods/kick_participants/) accepts `participant_ids`; [start recording](https://developers.cloudflare.com/api/resources/realtime_kit/subresources/recordings/methods/start_recordings/) accepts `meeting_id`, `url`, and `max_seconds`. The API lists `Realtime`/`Realtime Admin` permissions. Select the required account scope in your token provisioning process; this change does not provision tokens. An active-session or active-recording 404 is treated as empty only after the meeting itself is confirmed to exist.

Native WebView CSP changes are derived from the installed Core 2.x bundle (re-checked against 2.0.4) and Chromium tests: signaling uses `wss://api.realtime.cloudflare.com/ws`; `worker-timers@7.0.60` creates a blob worker during initialization. The native policy therefore permits that signaling origin and `worker-src 'self' blob:`. No eval, WASM, or iframe permission is added. The browser CSP test includes negative controls for both the API origin and blob worker source.

[Delete participant](https://developers.cloudflare.com/api/resources/realtime_kit/subresources/meetings/methods/delete_meeting_participant/) returns a success acknowledgement with optional `data`; the client accepts absent data only for explicit mutation acknowledgements. Creation/read routes still require and validate their consumed data. Retirement 404s also require a confirmed meeting before being considered complete.


Review follow-up: the pooled HTTP session preserves the CI-selected public CA path (`REQUESTS_CA_BUNDLE`, then `CURL_CA_BUNDLE`, otherwise Requests' normal verified default) while disabling ambient netrc and proxy credentials. This matches the pinned `scripts/ci-trust-bootstrap.mjs` helper's certificate-path contract; it never disables certificate verification. CA selection occurs when a worker thread first creates its session, after CI/bootstrap or deployment environment configuration.

Classic React now owns browser-navigation and unmount cleanup in `DyteLeave`, with a per-meeting effect guard so repeated pagehide/popstate/unmount notifications call `leave()` once. `RtkMeeting.leaveOnUnmount` is explicitly false to avoid a second independent teardown owner. The browser harness exercises these application handlers and cleanup; its mocked UI does not establish provider media teardown or SFU behavior.


### PPV platform-credit sharing

Policy1 PPV admission captures an immutable `dyte.PpvCreditAdmission` before
issuing a viewer token. The receipt binds the original creator, viewer account
epoch, provider app, room/session, host seat and displayed rate. Admission
requires a live provider-confirmed host with a fresh seat lease; it does not
require a legal payee or cash-compensation agreement. The minimum viewer balance
is an eligibility check, not a credit hold.

An authenticated participant departure resolves its canonical provider identity
outside financial transactions. Settlement rounds duration up to whole minutes,
collects one platform credit per whole pair of those minutes first, then collects
the displayed creator rate multiplied by those minutes and rounded up to whole
credits. Collection is limited to spendable credits. The entire collected creator
portion is credited to the original creator, with existing debt repaid first.
All ledger legs, the immutable delivery receipt, credit activity events and their
notification outbox entries commit together. A recipient limit or database
failure rolls back the delivery claim and all collection. An immutable
`PpvCreditObservation`, committed after signature and canonical-identity
verification but before settlement, retains the original delivery proof for
recovery. It contains no bearer token or raw provider payload. No cash payable is
created, and retained evidence does not reserve the viewer's credits.

The existing five-minute `dyte.recover_recording_deliveries` task independently
recovers recording work and at most 50 due credit observations. Credit retries
use the captured evidence without provider calls, with exponential backoff up
to six hours and at most twelve automatic attempts. Each branch stops starting
work after its 30-second budget and checks stuck work before processing its
queue. Database operations have server timeouts and a client watchdog covering
setup through commit. Recovery requires one explicitly configured database host;
DNS resolution runs in a bounded, reaped child process, and connection attempts
share the operation deadline. The watchdog interrupts a retained socket while
the owning thread closes the database connection. A lost commit response requires
rereading the original receipt on a fresh connection; it does not authorize
another credit posting. Failed or exhausted work emits the structured
`ppv_credit_recovery_required` alert; observations older
than one hour also produce a stuck-work signal. Exhausted evidence is retained
for review. The readonly admin and `ppv_credit_recovery` command expose pending
state. `ppv_credit_recovery --key <observation-key>` previews one item; an
authorized operator can retry that original evidence with `--execute --money
--reason <review-reason>`. Execution records an `OperatorAction`, never replaces
evidence or bypasses ledger caps, and may collect less if the viewer's spendable
balance has changed.

The receipt retains actual collected amounts and ledger references. Duplicate
callbacks and overlapping intervals for the same provider session/viewer cannot
collect twice, including overlap with historical cash delivery receipts. Existing
`ea_` admissions retain their original cash settlement and recorded terms; new
cash PPV admissions are refused. SDK compensation and purchase/refund receipts
retain their separate contracts. A correction must identify the original receipt
and ledger entries; a credit receipt is not a cash-purchase refund cursor.

The `pc_` participant format requires callback reader protocol2 and migration
`dyte.0021_ppv_credit_receipts`. Deployment must quiesce and prove the absence of
old admission writers before applying this migration, which refuses new cash
PPV admissions immediately. It must install and prove the compatible reader on
the canonical callback routes before candidate API processes and recovery
workers resume. Post-migration recovery must use the compatible candidate;
restoring an old API image cannot restore its cash-admission writer.
The schema cannot be reversed while economic policy1 is active or an admission
exists. Release orchestration and deployed reader proof are maintained separately
from these source-level checks.
