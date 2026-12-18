"""Transaction-detail recovery and hydration audit after compact wallet sync.

The pinned devtool's enhancement command can consume a retrieval request after
a provider NotFound and still exit zero. A missing queue entry is therefore not
proof of complete transaction data. Check positive shielded received notes
directly; a NULL memo is unknown while decrypted F6 NoMemo is legitimate.
Unknown notes are reported in aggregate by the read-only audit and their
instructions are masked by the adapter, without halting verified payments.
Opt-in recovery uses a separate native command and supported wallet APIs.
The audit never edits wallet data, and neither path repairs queue SQL.
"""

import os
import sqlite3
import sys
import subprocess
import time
from contextlib import closing
from pathlib import Path


RECEIVED_TABLES = frozenset((
    "sapling_received_notes",
    "orchard_received_notes",
    "ironwood_received_notes",
))


SQL_STEPS = 2_000_000

# The audit reads received notes in keyset pages of this many rows. Each page
# gets the full SQL_STEPS / PAGE_SECONDS budget, so the bound on any single
# statement is unchanged while a long, fully hydrated history no longer has
# to fit inside one statement's budget.
AUDIT_PAGE_ROWS = 4096
PAGE_SECONDS = 2
# Wall-clock bound on one whole audit, across every page and pool. Exceeding it
# fails closed exactly like an exhausted statement budget.
AUDIT_SECONDS = 30


def bounded_sql(conn, deadline):
    """Bound SQLite value allocation, schema enumeration and VM work.

    Returns ``renew(deadline)``: it starts a fresh SQL_STEPS opcode budget
    under a new (never later than the caller's own) deadline, for callers that
    split bounded work into pages. Callers that do not page ignore it.
    """
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 4 * 1024 * 1024)
    conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 16384)
    conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 128)
    budget = {'steps': 0, 'deadline': deadline}

    def expired():
        budget['steps'] += 1000
        return int(budget['steps'] > SQL_STEPS
                   or time.monotonic() >= budget['deadline'])

    def renew(page_deadline):
        budget['steps'] = 0
        budget['deadline'] = page_deadline

    conn.set_progress_handler(expired, 1000)
    return renew


def received_pools(conn):
    tables = set()
    for index, (name,) in enumerate(conn.execute("SELECT name FROM sqlite_schema WHERE type='table' LIMIT 257")):
        if index == 256 or len(name) > 128:
            raise ValueError('wallet schema budget exceeded')
        tables.add(name)
    pools = tables & RECEIVED_TABLES
    unknown = {name for name in tables if name.endswith('_received_notes')} - RECEIVED_TABLES
    if not pools or unknown:
        raise ValueError('unsupported shielded received-note schema')
    return pools


def advance_recovery(wallet_db) -> bool:
    """Advance opt-in recovery by at most one bounded page.

    Returns ``False`` when the traversal stopped at its row budget with its
    checkpoint committed: that is progress, resumed by the next cycle, not a
    failure. Every other recovery error (deadline, fast-lane command failure,
    schema, state) still propagates and fails the preflight closed; slow-lane
    command failures are recorded per txid inside the pass (wallet_recovery).

    Only the per-cycle preflight (``main``) may call this. Credit admission
    (``verify_wallet``) never advances or restarts the traversal: when it did,
    each command gate rescanned from the cursor the preflight had just reset,
    so a history longer than one page could never be admitted.
    """
    from zcashrpc.wallet_recovery import ScanBudgetExceeded, recover_configured
    try:
        recover_configured(wallet_db)
    except ScanBudgetExceeded:
        return False
    return True


def verify_wallet(wallet_db):
    """Credit-admission check: the read-only hydration audit, nothing else.

    Unknown notes are counted here and refused per note by the credit
    commands (their instructions are masked by the adapter); recovery
    progress is neither required nor changed by admission.
    """
    return incomplete_received_transactions(wallet_db)


