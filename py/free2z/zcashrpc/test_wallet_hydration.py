"""Unknown full-transaction data must not be confused with a genuine no-memo note."""

import itertools
import sqlite3
from contextlib import closing, contextmanager, redirect_stderr
from io import StringIO
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from zcashrpc.wallet_hydration import incomplete_received_transactions, main


class WalletHydrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / "wallet.sqlite")
        with self.database() as conn:
            conn.execute("CREATE TABLE transactions (id_tx INTEGER PRIMARY KEY, raw BLOB)")
            for pool in ("sapling", "orchard", "ironwood"):
                conn.execute(f"CREATE TABLE {pool}_received_notes (transaction_id INTEGER, value INTEGER, memo BLOB)")

    @contextmanager
    def database(self):
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                yield conn

    def add_note(self, pool, raw, value=909007, memo=None):
        with self.database() as conn:
            tx = conn.execute("INSERT INTO transactions(raw) VALUES (?)", (raw,)).lastrowid
            conn.execute(f"INSERT INTO {pool}_received_notes VALUES (?, ?, ?)", (tx, value, memo))

    def test_all_pools_missing_raw_fail_even_without_retrieval_queue(self):
        for pool in ("sapling", "orchard", "ironwood"):
            self.add_note(pool, None)
        self.assertEqual(incomplete_received_transactions(self.path), 3)

    def test_decrypted_no_memo_is_known_but_null_remains_unknown(self):
        self.add_note("ironwood", b"full transaction", memo=b"\xf6" + bytes(511))
        self.add_note("sapling", b"full transaction", memo=None)
        self.assertEqual(incomplete_received_transactions(self.path), 1)

    def test_partial_enhancement_reports_unresolved_notes(self):
        self.add_note("orchard", b"full transaction", memo=b'{"act":"buy_2z","id":"buyer"}')
        self.add_note("ironwood", None)
        self.assertEqual(incomplete_received_transactions(self.path), 1)

    def test_unknown_note_reports_degraded_without_stopping_verified_payments(self):
        self.add_note("ironwood", None)
        output = StringIO()
        # Legacy BUY mode: credit_creators owns the per-note BLOCKED line.
        with patch("zcashrpc.paymentd_mode.buy_producer_mode", lambda: "legacy"), \
                patch.dict("os.environ", {"WALLET_DB": self.path}), redirect_stderr(output):
            self.assertEqual(main(), 0)
        self.assertIn("credit-loop: 1 positive", output.getvalue())
        self.assertRegex(output.getvalue().strip(),
                         r"^credit-loop: .+$")
        self.assertIn("Verified payments continue", output.getvalue())
        self.assertNotIn("cycle ok", output.getvalue())

    def test_schema_failure_still_returns_nonzero(self):
        with self.database() as conn:
            conn.execute("ALTER TABLE ironwood_received_notes DROP COLUMN memo")
        with patch.dict("os.environ", {"WALLET_DB": self.path}), redirect_stderr(StringIO()):
            self.assertEqual(main(), 1)

    def test_zero_value_outputs_do_not_block(self):
        self.add_note("ironwood", None, value=0)
        self.assertEqual(incomplete_received_transactions(self.path), 0)

    def test_invalid_empty_raw_and_dangling_transaction_fail(self):
        self.add_note("orchard", b"")
        self.add_note("sapling", "not a transaction blob")
        with self.database() as conn:
            conn.execute("INSERT INTO ironwood_received_notes VALUES (999, 1, NULL)")
        self.assertEqual(incomplete_received_transactions(self.path), 3)

    def test_unknown_pool_and_missing_columns_fail_closed(self):
        with self.database() as conn:
            conn.execute("CREATE TABLE future_received_notes (transaction_id INTEGER, value INTEGER)")
        with self.assertRaises(ValueError):
            incomplete_received_transactions(self.path)
        with self.database() as conn:
            conn.execute("DROP TABLE future_received_notes")
            conn.execute("ALTER TABLE ironwood_received_notes RENAME COLUMN value TO amount")
        with self.assertRaises(sqlite3.Error):
            incomplete_received_transactions(self.path)

    def test_missing_database_not_created_and_existing_database_not_modified(self):
        missing = str(Path(self.temp.name) / "missing.sqlite")
        with self.assertRaises(sqlite3.Error):
            incomplete_received_transactions(missing)
        self.assertFalse(Path(missing).exists())
        before = Path(self.path).read_bytes()
        self.assertEqual(incomplete_received_transactions(self.path), 0)
        self.assertEqual(Path(self.path).read_bytes(), before)

    def test_corrupt_database_fails_closed(self):
        Path(self.path).write_bytes(b"not a sqlite database")
        with self.assertRaises(sqlite3.Error):
            incomplete_received_transactions(self.path)

    def test_exclusive_writer_lock_fails_closed_then_can_retry(self):
        with self.database() as writer:
            writer.execute("BEGIN EXCLUSIVE")
            with self.assertRaises(sqlite3.OperationalError):
                incomplete_received_transactions(self.path)
        self.assertEqual(incomplete_received_transactions(self.path), 0)

    def add_history(self, pool, count, *, start=0):
        """Bulk fully hydrated history with an indexed note->transaction join."""
        with self.database() as conn:
            conn.execute(f"CREATE INDEX IF NOT EXISTS {pool}_tx ON {pool}_received_notes(transaction_id)")
            first = conn.execute("SELECT COALESCE(MAX(id_tx), 0) FROM transactions").fetchone()[0] + 1
            conn.executemany("INSERT INTO transactions(id_tx, raw) VALUES (?, x'01')",
                             ((first + i,) for i in range(count)))
            conn.executemany(f"INSERT INTO {pool}_received_notes VALUES (?, ?, ?)",
                             ((first + i, 1000 + i, b"\xf6" + bytes(511)) for i in range(count)))

    def test_unknown_notes_page_when_credit_creators_does_not_run(self):
        # The maintenance loop runs credit_creators, which owns the per-note
        # BLOCKED line, only in legacy BUY mode. Every other mode must keep the
        # aggregate line that monitoring/log-metrics/zec-credit-blocked.json
        # counts, or masked notes disappear from monitoring.
        metric = r"(?m)^credit_(creators|pages_unified): CREDITING BLOCKED - .+$"

        def broken():
            raise OSError("unreadable producer selection")

        self.add_note("ironwood", None)
        cases = [("legacy", lambda: "legacy", False), ("paymentd", lambda: "paymentd", True),
                 ("invalid", lambda: "invalid", True), ("unreadable", broken, True)]
        for name, mode, pages in cases:
            output = StringIO()
            with self.subTest(mode=name), patch("zcashrpc.paymentd_mode.buy_producer_mode", mode), \
                    patch.dict("os.environ", {"WALLET_DB": self.path}), redirect_stderr(output):
                self.assertEqual(main(), 0)
                self.assertIn("credit-loop: 1 positive", output.getvalue())
                if pages:
                    self.assertRegex(output.getvalue(), metric)
                    self.assertIn("CREDITING BLOCKED - 1 positive", output.getvalue())
                else:
                    self.assertNotIn("CREDITING BLOCKED", output.getvalue())

    def test_fully_hydrated_wallet_never_pages_in_paymentd_mode(self):
        self.add_note("orchard", b"full transaction", memo=b'{"act":"buy_2z","id":"buyer"}')
        output = StringIO()
        with patch("zcashrpc.paymentd_mode.buy_producer_mode", lambda: "paymentd"), \
                patch.dict("os.environ", {"WALLET_DB": self.path}), redirect_stderr(output):
            self.assertEqual(main(), 0)
        self.assertNotIn("CREDITING BLOCKED", output.getvalue())

    def test_large_fully_hydrated_history_is_audited_within_each_page_budget(self):
        # 110,000+ notes used to exhaust the single statement's 2,000,000-opcode
        # budget, failing both credit commands on every cycle.
        self.add_note("orchard", None)                    # unknown, first page
        self.add_history("orchard", 110_000)
        self.add_note("orchard", b"full", memo=None)      # unknown, last page
        self.add_note("orchard", None, value=0)           # zero value: never counted
        self.add_history("sapling", 5_000)
        self.add_note("ironwood", b"full", memo=b'{"act":"buy_2z","id":"buyer"}')
        self.assertEqual(incomplete_received_transactions(self.path), 2)
        output = StringIO()
        with patch.dict("os.environ", {"WALLET_DB": self.path}), redirect_stderr(output):
            self.assertEqual(main(), 0)
        self.assertIn("credit-loop: 2 positive", output.getvalue())

    def test_page_boundaries_count_each_note_exactly_once(self):
        from zcashrpc import wallet_hydration
        for value in range(1, 11):
            self.add_note("sapling", None if value % 3 == 0 else b"full",
                          value=value, memo=b"m")
        for page in (1, 2, 3, 9, 10, 11):
            with self.subTest(page=page), patch.object(wallet_hydration, "AUDIT_PAGE_ROWS", page):
                self.assertEqual(incomplete_received_transactions(self.path), 3)

    def test_paged_audit_keeps_statement_and_total_bounds_fail_closed(self):
        from zcashrpc import wallet_hydration
        self.add_history("orchard", 20_000)
        # Every page still has the per-statement opcode budget...
        with patch.object(wallet_hydration, "SQL_STEPS", 1000), self.assertRaises(sqlite3.OperationalError):
            incomplete_received_transactions(self.path)
        # ...and the whole audit a wall-clock bound across pages.
        clock = itertools.count(0, 7)
        with patch.object(wallet_hydration.time, "monotonic", lambda: next(clock)), \
                patch.object(wallet_hydration, "AUDIT_PAGE_ROWS", 100), \
                self.assertRaises(sqlite3.OperationalError):
            incomplete_received_transactions(self.path)
        with patch.object(wallet_hydration, "AUDIT_SECONDS", 0), \
                patch.dict("os.environ", {"WALLET_DB": self.path}), redirect_stderr(StringIO()):
            self.assertEqual(main(), 1)

    def test_total_deadline_is_checked_between_pages_without_the_progress_callback(self):
        # The whole-audit bound must not depend on the SQLite progress
        # callback firing: cheap pages can finish under its opcode interval.
        from zcashrpc import wallet_hydration
        self.add_history("orchard", 50)
        clock = itertools.count(0, 7)
        with patch.object(wallet_hydration, "bounded_sql", lambda conn, deadline: (lambda d: None)), \
                patch.object(wallet_hydration.time, "monotonic", lambda: next(clock)), \
                patch.object(wallet_hydration, "AUDIT_PAGE_ROWS", 10), \
                self.assertRaisesRegex(sqlite3.OperationalError, "AUDIT_SECONDS"):
            incomplete_received_transactions(self.path)

    def test_concurrent_writer_between_pages_does_not_change_the_snapshot(self):
        # The wallet keeps scanning while the audit pages. Every page reads
        # the snapshot the audit began with: a note committed mid-audit is
        # neither half-counted nor double-counted, and the next audit sees it.
        from zcashrpc import wallet_hydration
        with self.database() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
        self.add_note("orchard", None, memo=b"m")       # unknown until raw arrives
        self.add_history("orchard", 50)
        real_bounded_sql = wallet_hydration.bounded_sql
        pages = []

        def bounded_sql_with_writer(conn, deadline):
            renew = real_bounded_sql(conn, deadline)

            def renew_then_write(page_deadline):
                pages.append(page_deadline)
                if len(pages) == 3:
                    # A separate connection commits while the audit's read
                    # transaction is open: a new unknown note in a page not
                    # yet read, and the already-counted note hydrated.
                    with closing(sqlite3.connect(self.path, timeout=1)) as writer:
                        with writer:
                            writer.execute("INSERT INTO transactions(id_tx, raw) VALUES (900001, NULL)")
                            writer.execute("INSERT INTO orchard_received_notes VALUES (900001, 5, NULL)")
                            writer.execute("UPDATE transactions SET raw=x'01' WHERE id_tx=1")
                renew(page_deadline)
            return renew_then_write

        with patch.object(wallet_hydration, "bounded_sql", bounded_sql_with_writer), \
                patch.object(wallet_hydration, "AUDIT_PAGE_ROWS", 10):
            self.assertEqual(incomplete_received_transactions(self.path), 1)
        self.assertGreater(len(pages), 3)
        # A fresh audit sees the committed state: first note now hydrated,
        # the newly written note unknown.
        self.assertEqual(incomplete_received_transactions(self.path), 1)
        with self.database() as conn:
            self.assertIsNone(conn.execute(
                "SELECT raw FROM transactions WHERE id_tx=900001").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
