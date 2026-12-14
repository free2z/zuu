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

These all fail closed, with no crediting and no success heartbeat: a schema or
database read error, a recovery command timeout or failure, an exhausted
row/time/SQL budget.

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
the sidecar. For each transaction that still has an unknown positive note, it
runs `wallet-recover --txid … --height …`. The command checks the wallet's
mined height, the provider's height, the txid and a positive shielded received
output. Then it stores the transaction through the wallet library's
`decrypt_and_store_transaction`. A `NotFound` answer prints `unavailable` and
writes nothing to the wallet. Nothing edits the wallet's queue tables with SQL.

Bounds for one pass: at most 256 scanned rows (`SCAN_ROWS`), 5 command runs
(`BATCH`), a 20 second deadline and 1 KiB of command output. A pass that hits
the row budget saves its checkpoint and does not report success.

Each txid is retried on this schedule (`retry_delay`):

1. Three fast attempts, 5 minutes apart (`FAST_ATTEMPTS`, `COOLDOWN`).
2. Then a slow lane of 1 h, 2 h, 4 h and 8 h.
3. Then at most one provider lookup per day (`MAX_COOLDOWN`), until the note is
   hydrated.

A transient `NotFound`, timeout or transport failure therefore never ends
recovery for a note. The attempt is reserved before the command runs, so a
crash or restart cannot skip the cooldown. Once a note is hydrated it is no
longer unknown and is never requested again.

## Existing consumed requests

The scan does not depend on the wallet's retrieval queue. Notes whose requests
were consumed before recovery was enabled are found by the same scan. Enabling
recovery is the supported path, and no wallet SQL repair is needed or
authorized. The binary opens only a wallet whose schema exactly matches the
wallet library it was built with. It never migrates a wallet. A wallet from a
different library revision is refused: every pass with a due attempt fails
closed, at the retry schedule above, until the deployment qualifies a matching
build or disables recovery.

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
