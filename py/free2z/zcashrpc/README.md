# zcashrpc: wallet hydration and transaction-detail recovery

This note covers how the payment adapter handles a mined received transaction
whose full bytes or memo are missing from the wallet database. That happens when
the wallet's enhancement step got a provider `NotFound` and dropped its own
retrieval request (free2z/zuu#1340). Deployment paths, receiving identities and
environment-specific procedures live in the deployment repository.

## What "unknown" means

`wallet_hydration.incomplete_received_transactions` counts positive shielded
received notes whose transaction `raw` bytes are missing or whose `memo` is
`NULL`. It counts spent notes too.

- A missing memo is **unknown**. It is never treated as "no memo".
- A decrypted `0xF6` memo is a genuine **NoMemo** and is complete.
- A missing retrieval-queue entry is not evidence of complete data. The audit
  reads the notes directly.

An unknown note never authorizes crediting. The adapter masks its instructions
but keeps the note's identity, value and confirmations for reconciliation, and
`credit_creators` reports it as blocked presence. Other verified payments keep
crediting.

The per-cycle preflight (`python -m zcashrpc.wallet_hydration`) first advances
recovery by one bounded pass, then runs the read-only audit. The credit
commands' admission gate runs only the audit and never runs recovery.

The preflight exits non-zero, so the cycle credits nothing and sends no success
heartbeat, when any of these happens:

- a wallet schema or database read fails
- the audit exhausts its SQL or time budget
- recovery state is invalid
- a recovery command fails or times out during a txid's fast lane
- the recovery pass deadline runs out before the pass commits any checkpoint
- one recovery page query exhausts its own SQL or time budget

A pass that stops at its row budget is progress, not a failure. So is a pass
whose deadline runs out after it committed a checkpoint, between pages or
between transactions. A later page only starts when a full page time budget
(`PAGE_SECONDS`) remains. Either way the pass saves its checkpoint and prints
`wallet recovery advanced one bounded page`, and the cycle credits normally.
It never prints `full transaction hydration verified`. The next cycle resumes
from the checkpoint.

## Recovery (opt-in)

Recovery only runs when all four variables are set. Setting only some of them is
an error.

| Variable | Meaning |
|---|---|
| `WALLET_RECOVERY_BINARY` | the `wallet-recover` executable (`rs/zcash-wallet-recovery`) |
| `WALLET_RECOVERY_SERVER` | lightwalletd endpoint (TLS) |
| `WALLET_RECOVERY_NETWORK` | `main` or `test` |
| `WALLET_RECOVERY_STATE` | retry sidecar, a private SQLite file in an owned `0700` directory, never the wallet or its companions |

Each pass walks the wallet's `transactions` table from a checkpoint stored in
the sidecar, in SQL pages of 4096 rows (`SCAN_PAGE_ROWS`). Each page query
returns only mined transactions that still have an unknown positive note: the
audit's predicate, probed per pool through the wallet's existing
`idx_<pool>_received_notes_tx` index. Hydrated history is skipped inside
SQLite, so on a wallet of about 110k transactions a newly unknown note is found
in the same cycle (free2z/zuu#1777). Recovery adds no index and no migration to
the wallet. For each such transaction it runs
`wallet-recover --txid … --height …`. The command checks the wallet's
mined height, the provider's height, the txid and a positive shielded received
output. Then it stores the transaction through the wallet library's
`decrypt_and_store_transaction`. A `NotFound` answer prints `unavailable` and
writes nothing to the wallet. Nothing edits the wallet's queue tables with SQL.

Bounds for one pass: at most 262,144 examined transactions (`SCAN_ROWS`), 256
transactions with an unknown note visited (`CANDIDATE_ROWS`), 5 command runs
(`BATCH`), a 20 second deadline and 1 KiB of command output. Each page query
has its own 2,000,000-opcode and 2 second budget (`SQL_STEPS`, `PAGE_SECONDS`).
An exhausted page budget fails the pass closed. Reaching `SCAN_ROWS` or
`CANDIDATE_ROWS` is a row-budget stop.

Each txid is retried on this schedule (`retry_delay`):

1. Fast lane: three attempts, 5 minutes apart (`FAST_ATTEMPTS`, `COOLDOWN`).
2. Slow lane: one attempt per hour (`SLOW_COOLDOWN`), until the note is
   hydrated.

A transient `NotFound`, timeout or transport failure therefore never ends
recovery for a note. The attempt is reserved before the command runs, so a
crash or restart cannot skip the cooldown. Once a note is hydrated it is no
longer unknown and is never requested again.

The two lanes treat a failed command differently:

- **Fast lane:** a command failure or timeout fails the pass closed. Each txid
  can withhold crediting for at most three cycles.
- **Slow lane:** a failure is recorded against that txid and the pass moves on
  to the next transaction. The preflight prints `N slow-lane lookup(s) failed`
  and the cycle credits normally.

A slow-lane timeout spends the pass deadline. That pass ends as bounded
progress, with its checkpoint kept.

A persistent provider outage or wallet incompatibility therefore never
withholds crediting of verified payments. The affected notes stay unknown, so
`credit_creators` keeps reporting them as blocked presence.

Stored `attempts` never exceeds 3. A build from before the slow lane existed
reads such a sidecar as "exhausted", not invalid, so rolling back needs no
sidecar change. The older build then stops retrying those notes. The newer
build resumes them.

## Existing consumed requests

The scan does not depend on the wallet's retrieval queue. Notes whose requests
were consumed before recovery was enabled are found by the same scan. Enabling
recovery is the supported path, and no wallet SQL repair is needed or
authorized. The binary opens only a wallet whose schema exactly matches the
wallet library it was built with. It never migrates a wallet. A wallet from a
different library revision is refused. Each newly unknown txid then costs up
to three fail-closed cycles in its fast lane. After that its hourly slow-lane
failures are only reported, until the deployment qualifies a matching build or
disables recovery.

## Operator dispositions

`manage.py dispose_zec_memo` records a human decision for one note, keyed by
txid, pool and output index. That covers an unknown note that was investigated
and refunded, or resolved some other way. A decision retires the note's blocked
presence. It never issues or reverses 2Z and never touches the wallet. Spending
a note does not resolve it. The meaning of a decision when the same note is
hydrated later belongs to the disposition command and the captured-note
processor. A refunded note must never issue 2Z.

## Application validation and live acceptance

The tests in this directory (`test_wallet_recovery.py`, `test_wallet_hydration.py`,
`test_wallet_client_contract.py`) and in `rs/zcash-wallet-recovery/tests`
use synthetic wallets and a controllable provider. Together they cover:

- data that is unavailable at first and arrives later
- genuine NoMemo
- consumed requests
- bounds and the slow lane
- restart and duplicate delivery
- fail-closed gates

Passing them is application validation only. Live operational acceptance is a
separate step, recorded privately by the deployment: provider behavior, wallet
schema compatibility, serialization with sync, and the heartbeat and alert
wiring.
