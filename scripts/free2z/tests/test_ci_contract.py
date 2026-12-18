from pathlib import Path
import importlib.util
import unittest
import re
import tempfile
import yaml

ROOT=Path(__file__).resolve().parents[3]
spec=importlib.util.spec_from_file_location('ci_contract',ROOT/'scripts/free2z/check-ci-contract.py')
policy=importlib.util.module_from_spec(spec);spec.loader.exec_module(policy)


class CIContract(unittest.TestCase):
    def setUp(self):
        self.ci=yaml.safe_load((ROOT/'.github/workflows/free2z-web-ci.yml').read_text())
        self.release=yaml.safe_load((ROOT/'.github/workflows/free2z-web-release.yml').read_text())
        self.docker=(ROOT/'build/free2z/backend.Dockerfile').read_text()
        self.ruff=(ROOT/'ruff.toml').read_text()

    def check(self):policy.validate(self.ci,self.release,self.docker,self.ruff)

    def test_actual_contract(self):self.check()

    def test_backend_browser_setup_cannot_lose_shard_or_version_binding(self):
        changes = (
            ('id', 'backend-browser', 'if', 'matrix.group == 1'),
            ('run', 'npm ci', 'if', 'matrix.group == 1'),
            ('run', 'npx --no-install playwright install --with-deps chromium', 'continue-on-error', True),
            ('run', 'npx --no-install playwright install --with-deps chromium', 'working-directory', 'wallet/free2z'),
            ('run', 'npx --no-install playwright install --with-deps chromium', 'run', 'npx playwright install chromium'),
            ('run', 'python ../../scripts/free2z/test-select-backend-browser.py', 'if', 'false'),
        )
        for selector, value, key, replacement in changes:
            with self.subTest(value=value, key=key):
                self.setUp()
                step = next(s for s in self.ci['jobs']['backend']['steps'] if s.get(selector) == value)
                step[key] = replacement
                with self.assertRaises(ValueError): self.check()
        self.setUp()
        node = next(s for s in self.ci['jobs']['backend']['steps'] if s.get('uses', '').startswith('actions/setup-node@'))
        node['if'] = 'matrix.group == 1'
        with self.assertRaises(ValueError): self.check()
        self.setUp()
        steps = self.ci['jobs']['backend']['steps']
        browser = next(s for s in steps if s.get('run') == 'npx --no-install playwright install --with-deps chromium')
        steps.remove(browser)
        steps.append(browser)
        with self.assertRaises(ValueError): self.check()

    def test_actual_producer_web_build_inputs(self):
        policy.validate_producer_build_inputs(ROOT)

    def test_flat_runtime_cannot_preserve_the_producer_lock_identity(self):
        policy.validate_producer_lock_identity('/src/ts/svelte/free2z', '/src/ts/free2z/producer')
        policy.validate_producer_lock_identity('/app/ts/svelte/free2z', '/app/ts/free2z/producer')
        with self.assertRaisesRegex(ValueError, 'canonical producer lock identity'):
            policy.validate_producer_lock_identity('/app', '/free2z/producer')

    def test_web_producer_input_and_context_removal_controls(self):
        files = ('.github/workflows/free2z-web-ci.yml', 'build/free2z/compose.yml',
                 'build/free2z/web.Dockerfile', 'build/free2z/web.Dockerfile.dockerignore')
        mutations = (
            (files[0], 'context: .\n', 'context: ts/svelte/free2z\n'),
            (files[1], 'context: ../..\n      dockerfile: build/free2z/web.Dockerfile',
             'context: ../../ts/svelte/free2z\n      dockerfile: build/free2z/web.Dockerfile'),
            (files[2], 'COPY ts/free2z/producer/ /src/ts/free2z/producer/\n', ''),
            (files[2], 'COPY ts/free2z/producer/ /app/ts/free2z/producer/\n', ''),
            (files[2], 'WORKDIR /app/ts/svelte/free2z\n', 'WORKDIR /app\n'),
            (files[2], 'RUN ln -s ts/svelte/free2z/build /app/build\n', ''),
            (files[3], '!ts/free2z/producer/**\n', ''),
            (files[3], '**/.env.*\n', ''),
            (files[3], '!ts/free2z/producer/**\n', '!ts/free2z/**\n'),
        )
        for relative, before, after in mutations:
            with self.subTest(relative=relative, before=before), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for name in files:
                    target = root / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text((ROOT / name).read_text())
                target = root / relative
                self.assertIn(before, target.read_text())
                target.write_text(target.read_text().replace(before, after))
                with self.assertRaises(ValueError):
                    policy.validate_producer_build_inputs(root)
    def test_mixed_attempt_retry_guidance_preserves_producer_binding(self):
        guidance = 'Re-run jobs -> Re-run all jobs (not Re-run failed jobs)'
        publish = self.release['jobs']['publish']['steps']
        release = self.release['jobs']['release']['steps']
        for steps in (publish, release):
            bootstrap = steps[0]
            self.assertEqual(bootstrap.get('name'), 'Select verified CI trust before clients')
            retry = steps[1]
            self.assertEqual(retry.get('name'), 'Explain safe workflow retry')
            self.assertEqual(retry.get('if'), 'github.run_attempt > 1')
            self.assertIn('::warning::', retry.get('run', ''))
            self.assertIn('GITHUB_STEP_SUMMARY', retry['run'])
            self.assertIn(guidance, retry.get('run', ''))
            self.assertIn('Do not select or rename artifacts across attempts', retry['run'])
        image_download = next(s for s in publish if s.get('with', {}).get('name', '').startswith('free2z-image-'))
        registry_download = next(s for s in release if s.get('with', {}).get('name', '').startswith('free2z-task-registry-'))
        self.assertIn('free2z-image-${{ matrix.kind }}-${{ github.sha }}-${{ github.run_attempt }}', image_download['with']['name'])
        self.assertIn('free2z-task-registry-${{ github.sha }}-${{ github.run_attempt }}', registry_download['with']['name'])
        self.assertIn('--run-attempt "$GITHUB_RUN_ATTEMPT"', next(s['run'] for s in release if 'release-manifest.py create' in s.get('run', '')))

    def test_eight_way_browser_shard_is_rejected(self):
        job = self.ci['jobs']['ui-browser']
        self.assertEqual(job['env']['BROWSER_TOTAL_SHARDS'], 12)
        self.assertEqual(job['env']['BROWSER_BUDGET_SECONDS'], 720)
        self.assertEqual(job['strategy']['matrix']['shard'], list(range(1, 13)))
        job['env']['BROWSER_TOTAL_SHARDS'] = 8
        job['strategy']['matrix']['shard'] = list(range(1, 9))
        with self.assertRaisesRegex(ValueError, 'at least 12 shards'):
            self.check()

    def test_eight_way_backend_split_is_rejected(self):
        command = self.ci['jobs']['backend']['env']['BACKEND_TEST_COMMAND']
        self.assertIn('--splits 10', command)
        self.assertEqual(self.ci['jobs']['backend']['env']['BACKEND_BUDGET_SECONDS'], 600)
        self.assertEqual(self.ci['jobs']['backend']['strategy']['matrix']['group'], list(range(1, 11)))
        self.ci['jobs']['backend']['env']['BACKEND_TEST_COMMAND'] = command.replace('--splits 10', '--splits 9')
        self.ci['jobs']['backend']['strategy']['matrix']['group'] = list(range(1, 10))
        self.ci['jobs']['backend']['env']['BACKEND_TEST_LABEL'] = 'Backend pytest shard ${{ matrix.group }}/9'
        with self.assertRaisesRegex(ValueError, 'at least 10 duration splits'):
            self.check()

    def test_omitted_shard_fails(self):
        for job,key in [('backend','group'),('ui-browser','shard')]:
            with self.subTest(job=job):
                self.setUp();self.ci['jobs'][job]['strategy']['matrix'][key].pop()
                with self.assertRaises(ValueError):self.check()

    def test_lost_budget_or_gate_fails(self):
        for job in ['backend','ui-browser']:
            self.setUp();self.ci['jobs'][job]['timeout-minutes']=1
            with self.assertRaises(ValueError):self.check()
        self.setUp();self.ci['jobs']['gate']['needs'].remove('images')
        with self.assertRaises(ValueError):self.check()

    def test_periodic_registration_guard_cannot_disappear(self):
        steps = self.ci['jobs']['backend']['steps']
        guard = next(s for s in steps if 'check-periodic-register-first.py' in s.get('run', ''))
        steps.remove(guard)
        with self.assertRaises(ValueError): self.check()
        self.setUp()
        guard = next(s for s in self.ci['jobs']['backend']['steps'] if 'check-periodic-register-first.py' in s.get('run', ''))
        guard['continue-on-error'] = True
        with self.assertRaises(ValueError): self.check()

    def test_each_live_registry_parity_check_is_required(self):
        for name in ('::test_static_scan_finds_exactly_the_registered_schedules', '::test_static_scan_sees_every_registered_task_name'):
            self.setUp()
            step = next(s for s in self.ci['jobs']['backend']['steps'] if 'test_periodic_register_first.py::' in s.get('run', ''))
            step['run'] = step['run'].replace(name, '')
            with self.assertRaises(ValueError): self.check()

    def test_inventory_and_single_platform_attestation_cannot_be_bypassed(self):
        steps = self.ci['jobs']['backend']['steps']
        export = next(s for s in steps if 'export-task-registry.py' in s.get('run', ''))
        steps.remove(export)
        steps.insert(0, export)
        with self.assertRaises(ValueError): self.check()
        for key in ('platforms', 'provenance', 'sbom'):
            self.setUp()
            build = next(s for s in self.ci['jobs']['images']['steps'] if s.get('uses', '').startswith('docker/build-push-action@'))
            build['with'].pop(key)
            with self.assertRaises(ValueError): self.check()
        self.setUp()
        self.ci.get('on', self.ci.get(True)).pop('merge_group')
        with self.assertRaises(ValueError): self.check()

    def test_sbom_guard_order_and_attestation_are_required(self):
        for mutation in ('remove', 'conditional', 'continue', 'after-export', 'wrong-image'):
            with self.subTest(mutation=mutation):
                self.setUp()
                steps = self.ci['jobs']['images']['steps']
                guard = next(s for s in steps if 'prepare-image-sbom.py prepare' in s.get('run', ''))
                if mutation == 'remove': steps.remove(guard)
                elif mutation == 'conditional': guard['if'] = 'false'
                elif mutation == 'continue': guard['continue-on-error'] = True
                elif mutation == 'after-export': steps.remove(guard); steps.append(guard)
                else: guard['run'] = guard['run'].replace('--image-id "$image_id"', '--image-id sha256:wrong')
                with self.assertRaises(ValueError): self.check()
        for mutation in ('skip', 'wrong-subject', 'wrong-predicate', 'no-recheck'):
            with self.subTest(mutation=mutation):
                self.setUp()
                steps = self.release['jobs']['publish']['steps']
                attestation = next(s for s in steps if s.get('with', {}).get('predicate-type') == 'https://spdx.dev/Document')
                if mutation == 'skip': attestation['continue-on-error'] = True
                elif mutation == 'wrong-subject': attestation['with']['subject-digest'] = 'sha256:wrong'
                elif mutation == 'wrong-predicate': attestation['with']['predicate-path'] = 'image-bundle/image.original.spdx.json'
                else:
                    step = next(s for s in steps if 'docker push ' in s.get('run', ''))
                    step['run'] = step['run'].replace('prepare-image-sbom.py check', 'other-check.py check')
                with self.assertRaises(ValueError): self.check()

    def test_syft_install_and_immutable_scan_cannot_be_bypassed(self):
        for mutation in ('mutable-installer', 'tag-scan', 'lost-checksum-install', 'conditional'):
            with self.subTest(mutation=mutation):
                self.setUp()
                steps = self.ci['jobs']['images']['steps']
                scan = next(s for s in steps if 'install-syft.py' in s.get('run', ''))
                if mutation == 'mutable-installer':
                    steps.append({'uses': 'anchore/sbom-action@' + 'a' * 40})
                elif mutation == 'tag-scan':
                    scan['run'] = scan['run'].replace('docker:$IMAGE_ID', 'free2z-backend:candidate')
                elif mutation == 'lost-checksum-install':
                    scan['run'] = scan['run'].replace('install-syft.py', 'download-unchecked.py')
                else:
                    scan['if'] = 'false'
                with self.assertRaises(ValueError): self.check()

    def test_static_build_node_matches_ci(self):
        docker = (ROOT / 'build/free2z/static.Dockerfile').read_text()
        versions = re.findall(r'^FROM node:([0-9.]+)-bookworm-slim@sha256:[a-f0-9]{64} AS (?:classic|docs)$', docker, re.M)
        self.assertEqual(versions, ['26.15.0', '26.15.0'])
        for name in ('react', 'docs'):
            node = next(s for s in self.ci['jobs'][name]['steps'] if s.get('uses', '').startswith('actions/setup-node@'))
            self.assertEqual(str(node['with']['node-version']), versions[0])

    def test_each_static_dependency_graph_is_audited(self):
        self.ci['jobs']['dependency-security-static']['strategy']['matrix']['project'].pop()
        with self.assertRaises(ValueError): self.check()
        self.setUp()
        step = next(s for s in self.ci['jobs']['dependency-security-static']['steps'] if s.get('run') == 'bash scripts/free2z/run-dependency-audits.sh')
        step['continue-on-error'] = True
        with self.assertRaises(ValueError): self.check()

    def test_tool_installs_and_developer_acceptance_cannot_be_skipped(self):
        for job, kind in (('dependency-security', 'ci-audit'), ('dependency-security', 'ci-policy'), ('dependency-security', 'lock-tools'), ('dependency-security', 'language-data'), ('lint-python', 'ci-lint'), ('changes', 'ci-policy')):
            with self.subTest(job=job, kind=kind):
                self.setUp()
                step = next(s for s in self.ci['jobs'][job]['steps'] if f'install-python-tool-lock.py {kind}' in s.get('run', ''))
                step['run'] = step['run'].replace(f'install-python-tool-lock.py {kind}', 'omitted-tool-check')
                with self.assertRaises(ValueError): self.check()
        self.setUp()
        step = next(s for s in self.ci['jobs']['dependency-security']['steps'] if 'install-python-tool-lock.py lock-tools' in s.get('run', ''))
        step['continue-on-error'] = True
        with self.assertRaises(ValueError): self.check()

    def test_translation_oracle_stays_required_and_unconditional(self):
        def oracle(): return next(s for s in self.ci['jobs']['translation-oracle']['steps'] if 'check-translation-url-oracle.py' in s.get('run', ''))
        self.ci['jobs']['gate']['needs'].remove('translation-oracle')
        with self.assertRaises(ValueError): self.check()
        self.setUp(); self.ci['jobs']['translation-oracle']['steps'].remove(oracle())
        with self.assertRaises(ValueError): self.check()
        for key, value in (('if', 'false'), ('continue-on-error', True)):
            self.setUp(); oracle()[key] = value
            with self.assertRaises(ValueError): self.check()
        self.setUp(); self.ci['jobs']['translation-oracle']['if'] = "needs.changes.outputs.application == 'false'"
        with self.assertRaises(ValueError): self.check()
        self.setUp(); self.ci['jobs']['backend']['steps'].append(dict(oracle()))
        with self.assertRaises(ValueError): self.check()
        self.setUp(); steps = self.ci['jobs']['translation-oracle']['steps']
        steps.remove(next(s for s in steps if s.get('run') == 'npm ci'))
        with self.assertRaises(ValueError): self.check()

    def test_native_bridge_cannot_silently_skip(self):
        self.ci['jobs']['native-payment-bridge']['env'].pop('PAYMENTD_NATIVE_BRIDGE_TEST')
        with self.assertRaises(ValueError): self.check()

    def test_python_drift_fails_both_directions(self):
        for job in ['backend','translation-oracle','dependency-security']:
            for mode in ['delete','bump']:
                self.setUp();steps=self.ci['jobs'][job]['steps'];step=next(s for s in steps if s.get('uses','').startswith('actions/setup-python@'))
                if mode=='delete':steps.remove(step)
                else:step['with']['python-version']='99.0'
                with self.assertRaises(ValueError):self.check()
        self.setUp();self.docker=self.docker.replace('FROM python:3.12','FROM python:3.13')
        with self.assertRaises(ValueError):self.check()
        self.setUp();self.ruff=self.ruff.replace('target-version = "py312"','target-version = "py313"')
        with self.assertRaises(ValueError):self.check()

    def test_privileged_execution_and_unchecked_release_fail(self):
        self.ci['jobs']['images']['permissions']={'contents':'read','packages':'write'}
        with self.assertRaises(ValueError):self.check()
        # Backend may read the public ghcr.io fixture image, but never write packages,
        # and the read allowance does not extend to any other application job.
        self.setUp();self.ci['jobs']['backend']['permissions']={'contents':'read','packages':'write'}
        with self.assertRaises(ValueError):self.check()
        self.setUp();self.ci['jobs']['images']['permissions']={'contents':'read','packages':'read'}
        with self.assertRaises(ValueError):self.check()
        self.setUp();self.release['jobs']['publish']['needs']=[]
        with self.assertRaises(ValueError):self.check()
        self.setUp();self.release['jobs']['publish']['steps'].append({'run':'docker run application'})
        with self.assertRaises(ValueError):self.check()
        self.setUp();self.release['jobs']['checks']['if']='true'
        with self.assertRaises(ValueError):self.check()


if __name__=='__main__':unittest.main()