def incomplete_received_transactions(wallet_db: str) -> int:
    """Count positive received notes whose full transaction or memo is unknown.

    Read-only, in one read transaction (one consistent snapshot), in keyset
    pages over each note table's rowid. Every page is bounded exactly as the
    single statement used to be (SQL_STEPS opcodes, PAGE_SECONDS), and the
    whole audit by AUDIT_SECONDS; any exhausted bound raises and fails the
    caller closed. Paging only removes the old coupling between history length
    and the per-statement budget, which made a large fully hydrated wallet a
    permanent audit failure.
    """
    uri = Path(wallet_db).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as conn:
        conn.execute("PRAGMA query_only=ON")
        audit_deadline = time.monotonic() + AUDIT_SECONDS

        def page_deadline():
            return min(audit_deadline, time.monotonic() + PAGE_SECONDS)

        renew = bounded_sql(conn, page_deadline())
        conn.execute("BEGIN")
        try:
            pools = received_pools(conn)
            total = 0
            for table in sorted(pools):
                cursor = None
                while True:
                    # Explicit whole-audit bound between pages, independent
                    # of the SQLite progress callback (which only fires after
                    # N opcodes and so cannot see an already-expired audit
                    # before a cheap page runs). Same exception type as an
                    # interrupted statement, so callers fail closed alike.
                    if time.monotonic() >= audit_deadline:
                        raise sqlite3.OperationalError(
                            "wallet hydration audit exceeded AUDIT_SECONDS")
                    renew(page_deadline())
                    # Table names are selected exclusively from the fixed
                    # allowlist. Include all wallet accounts and spent notes:
                    # without full data their account-attribution memos remain
                    # unknown, not absent. Every row (including zero-value
                    # ones) advances the page, so a page is always bounded.
                    # Keyset on rowid: an index range scan, so each page
                    # costs O(page) regardless of how much history precedes it.
                    after = "" if cursor is None else "WHERE n.rowid > :cursor "
                    rows, last, unknown = conn.execute(
                        "SELECT COUNT(*), MAX(r), TOTAL(u) FROM ("
                        "SELECT n.rowid AS r, (n.value > 0 AND "
                        "(t.raw IS NULL OR typeof(t.raw) != 'blob' OR length(t.raw) = 0 "
                        "OR n.memo IS NULL OR typeof(n.memo) != 'blob')) AS u "
                        f"FROM {table} n "
                        "LEFT JOIN transactions t ON t.id_tx = n.transaction_id "
                        f"{after}ORDER BY n.rowid LIMIT :page)",
                        {"cursor": cursor, "page": AUDIT_PAGE_ROWS},
                    ).fetchone()
                    total += int(unknown)
                    if rows < AUDIT_PAGE_ROWS:
                        break
                    cursor = last
            return total
        finally:
            conn.rollback()


def _legacy_reporter_skipped() -> bool:
    """True unless the root-managed BUY producer is the legacy credit_creators.

    Fails toward reporting: an unreadable or invalid selection disables
    credit_creators in the maintenance loop too.
    """
    try:
        from zcashrpc.paymentd_mode import buy_producer_mode
        return buy_producer_mode() != "legacy"
    except Exception:
        return True


def main() -> int:
    wallet_db = os.environ.get("WALLET_DB")
    if not wallet_db:
        print("!! wallet hydration failed: WALLET_DB is required", file=sys.stderr)
        return 1
    try:
        traversal_complete = advance_recovery(wallet_db)
        incomplete = verify_wallet(wallet_db)
    except (OSError, sqlite3.Error, ValueError, subprocess.SubprocessError):
        print("!! wallet hydration failed: recovery or wallet audit unavailable", file=sys.stderr)
        return 1
    if not traversal_complete:
        print("credit-loop: wallet recovery advanced one bounded page; "
              "checkpoint retained for the next cycle", file=sys.stderr)
    if incomplete:
        if _legacy_reporter_skipped():
            # credit_creators owns the clearable per-note BLOCKED line, but the
            # maintenance loop runs it only in legacy BUY mode. Without it
            # nothing else reports masked notes, so restore the aggregate line
            # that monitoring/log-metrics zec_credit_blocked counts.
            print(
                f"credit_creators: CREDITING BLOCKED - {incomplete} positive "
                "shielded note(s) have unknown full transaction or memo data "
                "and the per-note reporter does not run in this BUY mode; "
                "page funding for those notes is withheld. Operator recovery "
                "may be required.",
                file=sys.stderr,
            )
        print(
            f"credit-loop: {incomplete} positive "
            "shielded note(s) have unknown full transaction or memo data; "
            "only those notes are ineligible. Verified payments continue. "
            "Provider NotFound may have consumed retrieval requests; "
            "operator recovery may be required. Per-note blocked presence and "
            "operator dispositions are reported by credit_creators.",
            file=sys.stderr,
        )
        return 0
    if traversal_complete:
        print("credit-loop: full transaction hydration verified")
    else:
        # Zero unknown notes, so nothing is masked; recovery is merely
        # mid-traversal. Never reported as a completed verification.
        print("credit-loop: no unknown positive notes; recovery traversal in progress")
    return 0


if __name__ == "__main__":
    sys.exit(main())
