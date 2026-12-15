"""Exercise the production audit entry point and durable recovery scheduler."""
import contextlib
import io
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from zcashrpc.wallet_hydration import main
from zcashrpc.wallet_recovery import recover


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.wallet = str(Path(self.tmp.name) / 'wallet')
        self.state = str(Path(self.tmp.name) / 'recovery')
        self.config = dict(binary='wallet-recover', server='https://provider.invalid', network='main', state_path=self.state)
        with sqlite3.connect(self.wallet) as db:
            db.executescript('CREATE TABLE transactions(id_tx INTEGER PRIMARY KEY,txid BLOB,raw BLOB,mined_height INTEGER);'
                             'CREATE TABLE orchard_received_notes(transaction_id INTEGER,value INTEGER,memo BLOB);'
                             'CREATE INDEX notes_tx ON orchard_received_notes(transaction_id);')
            db.execute('INSERT INTO transactions VALUES(1,?,NULL,100)', (bytes(32),))
            db.execute('INSERT INTO orchard_received_notes VALUES(1,100000,NULL)')
            # No queue at all: the original enhancement request was consumed.
        Path(self.wallet).chmod(0o600)

    def test_notfound_then_restart_hydration_and_duplicate(self):
        calls = []

        def provider(args, *unused):
            calls.append(args)
            if len(calls) == 2:
                with sqlite3.connect(self.wallet) as db:
                    db.execute("UPDATE transactions SET raw=x'01'")
                    db.execute("UPDATE orchard_received_notes SET memo=x'f6'")
                return b'hydrated\n'
            return b'unavailable\n'

        with patch('zcashrpc.wallet_recovery.run_recovery_command', side_effect=provider):
            self.assertEqual(recover(self.wallet, **self.config, now=0), 1)
            self.assertEqual(recover(self.wallet, **self.config, now=1), 0)
            self.assertEqual(recover(self.wallet, **self.config, now=300), 1)
            self.assertEqual(recover(self.wallet, **self.config, now=600), 0)
        self.assertEqual(len(calls), 2)
        self.assertIn('--height', calls[0])

    def _hydrate(self):
        with sqlite3.connect(self.wallet) as db:
            db.execute("UPDATE transactions SET raw=x'01'")
            db.execute("UPDATE orchard_received_notes SET memo=x'f6'")

    def test_budget_survives_failure_and_restart(self):
        with patch('zcashrpc.wallet_recovery.run_recovery_command', side_effect=subprocess.TimeoutExpired('wallet-recover', 20)) as command:
            for now in (0, 300, 600):
                with self.assertRaises(subprocess.TimeoutExpired):
                    recover(self.wallet, **self.config, now=now)
            self.assertEqual(recover(self.wallet, **self.config, now=900), 0)
            self.assertEqual(command.call_count, 3)

    def test_notfound_outlasting_fast_retries_still_recovers_later(self):
        # Provider NotFound persists through every fast retry. The note must
        # stay recoverable (slow lane), not become terminal, so a later full
        # response hydrates it without operator action or queue SQL.
        from zcashrpc.wallet_hydration import incomplete_received_transactions
        calls = []

        def provider(args, *unused):
            calls.append(args)
            if len(calls) <= 3:
                return b'unavailable\n'
            self._hydrate()
            return b'hydrated\n'

        with patch('zcashrpc.wallet_recovery.run_recovery_command', side_effect=provider):
            for now in (0, 300, 600):
                self.assertEqual(recover(self.wallet, **self.config, now=now), 1)
            # Fast lane spent: nothing early, the slow lane retries later.
            self.assertEqual(recover(self.wallet, **self.config, now=900), 0)
            self.assertEqual(incomplete_received_transactions(self.wallet), 1)
            self.assertEqual(recover(self.wallet, **self.config, now=600 + 3600), 1)
            # Hydrated notes are never requested again.
            self.assertEqual(recover(self.wallet, **self.config, now=10 ** 9), 0)
        self.assertEqual(len(calls), 4)
        self.assertEqual(incomplete_received_transactions(self.wallet), 0)

    def test_transient_command_failures_do_not_end_recovery(self):
        # Transport outage/timeouts fail each pass closed (no success
        # heartbeat) but leave the note recoverable once the provider returns.
        outcomes = [subprocess.TimeoutExpired('wallet-recover', 20),
                    subprocess.CalledProcessError(1, 'wallet-recover'),
                    subprocess.CalledProcessError(1, 'wallet-recover')]

        def provider(args, *unused):
            if outcomes:
                raise outcomes.pop(0)
            self._hydrate()
            return b'hydrated\n'

        with patch('zcashrpc.wallet_recovery.run_recovery_command', side_effect=provider) as command:
            for now in (0, 300, 600):
                with self.assertRaises(subprocess.SubprocessError):
                    recover(self.wallet, **self.config, now=now)
            self.assertEqual(recover(self.wallet, **self.config, now=600 + 3600), 1)
            self.assertEqual(command.call_count, 4)

    def test_persistent_notfound_is_rate_bounded_across_restarts(self):
        from zcashrpc.wallet_recovery import FAST_ATTEMPTS, SLOW_COOLDOWN
        day = 86400
        with patch('zcashrpc.wallet_recovery.run_recovery_command', return_value=b'unavailable\n') as command:
            # Every pass reopens the sidecar: a fresh process each cycle.
            for now in range(0, 7 * day, 300):
                recover(self.wallet, **self.config, now=now)
            calls = command.call_count
        # Three fast tries 300 s apart (0, 300, 600), then one lookup per
        # hour from 4200 s on, for as long as the note stays unknown.
        self.assertEqual((FAST_ATTEMPTS, SLOW_COOLDOWN), (3, 3600))
        self.assertEqual(calls, 3 + len(range(600 + 3600, 7 * day, 3600)))
        with sqlite3.connect(self.state) as state:
            attempts, next_at = state.execute('SELECT attempts,next_at FROM recovery').fetchone()
        # Stored attempts never exceed the fast lane, so an older build reads
        # this sidecar as exhausted rather than invalid (rollback-safe).
        self.assertEqual(attempts, FAST_ATTEMPTS)
        self.assertLessEqual(next_at - 7 * day, SLOW_COOLDOWN)

    def _second_unknown_note(self):
        with sqlite3.connect(self.wallet) as db:
            db.execute('INSERT INTO transactions VALUES(2,?,NULL,100)', (bytes([2]) * 32,))
            db.execute('INSERT INTO orchard_received_notes VALUES(2,1,NULL)')

    def _spend_fast_lane(self):
        with patch('zcashrpc.wallet_recovery.run_recovery_command', return_value=b'unavailable\n'):
            for now in (0, 300, 600):
                recover(self.wallet, **self.config, now=now)

    def test_slow_lane_command_failure_never_halts_verified_payments(self):
        # A persistent outage or schema mismatch after the fast lane must not
        # withhold crediting: record it against that txid and keep going.
        self._spend_fast_lane()
        self._second_unknown_note()
        calls = []

        def provider(args, *unused):
            calls.append(bytes.fromhex(args[args.index('--txid') + 1])[::-1])
            if calls[-1] == bytes(32):
                raise subprocess.CalledProcessError(1, 'wallet-recover')
            return b'unavailable\n'

        env = dict(WALLET_DB=self.wallet, WALLET_RECOVERY_BINARY='wallet-recover',
                   WALLET_RECOVERY_SERVER=self.config['server'], WALLET_RECOVERY_NETWORK='main',
                   WALLET_RECOVERY_STATE=self.state)
        with patch.dict(os.environ, env), patch('zcashrpc.wallet_recovery.time.time', return_value=600 + 3600), \
                patch('zcashrpc.wallet_recovery.run_recovery_command', side_effect=provider), \
                patch('sys.stderr') as stderr:
            self.assertEqual(main(), 0)
        # The failing slow-lane txid did not stop the later note's lookup.
        self.assertEqual(calls, [bytes(32), bytes([2]) * 32])
        logged = ''.join(call.args[0] for call in stderr.write.call_args_list)
        self.assertIn('1 slow-lane lookup(s) failed', logged)
        with sqlite3.connect(self.state) as state:
            self.assertEqual(state.execute('SELECT attempts,next_at FROM recovery WHERE txid=?',
                                           (bytes(32),)).fetchone(), (3, 600 + 2 * 3600))

    def test_slow_lane_timeout_keeps_progress_without_failing_preflight(self):
        from zcashrpc.wallet_recovery import ScanBudgetExceeded
        self._spend_fast_lane()
        self._second_unknown_note()
        clock = iter([0, 0, 0, 0])

        def monotonic():
            return next(clock, 10 ** 6)

        with patch('zcashrpc.wallet_recovery.run_recovery_command',
                   side_effect=subprocess.TimeoutExpired('wallet-recover', 20)) as command, \
                patch('zcashrpc.wallet_recovery.time.monotonic', side_effect=monotonic), \
                patch('zcashrpc.wallet_recovery.bounded_sql'), patch('sys.stderr'), \
                self.assertRaises(ScanBudgetExceeded):
            recover(self.wallet, **self.config, now=600 + 3600)
        self.assertEqual(command.call_count, 1)
        with sqlite3.connect(self.state) as state:
            self.assertEqual(state.execute('SELECT cursor FROM checkpoint').fetchone()[0], 1)

    def test_fast_lane_failure_still_fails_the_pass_closed(self):
        self._second_unknown_note()
        with patch('zcashrpc.wallet_recovery.run_recovery_command',
                   side_effect=subprocess.CalledProcessError(1, 'wallet-recover')) as command, \
                self.assertRaises(subprocess.CalledProcessError):
            recover(self.wallet, **self.config, now=0)
        self.assertEqual(command.call_count, 1)

    def test_pre_slow_lane_sidecar_is_resumed(self):
        # A sidecar written by the old terminal policy (attempts=3) is read
        # without error and retried on the slow lane.
        self._spend_fast_lane()
        with sqlite3.connect(self.state) as state:
            state.execute('UPDATE recovery SET next_at=900')
        with patch('zcashrpc.wallet_recovery.run_recovery_command', return_value=b'unavailable\n') as command:
            self.assertEqual(recover(self.wallet, **self.config, now=900), 1)
        self.assertEqual(command.call_count, 1)

    def test_command_failure_prevents_successful_audit(self):
        env = dict(WALLET_DB=self.wallet, WALLET_RECOVERY_BINARY='wallet-recover',
                   WALLET_RECOVERY_SERVER=self.config['server'], WALLET_RECOVERY_NETWORK='main',
                   WALLET_RECOVERY_STATE=self.state)
        with patch.dict(os.environ, env), patch('zcashrpc.wallet_recovery.run_recovery_command', side_effect=subprocess.CalledProcessError(1, 'wallet-recover')):
            self.assertEqual(main(), 1)

    def test_wallet_cannot_be_retry_state(self):
        self.config['state_path'] = self.wallet
        with self.assertRaises(ValueError):
            recover(self.wallet, **self.config)

    def test_wallet_recovery_requires_private_database_directory_and_files(self):
        Path(self.wallet).chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'private regular files'):
            recover(self.wallet, **self.config)
        Path(self.wallet).chmod(0o600)
        Path(self.tmp.name).chmod(0o755)
        with self.assertRaisesRegex(ValueError, 'directory must be owned and private'):
            recover(self.wallet, **self.config)

    def test_wallet_recovery_rejects_replaceable_path_ancestor(self):
        writable_parent = Path(self.tmp.name) / 'writable-parent'
        writable_parent.mkdir(mode=0o700)
        writable_parent.chmod(0o777)
        private_child = writable_parent / 'wallets'
        private_child.mkdir(mode=0o700)
        wallet = private_child / 'wallet.sqlite'
        wallet.write_bytes(Path(self.wallet).read_bytes())
        wallet.chmod(0o600)
        config = {**self.config, 'state_path': str(Path(self.tmp.name) / 'other-state')}
        with self.assertRaisesRegex(ValueError, 'wallet path contains a directory writable'):
            recover(str(wallet), **config)

    def test_genuine_no_memo_never_requests_recovery(self):
        with sqlite3.connect(self.wallet) as db:
            db.execute("UPDATE transactions SET raw=x'01'")
            db.execute("UPDATE orchard_received_notes SET memo=x'f6'")
        with patch('zcashrpc.wallet_recovery.run_recovery_command') as command:
            self.assertEqual(recover(self.wallet, **self.config, now=0), 0)
            command.assert_not_called()

    def test_batch_bound_and_fairness_survive_reopen(self):
        with sqlite3.connect(self.wallet) as db:
            for i in range(2, 8):
                db.execute('INSERT INTO transactions VALUES(?,?,NULL,100)', (i, bytes([i])*32))
                db.execute('INSERT INTO orchard_received_notes VALUES(?,1,NULL)', (i,))
        with patch('zcashrpc.wallet_recovery.run_recovery_command', return_value=b'unavailable\n') as command:
            self.assertEqual(recover(self.wallet, **self.config, now=0), 5)
            self.assertEqual(recover(self.wallet, **self.config, now=0), 2)
            self.assertEqual(recover(self.wallet, **self.config, now=1), 0)
            self.assertEqual(command.call_count, 7)

    def test_hardlink_alias_and_wallet_companions_are_never_written(self):
        original = Path(self.wallet).read_bytes()
        alias = Path(self.tmp.name) / 'hardlink'
        os.link(self.wallet, alias)
        for path in (str(alias), self.wallet + '-wal', self.wallet + '-shm'):
            self.config['state_path'] = path
            with self.assertRaises(ValueError):
                recover(self.wallet, **self.config)
            self.assertEqual(Path(self.wallet).read_bytes(), original)
        alias.unlink()
        companion = Path(self.wallet + '-wal')
        companion.write_bytes(b'wallet companion sentinel')
        os.link(companion, alias)
        self.config['state_path'] = str(alias)
        with self.assertRaises(ValueError):
            recover(self.wallet, **self.config)
        self.assertEqual(companion.read_bytes(), b'wallet companion sentinel')
        self.assertEqual(Path(self.wallet).read_bytes(), original)

    def test_existing_unowned_schema_and_symlinks_are_not_adopted(self):
        with sqlite3.connect(self.state) as state:
            state.execute('CREATE TABLE unrelated(value TEXT)')
        os.chmod(self.state, 0o600)
        before = Path(self.state).read_bytes()
        with self.assertRaises(ValueError):
            recover(self.wallet, **self.config)
        self.assertEqual(Path(self.state).read_bytes(), before)
        Path(self.state).unlink()
        Path(self.state).symlink_to(self.wallet)
        with self.assertRaises(OSError):
            recover(self.wallet, **self.config)

    def test_nonprivate_directory_or_file_rejected(self):
        os.chmod(self.tmp.name, 0o755)
        with self.assertRaises(ValueError):
            recover(self.wallet, **self.config)
        os.chmod(self.tmp.name, 0o700)
        with patch('zcashrpc.wallet_recovery.run_recovery_command', return_value=b'unavailable\n'):
            recover(self.wallet, **self.config)
        os.chmod(self.state, 0o644)
        before = Path(self.state).read_bytes()
        with self.assertRaises(ValueError):
            recover(self.wallet, **self.config)
        self.assertEqual(Path(self.state).read_bytes(), before)

    def test_replacement_during_open_is_detected_without_wallet_write(self):
        from zcashrpc import wallet_recovery as recovery
        before = Path(self.wallet).read_bytes()
        real_connect = sqlite3.connect

        def replace(location, **kwargs):
            if '?mode=rw' in location:
                Path(self.state).unlink()
                os.symlink(self.wallet, self.state)
            return real_connect(location, **kwargs)

        with patch.object(recovery.sqlite3, 'connect', side_effect=replace), self.assertRaises(ValueError):
            recover(self.wallet, **self.config)
        self.assertEqual(Path(self.wallet).read_bytes(), before)

    def test_large_retained_set_exhausted_first_durable_checkpoint(self):
        from zcashrpc.wallet_recovery import ScanBudgetExceeded
        with patch('zcashrpc.wallet_recovery.run_recovery_command', return_value=b'unavailable\n'):
            recover(self.wallet, **self.config, now=0)
        with sqlite3.connect(self.wallet) as wallet:
            wallet.executemany('INSERT INTO transactions VALUES(?,?,NULL,100)',
                               ((i, i.to_bytes(32, 'little')) for i in range(2, 1030)))
            wallet.executemany('INSERT INTO orchard_received_notes VALUES(?,1,NULL)',
                               ((i,) for i in range(2, 1030)))
        with sqlite3.connect(self.state) as state:
            # Spent fast lanes waiting out a slow-lane cooldown.
            state.execute('UPDATE recovery SET attempts=3,next_at=86400')
            state.executemany('INSERT OR IGNORE INTO recovery VALUES(?,3,86400)',
                              ((i.to_bytes(32, 'little'),) for i in range(1, 1025)))
            # Large stale history is never enumerated by recovery.
            state.executemany('INSERT OR IGNORE INTO recovery VALUES(?,0,0)',
                              ((i.to_bytes(32, 'little'),) for i in range(10000, 30000)))
        with patch('zcashrpc.wallet_recovery.run_recovery_command', return_value=b'unavailable\n') as command, \
                patch('zcashrpc.wallet_recovery.time.monotonic', return_value=0):
            for expected in (256, 512, 768, 1024):
                with self.assertRaises(ScanBudgetExceeded):
                    recover(self.wallet, **self.config, now=300)
                with sqlite3.connect(self.state) as state:
                    self.assertEqual(state.execute('SELECT cursor FROM checkpoint').fetchone()[0], expected)
            command.assert_not_called()
            self.assertEqual(recover(self.wallet, **self.config, now=300), 5)
            self.assertEqual(command.call_count, 5)
            self.assertEqual(bytes.fromhex(command.call_args.args[0][-3])[::-1], (1029).to_bytes(32, 'little'))

    def test_scan_opcode_and_schema_budgets_fail_closed(self):
        # A large schema is rejected during bounded enumeration, before state write.
        with sqlite3.connect(self.wallet) as wallet:
            for i in range(260):
                wallet.execute(f'CREATE TABLE extra_{i}(v)')
        with patch.dict(os.environ, {'WALLET_DB': self.wallet}):
            self.assertEqual(main(), 1)
        self.assertFalse(Path(self.state).exists())

    def test_real_command_output_cap_timeout_failure_and_protocol(self):
        import sys
        from zcashrpc.wallet_recovery import run_recovery_command
        with self.assertRaises(ValueError):
            run_recovery_command([sys.executable, '-c', 'import os; os.write(2,b"x"*1000000)'], 2)
        with self.assertRaises(subprocess.TimeoutExpired):
            run_recovery_command([sys.executable, '-c', 'import time; time.sleep(30)'], .05)
        with self.assertRaises(subprocess.CalledProcessError):
            run_recovery_command([sys.executable, '-c', 'raise SystemExit(7)'], 2)
        self.assertEqual(run_recovery_command([sys.executable, '-c', 'print("unavailable")'], 2), b'unavailable\n')

    def test_sql_work_cap_fails_closed(self):
        with sqlite3.connect(self.wallet) as wallet:
            wallet.executemany('INSERT INTO orchard_received_notes VALUES(1,1,NULL)', (() for _ in range(3000)))
        with patch('zcashrpc.wallet_hydration.SQL_STEPS', 0), patch.dict(os.environ, {'WALLET_DB': self.wallet}):
            self.assertEqual(main(), 1)

    def test_elapsed_scan_deadline_fails_audit_without_success(self):
        clock = iter([0, 0])

        def now():
            return next(clock, 30)

        env = dict(WALLET_DB=self.wallet, WALLET_RECOVERY_BINARY='wallet-recover',
                   WALLET_RECOVERY_SERVER=self.config['server'], WALLET_RECOVERY_NETWORK='main',
                   WALLET_RECOVERY_STATE=self.state)
        with patch.dict(os.environ, env), patch('zcashrpc.wallet_recovery.time.monotonic', side_effect=now):
            self.assertEqual(main(), 1)

    def _cursor(self):
        with sqlite3.connect(self.state) as state:
            return state.execute('SELECT cursor FROM checkpoint').fetchone()[0]

    def test_long_hydrated_history_is_admitted_every_cycle(self):
        """Preflight -> credit_creators gate -> credit_pages_unified gate, repeated.

        257+ fully hydrated transactions used to make each command gate restart
        the traversal the preflight had just finished and reset, so it hit the
        row budget and refused credit admission on every cycle, forever.
        """
        from zcashrpc.wallet_hydration import verify_wallet
        with sqlite3.connect(self.wallet) as wallet:
            wallet.executemany('INSERT INTO transactions VALUES(?,?,x\'01\',100)',
                               ((i, i.to_bytes(32, 'little')) for i in range(2, 302)))
            wallet.executemany("INSERT INTO orchard_received_notes VALUES(?,1,x'f6')",
                               ((i,) for i in range(2, 302)))
        env = dict(WALLET_DB=self.wallet, WALLET_RECOVERY_BINARY='wallet-recover',
                   WALLET_RECOVERY_SERVER=self.config['server'], WALLET_RECOVERY_NETWORK='main',
                   WALLET_RECOVERY_STATE=self.state)
        with patch.dict(os.environ, env), \
                patch('zcashrpc.wallet_recovery.run_recovery_command', return_value=b'unavailable\n') as command:
            for _cycle in range(4):
                err = io.StringIO()
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(), 0)
                # The genuinely unknown note stays counted, not silently admitted.
                self.assertIn('credit-loop: 1 positive', err.getvalue())
                cursor = self._cursor()
                # Both credit commands' admission gates: audit only, never a
                # recovery restart, so the preflight's checkpoint is untouched.
                self.assertEqual(verify_wallet(self.wallet), 1)
                self.assertEqual(verify_wallet(self.wallet), 1)
                self.assertEqual(self._cursor(), cursor)
            # Recovery still made bounded progress and reached the unknown note.
            self.assertGreaterEqual(command.call_count, 1)

    def test_preflight_reports_page_progress_without_claiming_full_verification(self):
        with sqlite3.connect(self.wallet) as db:
            db.execute("UPDATE transactions SET raw=x'01'")
            db.execute("UPDATE orchard_received_notes SET memo=x'f6'")
            db.execute("INSERT INTO transactions VALUES(2,?,x'01',100)", (bytes([2]) * 32,))
            db.execute("INSERT INTO orchard_received_notes VALUES(2,1,x'f6')")
        env = dict(WALLET_DB=self.wallet, WALLET_RECOVERY_BINARY='wallet-recover',
                   WALLET_RECOVERY_SERVER=self.config['server'], WALLET_RECOVERY_NETWORK='main',
                   WALLET_RECOVERY_STATE=self.state)
        with patch.dict(os.environ, env), patch('zcashrpc.wallet_recovery.SCAN_ROWS', 1), \
                patch('zcashrpc.wallet_recovery.run_recovery_command') as command:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(main(), 0)
            self.assertIn('checkpoint retained', err.getvalue())
            self.assertNotIn('full transaction hydration verified', out.getvalue())
            self.assertEqual(self._cursor(), 1)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(), 0)
            self.assertIn('full transaction hydration verified', out.getvalue())
            command.assert_not_called()

    def test_small_row_cap_commits_checkpoint_before_refusal(self):
        from zcashrpc.wallet_recovery import ScanBudgetExceeded
        with sqlite3.connect(self.wallet) as wallet:
            wallet.execute('INSERT INTO transactions VALUES(2,?,NULL,100)', (bytes([2])*32,))
            wallet.execute('INSERT INTO orchard_received_notes VALUES(2,1,NULL)')
        with patch('zcashrpc.wallet_recovery.SCAN_ROWS', 1), patch('zcashrpc.wallet_recovery.run_recovery_command', return_value=b'unavailable\n') as command:
            with self.assertRaises(ScanBudgetExceeded):
                recover(self.wallet, **self.config, now=0)
            with sqlite3.connect(self.state) as state:
                self.assertEqual(state.execute('SELECT cursor FROM checkpoint').fetchone()[0], 1)
            self.assertEqual(recover(self.wallet, **self.config, now=0), 1)
            self.assertEqual(command.call_count, 2)


