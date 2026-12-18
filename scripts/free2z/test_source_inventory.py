import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('inventory', HERE / 'source-inventory.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
SCOPE = json.loads((HERE / 'source-inventory-scope.json').read_text())


class InventoryTest(unittest.TestCase):
    def test_classifications_and_scope(self):
        for path, kind in [
            ('py/free2z/dj/apps/ledger/models/entry.py', 'django-python'),
            ('py/free2z/dj/apps/ledger/templates/a.html', 'django-template'),
            ('ts/svelte/free2z/src/routes/new/+page.svelte', 'svelte-route-source'),
            ('ts/svelte/free2z/src/lib/components/New.svelte', 'svelte-source'),
            ('ts/react/free2z/src/New.tsx', 'classic-react-source'),
            ('docs/about-free2z/new.md', 'public-documentation'),
        ]:
            self.assertEqual(module.classify(path, SCOPE)[0]['kind'], kind)
        self.assertEqual(module.classify('ts/svelte/free2z/src/New.test.ts', SCOPE)[1], 'tests-or-migrations')
        self.assertEqual(
            module.classify('ts/svelte/free2z/src/lib/assets/video-effects/selfie_segmenter.tflite', SCOPE)[1],
            'non-inventory-asset',
        )
        with self.assertRaises(ValueError):
            module.classify('ts/react/free2z/src/unknown.xyz', SCOPE)
        with self.assertRaises(ValueError):
            module.validate_scope({'version': 1})
        with self.assertRaises(ValueError):
            module.validate_triage({'owner': '', 'disposition': 'reviewed', 'evidence': 'unreviewed-source', 'issue': ''})
        with self.assertRaises(ValueError):
            module.validate_triage({'owner': 'free2z', 'disposition': 'accepted-downstream', 'evidence': 'source-only', 'issue': ''})

    def test_triage_and_facts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = 'py/free2z/dj/apps/ledger/urls.py'
            target = root / path
            target.parent.mkdir(parents=True)
            target.write_text('path("x", view)\nclass Entry(models.Model): pass\n')
            first, stale = module.inventory(root, [path], SCOPE, {})
            row = first['rows'][0]
            self.assertEqual(stale, [])
            self.assertEqual(len(row['facts']), 2)
            self.assertEqual(row['triage'], module.DEFAULT_TRIAGE)
            self.assertEqual(first['census'], {'django-python': 1})
            triage = {'owner': 'ledger-team', 'disposition': 'reviewed', 'evidence': 'source-only', 'issue': ''}
            reviewed = module.load_ledger({'version': 1, 'reviewed': {path: {'sha256': row['sha256'], 'kind': row['kind'], 'subsystem': row['subsystem'], 'triage': triage}}})
            self.assertEqual(module.inventory(root, [path], SCOPE, reviewed)[0]['rows'][0]['triage'], triage)
            # A changed source makes the record stale and the file unreviewed.
            target.write_text('path("y", view)\n')
            doc, stale = module.inventory(root, [path], SCOPE, reviewed)
            self.assertEqual(doc['rows'][0]['triage'], module.DEFAULT_TRIAGE)
            self.assertEqual([p for p, _ in stale], [path])
            # So does a reclassification or removal of the file.
            moved = dict(reviewed[path], subsystem='other')
            self.assertEqual(len(module.inventory(root, [path], SCOPE, {path: moved})[1]), 1)
            self.assertEqual(module.inventory(root, [], SCOPE, reviewed)[1][0][0], path)
            for bad in (
                {'version': 2, 'reviewed': {}},
                {'version': 1, 'reviewed': {path: {'sha256': 'x' * 64, 'kind': 'django-python', 'subsystem': 'ledger', 'triage': triage}}},
                {'version': 1, 'reviewed': {path: {'sha256': '0' * 64, 'kind': 'django-python', 'subsystem': 'ledger', 'triage': {**triage, 'owner': 'another/team'}}}},
                {'version': 1, 'reviewed': {path: {'sha256': '0' * 64, 'kind': 'django-python', 'subsystem': 'ledger', 'triage': module.DEFAULT_TRIAGE}}},
                {'version': 1, 'reviewed': {path: {'sha256': '0' * 64, 'kind': 'django-python', 'triage': triage}}},
            ):
                with self.assertRaises(ValueError):
                    module.load_ledger(bad)
            target.unlink()
            target.symlink_to('/etc/passwd')
            with self.assertRaises(ValueError):
                module.inventory(root, [path], SCOPE, {})

    def test_owned_paths_cannot_escape_the_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp)
            root = sandbox / 'repo'
            secret = sandbox / 'inventory-secret.py'
            secret.write_text('SECRET = "do-not-inventory"\n')
            escaped = 'py/free2z/dj/' + ('../' * 4) + secret.name
            with self.assertRaisesRegex(ValueError, 'escapes repository'):
                module.inventory(root, [escaped], SCOPE, {})
            self.assertEqual(secret.read_text(), 'SECRET = "do-not-inventory"\n')
            with self.assertRaisesRegex(ValueError, 'escapes repository'):
                module.inventory(root, [str(secret)], SCOPE, {})

    def test_command_never_churns_on_ordinary_changes_and_guards_triage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / 'scripts/free2z'
            scripts.mkdir(parents=True)
            output = root / 'docs/free2z/modernization'
            output.mkdir(parents=True)
            for name in ('source-inventory.py', 'source-inventory-scope.json'):
                shutil.copy(HERE / name, scripts / name)
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            target = root / 'ts/svelte/free2z/src/routes/+page.svelte'
            target.parent.mkdir(parents=True)
            target.write_text('one')
            ledger = output / 'source-triage.json'

            def run(*args):
                return subprocess.run([sys.executable, str(scripts / 'source-inventory.py'), *args], cwd=root, capture_output=True, text=True)

            self.assertNotEqual(run().returncode, 0)  # the ledger is required
            self.assertEqual(run('--write').returncode, 0)
            empty = ledger.read_text()
            self.assertEqual(json.loads(empty), {'version': 1, 'reviewed': {}})
            self.assertEqual(run().returncode, 0)
            # Ordinary additions and edits need no committed change at all, so
            # concurrent pull requests cannot conflict on (or stale) a census.
            target.write_text('two')
            (target.parent / '+layout.svelte').write_text('new')
            result = run()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('svelte-route-source=2', result.stdout)
            self.assertEqual(run('--write').returncode, 0)
            self.assertEqual(ledger.read_text(), empty)
            emitted = json.loads(run('--emit', '-').stdout)
            self.assertEqual(emitted['census'], {'svelte-route-source': 2})
            self.assertEqual([r['path'] for r in emitted['rows']], ['ts/svelte/free2z/src/routes/+layout.svelte', 'ts/svelte/free2z/src/routes/+page.svelte'])
            # Recording triage pins it to the current content.
            rel = 'ts/svelte/free2z/src/routes/+page.svelte'
            self.assertNotEqual(run('--set', rel, '--owner', 'web', '--disposition', 'reviewed', '--evidence', 'unreviewed-source').returncode, 0)
            self.assertNotEqual(run('--set', 'ts/svelte/free2z/src/routes/missing.svelte', '--owner', 'web', '--disposition', 'reviewed', '--evidence', 'source-only').returncode, 0)
            self.assertEqual(run('--set', rel, '--owner', 'web', '--disposition', 'reviewed', '--evidence', 'source-only').returncode, 0)
            record = json.loads(ledger.read_text())['reviewed'][rel]
            self.assertEqual(record['triage']['disposition'], 'reviewed')
            self.assertEqual(run().returncode, 0)
            self.assertEqual(json.loads(run('--emit', '-').stdout)['rows'][1]['triage']['owner'], 'web')
            # Editing a reviewed file fails until it is re-reviewed or reset.
            target.write_text('three')
            result = run()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(rel, result.stderr)
            self.assertIn('--write', result.stderr)
            # Reporting never turns a stale ledger into success.
            result = run('--emit', '-')
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)['rows'][1]['triage'], module.DEFAULT_TRIAGE)
            self.assertNotEqual(run('--emit', '-', '--write').returncode, 0)
            self.assertNotEqual(run('--emit', str(ledger)).returncode, 0)
            self.assertNotEqual(run('--emit', str(output / 'source-inventory.json')).returncode, 0)
            self.assertFalse((output / 'source-inventory.json').exists())
            # Recording another file leaves the stale record (and the failure) alone.
            other = 'ts/svelte/free2z/src/routes/+layout.svelte'
            self.assertEqual(run('--set', other, '--owner', 'web', '--disposition', 'reviewed', '--evidence', 'runtime').returncode, 0)
            self.assertEqual(sorted(json.loads(ledger.read_text())['reviewed']), [other, rel])
            self.assertNotEqual(run().returncode, 0)
            # The default triage clears a record.
            self.assertEqual(run('--set', other, '--owner', 'free2z', '--disposition', 'work-remaining', '--evidence', 'unreviewed-source').returncode, 0)
            self.assertEqual(list(json.loads(ledger.read_text())['reviewed']), [rel])
            result = run('--write')
            self.assertIn('reset to unreviewed: ' + rel, result.stdout)
            self.assertEqual(ledger.read_text(), empty)
            self.assertEqual(run().returncode, 0)
            # Hand edits must be canonical and valid.
            ledger.write_text(json.dumps({'version': 1, 'reviewed': {}}))
            self.assertNotEqual(run().returncode, 0)
            ledger.write_text(json.dumps({'version': 1, 'reviewed': {rel: {**record, 'triage': {**record['triage'], 'evidence': 'fabricated'}}}}))
            self.assertNotEqual(run('--write').returncode, 0)
            ledger.write_text(empty)
            # The former committed census cannot silently return.
            (output / 'source-inventory.json').write_text('{}')
            self.assertNotEqual(run().returncode, 0)
            (output / 'source-inventory.json').unlink()
            self.assertEqual(run().returncode, 0)
            (scripts / 'source-inventory-scope.json').write_text('{}')
            self.assertNotEqual(run().returncode, 0)


if __name__ == '__main__':
    unittest.main()
