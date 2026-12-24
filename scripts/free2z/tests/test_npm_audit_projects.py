"""Check npm-only audit routing without network access or installed packages."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]


class NpmAuditProjects(unittest.TestCase):
    def test_each_registered_project_is_scanned_without_pip(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            helpers = root / 'scripts/free2z'
            helpers.mkdir(parents=True)
            for name in ('run-dependency-audits.sh', 'check-dependency-audit.py'):
                shutil.copyfile(ROOT / 'scripts/free2z' / name, helpers / name)
            (root / '.github').mkdir()
            shutil.copyfile(ROOT / '.github/dependency-audit-baseline.json', root / '.github/dependency-audit-baseline.json')
            fakebin = root / 'bin'
            fakebin.mkdir()
            npm = fakebin / 'npm'
            report = json.dumps({'auditReportVersion': 2, 'vulnerabilities': {}, 'metadata': {'vulnerabilities': {'total': 0}}})
            npm.write_text('#!/bin/sh\npwd > "$SCANNED_PROJECT"\nprintf \'%s\\n\' \'%s\'\n' % ('%s', report))
            npm.chmod(0o755)
            for project in ('ts/svelte/free2z', 'ts/react/free2z', 'docs/about-free2z', 'docs/free2z/website'):
                with self.subTest(project=project):
                    (root / project).mkdir(parents=True)
                    record = root / 'scanned.txt'
                    env = {**os.environ, 'PATH': str(fakebin) + os.pathsep + os.environ['PATH'], 'PYTHON': sys.executable,
                           'NPM_AUDIT_PROJECT': project, 'DEPENDENCY_AUDIT_NPM_ONLY': '1', 'SCANNED_PROJECT': str(record)}
                    run = subprocess.run(['bash', str(helpers / 'run-dependency-audits.sh')], env=env, capture_output=True, text=True)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertEqual(Path(record.read_text().strip()).resolve(), (root / project).resolve())
                    self.assertNotIn('pip audit', run.stdout + run.stderr)
            env['NPM_AUDIT_PROJECT'] = '../unregistered'
            run = subprocess.run(['bash', str(helpers / 'run-dependency-audits.sh')], env=env, capture_output=True, text=True)
            self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
            self.assertIn('unregistered application npm project', run.stderr)

    def test_project_field_does_not_cross_npm_projects(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            helpers = root / 'scripts/free2z'
            helpers.mkdir(parents=True)
            for name in ('run-dependency-audits.sh', 'check-dependency-audit.py'):
                shutil.copyfile(ROOT / 'scripts/free2z' / name, helpers / name)
            github = root / '.github'
            github.mkdir()
            (github / 'dependency-audit-baseline.json').write_text(json.dumps({
                'schema_version': 1,
                'findings': [{
                    'ecosystem': 'npm',
                    'project': 'docs/about-free2z',
                    'package': 'scoped-package',
                    'advisory': 'GHSA-1111-2222-3333',
                    'rationale': 'Project scope fixture.',
                    'reachability': 'fixture only',
                    'follow_up': 'Remove with the fixture.',
                    'expires': '2099-01-01',
                }],
            }))
            report = json.dumps({
                'vulnerabilities': {
                    'scoped-package': {
                        'via': [{
                            'name': 'scoped-package',
                            'url': 'https://github.com/advisories/GHSA-1111-2222-3333',
                        }],
                    },
                },
            })
            fakebin = root / 'bin'
            fakebin.mkdir()
            npm = fakebin / 'npm'
            npm.write_text("#!/bin/sh\ncat <<'JSON'\n%s\nJSON\nexit 1\n" % report)
            npm.chmod(0o755)
            for project in ('docs/about-free2z', 'ts/svelte/free2z', 'ts/react/free2z'):
                (root / project).mkdir(parents=True)
            env = {
                **os.environ,
                'PATH': str(fakebin) + os.pathsep + os.environ['PATH'],
                'PYTHON': sys.executable,
                'DEPENDENCY_AUDIT_NPM_ONLY': '1',
                'DEPENDENCY_AUDIT_ATTEMPTS': '1',
            }
            accepted = subprocess.run(
                ['bash', str(helpers / 'run-dependency-audits.sh')],
                env={**env, 'NPM_AUDIT_PROJECT': 'docs/about-free2z'},
                capture_output=True,
                text=True,
            )
            self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
            self.assertIn('Project scope: docs/about-free2z.', accepted.stdout)
            for project in ('ts/svelte/free2z', 'ts/react/free2z'):
                with self.subTest(project=project):
                    rejected = subprocess.run(
                        ['bash', str(helpers / 'run-dependency-audits.sh')],
                        env={**env, 'NPM_AUDIT_PROJECT': project},
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(rejected.returncode, 1, rejected.stdout + rejected.stderr)
                    self.assertIn('UNBASELINED npm scoped-package GHSA-1111-2222-3333', rejected.stderr)


if __name__ == '__main__':
    unittest.main()