class UnknownNoteCandidateTests(unittest.TestCase):
    """free2z/zuu#1777: candidates come from the unknown-note predicate.

    Recovery used to visit every wallet transaction in Python, 256 per cycle,
    so on a ~110k-transaction wallet a newly unknown note waited ~430 cycles
    (~36 h) for its first lookup. It now pages through the history inside
    SQLite, through the wallet's own received-note transaction index, and only
    transactions holding an unknown positive note reach the retry scheduler.
    """
    HISTORY = 110_000
    SCHEMA = Path(__file__).with_name('testdata') / 'wallet-schema.sql'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.wallet = str(Path(self.tmp.name) / 'wallet.sqlite')
        self.config = dict(binary='wallet-recover', server='https://provider.invalid', network='main',
                           state_path=str(Path(self.tmp.name) / 'recovery'))
        with contextlib.closing(sqlite3.connect(self.wallet)) as db, db:
            # The real librustzcash wallet DDL, with its own indexes only.
            db.executescript(self.SCHEMA.read_text())
        Path(self.wallet).chmod(0o600)

    def _add(self, first, count, *, raw=b'\x01', memo=b'\xf6' + bytes(511), pool='orchard'):
        with contextlib.closing(sqlite3.connect(self.wallet)) as db, db:
            db.executemany('INSERT INTO transactions(id_tx,txid,mined_height,min_observed_height,raw) '
                           'VALUES(?,?,?,?,?)',
                           ((i, i.to_bytes(32, 'little'), 100 + i, 100 + i, raw)
                            for i in range(first, first + count)))
            if pool == 'orchard':
                db.executemany('INSERT INTO orchard_received_notes(transaction_id,action_index,account_id,'
                               "diversifier,value,rho,rseed,is_change,memo) VALUES(?,0,1,x'00',?,x'00',x'00',0,?)",
                               ((i, 1000 + i, memo) for i in range(first, first + count)))
            else:
                db.executemany('INSERT INTO sapling_received_notes(transaction_id,output_index,account_id,'
                               "diversifier,value,rcm,is_change,memo) VALUES(?,0,1,x'00',?,x'00',0,?)",
                               ((i, 1000 + i, memo) for i in range(first, first + count)))

    def _looked_up(self, command):
        return [int.from_bytes(bytes.fromhex(call.args[0][call.args[0].index('--txid') + 1])[::-1], 'little')
                for call in command.call_args_list]

    def test_new_unknown_note_in_large_wallet_is_looked_up_within_one_cycle(self):
        self._add(1, self.HISTORY // 2)
        self._add(self.HISTORY // 2 + 1, self.HISTORY // 2, pool='sapling')
        with patch('zcashrpc.wallet_recovery.run_recovery_command', return_value=b'unavailable\n') as command:
            # Steady state: the whole hydrated history is covered in one pass.
            self.assertEqual(recover(self.wallet, **self.config, now=0), 0)
            command.assert_not_called()
            # A memo becomes unknown deep in old history, and a new payment
            # arrives with unknown full data at the tip.
            with contextlib.closing(sqlite3.connect(self.wallet)) as db, db:
                db.execute('UPDATE orchard_received_notes SET memo=NULL WHERE transaction_id=?', (40_000,))
            self._add(self.HISTORY + 1, 1, raw=None, memo=None, pool='sapling')
            self.assertEqual(recover(self.wallet, **self.config, now=1), 2)
        self.assertEqual(self._looked_up(command), [40_000, self.HISTORY + 1])

    def test_candidate_query_uses_existing_wallet_transaction_index(self):
        from zcashrpc.wallet_hydration import received_pools
        from zcashrpc.wallet_recovery import _candidate_sql
        with contextlib.closing(sqlite3.connect(self.wallet)) as db:
            pools = received_pools(db)
            self.assertEqual(pools, {f'{pool}_received_notes' for pool in ('sapling', 'orchard', 'ironwood')})
            plan = [row[-1] for row in db.execute('EXPLAIN QUERY PLAN ' + _candidate_sql(pools), (0, 1))]
        # A rowid range over transactions, then one index probe per pool on
        # transaction_id (idx_<pool>_received_notes_tx, or the equivalent
        # UNIQUE(transaction_id, ...) autoindex); never a scan of a note table.
        self.assertTrue(any(re.fullmatch(r'SEARCH (TABLE )?t USING INTEGER PRIMARY KEY .*', step)
                            for step in plan), plan)
        probes = [step for step in plan
                  if re.fullmatch(r'SEARCH (TABLE )?n USING (COVERING )?INDEX \S+ \(transaction_id=\?\)', step)]
        self.assertEqual(len(probes), 3, plan)
        self.assertFalse([step for step in plan if step.startswith('SCAN')], plan)

    def test_pages_and_row_budget_find_each_candidate_exactly_once(self):
        from zcashrpc import wallet_recovery
        from zcashrpc.wallet_recovery import ScanBudgetExceeded
        unknown = (3, 4, 7, 10)
        for i in range(1, 11):
            self._add(i, 1, memo=None if i in unknown else b'\xf6')
        for page in (1, 2, 3, 4, 9, 10, 11):
            with self.subTest(page=page), patch.object(wallet_recovery, 'SCAN_PAGE_ROWS', page), \
                    patch('zcashrpc.wallet_recovery.run_recovery_command',
                          return_value=b'unavailable\n') as command:
                Path(self.config['state_path']).unlink(missing_ok=True)
                self.assertEqual(recover(self.wallet, **self.config, now=0), 4)
                self.assertEqual(self._looked_up(command), list(unknown))
        # The row budget stops a pass at a page boundary with its checkpoint;
        # the next passes resume there and the traversal then restarts.
        Path(self.config['state_path']).unlink()
        with patch.object(wallet_recovery, 'SCAN_PAGE_ROWS', 3), patch.object(wallet_recovery, 'SCAN_ROWS', 4), \
                patch('zcashrpc.wallet_recovery.run_recovery_command', return_value=b'unavailable\n') as command:
            for cursor in (4, 8):
                with self.assertRaises(ScanBudgetExceeded):
                    recover(self.wallet, **self.config, now=0)
                with sqlite3.connect(self.config['state_path']) as state:
                    self.assertEqual(state.execute('SELECT cursor FROM checkpoint').fetchone()[0], cursor)
            self.assertEqual(recover(self.wallet, **self.config, now=0), 1)
            self.assertEqual(self._looked_up(command), list(unknown))
            with sqlite3.connect(self.config['state_path']) as state:
                self.assertEqual(state.execute('SELECT cursor FROM checkpoint').fetchone()[0], 0)

    def test_page_sql_budget_still_fails_closed(self):
        self._add(1, 5000)
        with patch('zcashrpc.wallet_hydration.SQL_STEPS', 1000), \
                patch('zcashrpc.wallet_recovery.run_recovery_command') as command, \
                self.assertRaises(sqlite3.OperationalError):
            recover(self.wallet, **self.config, now=0)
        command.assert_not_called()

    def _cursor(self):
        with sqlite3.connect(self.config['state_path']) as state:
            return state.execute('SELECT cursor FROM checkpoint').fetchone()[0]

    def test_deadline_between_pages_is_bounded_progress_and_resumes(self):
        # A cold cache can spend the pass deadline mid-history. Once a page's
        # checkpoint is committed that is progress (free2z/zuu#1765), so
        # verified payments keep crediting; the next pass resumes there.
        from zcashrpc import wallet_recovery
        from zcashrpc.wallet_recovery import ScanBudgetExceeded
        for i in range(1, 11):
            self._add(i, 1, memo=None if i == 8 else b'\xf6')
        pages = []

        def bounded_sql(conn, deadline):
            return lambda page_deadline: pages.append(page_deadline)

        def monotonic():
            # Two pages run at t=0; the third would start with less than a
            # full PAGE_SECONDS left before the 20 s pass deadline.
            return 0 if len(pages) < 2 else wallet_recovery.COMMAND_SECONDS - 1

        with patch.object(wallet_recovery, 'SCAN_PAGE_ROWS', 3), \
                patch.object(wallet_recovery, 'bounded_sql', bounded_sql), \
                patch.object(wallet_recovery.time, 'monotonic', monotonic), \
                patch('zcashrpc.wallet_recovery.run_recovery_command',
                      return_value=b'unavailable\n') as command, \
                self.assertRaisesRegex(ScanBudgetExceeded, 'checkpoint retained'):
            recover(self.wallet, **self.config, now=0)
        command.assert_not_called()
        self.assertEqual(len(pages), 2)
        self.assertEqual(self._cursor(), 6)
        with patch.object(wallet_recovery, 'SCAN_PAGE_ROWS', 3), \
                patch('zcashrpc.wallet_recovery.run_recovery_command',
                      return_value=b'unavailable\n') as command:
            self.assertEqual(recover(self.wallet, **self.config, now=0), 1)
        self.assertEqual(self._looked_up(command), [8])
        self.assertEqual(self._cursor(), 0)
        # Through the preflight the same stop credits normally (exit 0).
        Path(self.config['state_path']).unlink()
        pages.clear()
        env = dict(WALLET_DB=self.wallet, WALLET_RECOVERY_BINARY='wallet-recover',
                   WALLET_RECOVERY_SERVER=self.config['server'], WALLET_RECOVERY_NETWORK='main',
                   WALLET_RECOVERY_STATE=self.config['state_path'])
        err = io.StringIO()
        with patch.dict(os.environ, env), patch.object(wallet_recovery, 'SCAN_PAGE_ROWS', 3), \
                patch.object(wallet_recovery, 'bounded_sql', bounded_sql), \
                patch.object(wallet_recovery.time, 'monotonic', monotonic), \
                patch('zcashrpc.wallet_recovery.run_recovery_command', return_value=b'unavailable\n'), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(), 0)
        self.assertIn('checkpoint retained', err.getvalue())
        self.assertEqual(self._cursor(), 6)

    def test_page_exceeding_its_own_budget_after_progress_fails_closed(self):
        # A later page always starts with its full PAGE_SECONDS, so one that
        # still cannot finish is pathological: fail closed, keep the
        # checkpoint of the pages before it.
        from zcashrpc import wallet_hydration, wallet_recovery
        self._add(1, 3 * wallet_recovery.SCAN_PAGE_ROWS)
        real_bounded_sql = wallet_hydration.bounded_sql
        clock = [0]
        renewals = []

        def bounded_sql(conn, deadline):
            renew = real_bounded_sql(conn, deadline)

            def slow_second_page(page_deadline):
                renew(page_deadline)
                renewals.append(page_deadline)
                if len(renewals) == 2:
                    clock[0] += wallet_hydration.PAGE_SECONDS + 1  # stall inside page 2
            return slow_second_page

        with patch.object(wallet_recovery, 'bounded_sql', bounded_sql), \
                patch.object(wallet_recovery.time, 'monotonic', lambda: clock[0]), \
                patch('zcashrpc.wallet_recovery.run_recovery_command') as command, \
                self.assertRaisesRegex(sqlite3.OperationalError, 'interrupt'):
            recover(self.wallet, **self.config, now=0)
        command.assert_not_called()
        self.assertEqual(len(renewals), 2)
        self.assertEqual(self._cursor(), wallet_recovery.SCAN_PAGE_ROWS)
