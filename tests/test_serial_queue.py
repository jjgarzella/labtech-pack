import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

MODULE = Path(__file__).resolve().parents[1] / 'bin' / 'serial_queue.py'
spec = importlib.util.spec_from_file_location('queue_runner', MODULE)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class SerialQueueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / 'labtech'
        self.root = self.home / 'queue'
        self.root.mkdir(parents=True)
        self.source = self.base / 'source'
        self.source.mkdir()
        subprocess.run(['git', 'init', '-q', str(self.source)], check=True)
        self.script = self.source / 'experiment.py'
        self.script.write_text('''import json,os,pathlib,sys,time
out=pathlib.Path(os.environ['LABTECH_RESULTS_DIR'])
assert all((out.parent/name).is_file() for name in ('record.json','provenance.json','start.json'))
assert not any(k.startswith('GC_') for k in os.environ)
time.sleep(float(sys.argv[1]))
(out/'outcome.json').write_text(json.dumps({'measured_outcome': {'count': 42}}))
print('ran',flush=True)
sys.exit(int(sys.argv[2]))
''')
        self.git('add', self.script.name)
        self.revision = self.commit_source('initial')
        self.remote = self.base / 'remote.git'
        subprocess.run(['git', 'init', '-q', '--bare', '--initial-branch=trunk', str(self.remote)], check=True)
        self.git('remote', 'add', 'origin', str(self.remote))
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/trunk')
        self.store = self.base / 'beads.json'
        m.write(self.store, {})
        self.gc = self.base / 'gc-fake'
        self.gc.write_text('''#!/usr/bin/env python3
import json, pathlib, sys
store=pathlib.Path(__file__).with_name('beads.json')
data=json.loads(store.read_text())
a=sys.argv[1:]
if 'nudge' in a:
    print('notified'); sys.exit(0)
a=a[a.index('bd')+1:]
if a[0]=='--rig': a=a[2:]
print('configuration diagnostic on stderr',file=sys.stderr)
cmd, rid = a[:2]
if cmd=='show':
    print(json.dumps([data[rid]])); sys.exit(0)
if cmd=='update':
    for i,v in enumerate(a):
        if v=='--set-metadata':
            k,val=a[i+1].split('=',1)
            data[rid].setdefault('metadata',{})[k]=val
    store.write_text(json.dumps(data)); print('updated'); sys.exit(0)
raise Exception(a)
''')
        self.gc.chmod(0o755)
        m.write(self.root / 'config.json', {'city': str(self.base), 'rig': 'test', 'target': 'test/george',
                'reviewers': ['test/george'], 'gc': str(self.gc), 'machine': m.host()['machine'], 'lab_book': 'lab',
                'source_repositories': {'test': str(self.remote)}, 'external_runtimes': {sys.executable: 'python'}})
        (self.root / 'requests').mkdir()
        (self.root / 'attempts').mkdir()
        self.env = patch.dict(os.environ, {'GC_AGENT': 'test/george'})
        self.env.start()
        self.q = m.Queue(self.home)
        self.spec = {'argv': [sys.executable, str(self.script), '.1', '0'], 'cwd': str(self.source),
                     'source': {'path': str(self.source), 'revision': self.revision},
                     'runtime': {'argv': [sys.executable, '--version'], 'expected': 'Python',
                                 'external_executables': [sys.executable]},
                     'parameters': {}, 'inputs': [str(self.script)], 'scope_beads': [{'rig': 'test', 'id': 'scope'}],
                     'purpose': 'bounded harmless test', 'worktree_owner': 'test/george'}
        self.bead('scope')
        self.bead('authorization')
        self.bead('city-authorization')

    def tearDown(self):
        # Only task-owned child process groups are touched, and only for test cleanup.
        for identity in self.root.glob('attempts/*/identity.json'):
            data = m.read(identity)
            if m.process(data['pid']) == data['ps']:
                os.killpg(data['pgid'], signal.SIGKILL)
        self.env.stop()
        self.tmp.cleanup()

    def git(self, *args):
        return m.capture(['git', '-C', str(self.source), '-c', 'user.name=Test',
                          '-c', 'user.email=test@example.com', *args])

    def commit_source(self, message):
        self.git('commit', '-q', '--allow-empty', '-m', message)
        return self.git('rev-parse', 'HEAD')

    def bead(self, rid, status='open', metadata=None, dependencies=None):
        data = m.read(self.store)
        data[rid] = {'id': rid, 'status': status, 'metadata': metadata or {}}
        if dependencies is not None:
            data[rid]['dependencies'] = dependencies
        m.write(self.store, data)

    def queue(self, rid='request', spec=None):
        self.bead(rid)
        record = self.q.submit(rid, spec or self.spec)
        self.q.approve(rid, {'rig': 'test', 'id': 'authorization'})
        return record

    def await_receipt(self, aid):
        path = self.root / 'attempts' / aid / 'exit.json'
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if path.exists():
                # Supervisor closes its lock after recording notification.
                for _ in range(100):
                    result = self.q.reconcile()
                    if result['active'] is None:
                        return m.read(path)
                    time.sleep(.02)
            time.sleep(.03)
        logs = list(self.root.glob('attempts/*/supervisor.log'))
        self.fail('no completion: ' + '\n'.join(p.read_text() for p in logs))

    def test_intake_accepts_ancestor_of_remote_default_branch(self):
        upstream = self.base / 'upstream'
        self.git('clone', '-q', str(self.remote), str(upstream))
        git = ['git', '-C', str(upstream), '-c', 'user.name=Test', '-c', 'user.email=test@example.com']
        m.capture([*git, 'commit', '-q', '--allow-empty', '-m', 'advance trunk'])
        tip = m.capture([*git, 'rev-parse', 'HEAD'])
        m.capture([*git, 'push', '-q'])

        with patch.object(m, 'capture', wraps=m.capture) as capture:
            self.queue()
        fetches = [call for call in capture.call_args_list if 'fetch' in call.args[0]]
        self.assertEqual([call.args[0][-1] for call in fetches], ['refs/heads/trunk:refs/heads/default'] * 2)
        self.assertEqual(fetches[0].kwargs['cwd'], fetches[1].kwargs['cwd'])
        self.assertEqual(sum('init' in call.args[0] for call in capture.call_args_list), 1)
        self.assertEqual(m.read(self.q.request_dir('request') / 'request.json')['state'], 'queued')
        with self.assertRaises(subprocess.CalledProcessError):
            self.git('cat-file', '-e', tip)

    def test_intake_rejects_remote_feature_branch_and_local_only_tag(self):
        revision = self.commit_source('feature branch')
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/draft')
        self.git('tag', 'local-only')
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=revision))
        spec_path = self.base / 'request.json'
        m.write(spec_path, candidate)
        self.bead('request')

        result = subprocess.run([sys.executable, str(MODULE), '--home', str(self.home),
                                 'submit', '--request', 'request', '--spec', str(spec_path)],
                                capture_output=True, text=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('code not landed; return to requester', result.stderr)
        self.assertIn(revision, result.stderr)
        self.assertFalse(self.q.request_dir('request').exists())
        self.assertFalse((self.root / 'active.json').exists())

    def test_intake_accepts_ancestor_of_published_annotated_tag(self):
        revision = self.commit_source('release branch')
        self.commit_source('tagged release')
        self.git('tag', '-a', 'release', '-m', 'reviewed release')
        self.git('push', '-q', 'origin', 'refs/tags/release')
        self.git('checkout', '-q', '--detach', revision)
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=revision))
        self.queue(spec=candidate)
        self.assertEqual(m.read(self.q.request_dir('request') / 'request.json')['state'], 'queued')

    def test_intake_rejects_published_annotated_tag_object_as_commit_pin(self):
        self.git('tag', '-a', 'release', '-m', 'reviewed release')
        self.git('push', '-q', 'origin', 'refs/tags/release')
        tag = self.git('rev-parse', 'refs/tags/release')
        self.bead('request')
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=tag))
        with self.assertRaisesRegex(ValueError, 'code not landed; return to requester.*commit object'):
            self.q.submit('request', candidate)
        self.assertFalse(self.q.request_dir('request').exists())

    def test_intake_uses_trusted_transport_for_discovery_and_fetch(self):
        home = self.base / 'git-home'
        home.mkdir()
        (home / '.gitconfig').write_text('[protocol "file"]\n\tallow = never\n'
                                         '[url "/missing/"]\n\tinsteadOf = ' + str(self.base) + '/\n')
        with patch.dict(os.environ, {'HOME': str(home), 'GIT_ALLOW_PROTOCOL': 'https'}):
            with patch.object(subprocess, 'check_output', wraps=subprocess.check_output) as output:
                self.queue()
        for command in ('ls-remote', 'fetch'):
            calls = [call for call in output.call_args_list if command in call.args[0]]
            self.assertEqual(len(calls), 2)
            for call in calls:
                env = call.kwargs['env']
                self.assertEqual(env['GIT_ALLOW_PROTOCOL'], 'file')
                self.assertEqual(env['GIT_CONFIG_GLOBAL'], os.devnull)
                self.assertEqual(env['GIT_CONFIG_NOSYSTEM'], '1')
        self.assertEqual(m.read(self.q.request_dir('request') / 'request.json')['state'], 'queued')

    def test_intake_cannot_prove_landing_from_requester_remote(self):
        fork = self.base / 'fork.git'
        m.capture(['git', 'init', '-q', '--bare', '--initial-branch=trunk', str(fork)])
        self.git('remote', 'set-url', 'origin', str(fork))
        revision = self.commit_source('unpublished in the project')
        self.git('tag', 'release')
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/trunk', 'refs/tags/release')
        self.bead('request')
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=revision))
        with self.assertRaisesRegex(ValueError, 'code not landed; return to requester.*' + revision):
            self.q.submit('request', candidate)
        self.assertFalse(self.q.request_dir('request').exists())

    def test_intake_requires_trusted_repository_for_scoped_source_rig(self):
        self.bead('request')
        candidate = dict(self.spec, source=dict(self.spec['source'], rig='unscoped'))
        with self.assertRaisesRegex(ValueError, 'source.rig must identify a rig in scope_beads'):
            self.q.submit('request', candidate)
        self.q.config.pop('source_repositories')
        with self.assertRaisesRegex(ValueError, m.REPOSITORY_UNAVAILABLE + '.*no trusted source repository configured for test'):
            self.q.submit('request', self.spec)
        self.assertFalse(self.q.request_dir('request').exists())

    def test_init_and_intake_select_explicit_repository_in_multi_rig_scope(self):
        alternate = self.base / 'other.git'
        m.capture(['git', 'init', '-q', '--bare', '--initial-branch=trunk', str(alternate)])
        revision = self.commit_source('landed in other rig')
        self.git('push', '-q', str(alternate), 'HEAD:refs/heads/trunk')
        home = self.base / 'multi-rig-queue'
        mappings = {'test': str(self.remote), 'other': str(alternate)}
        m.capture([sys.executable, str(MODULE), '--home', str(home), 'init', '--city', str(self.base),
                   '--rig', 'test', '--target', 'test/george', '--lab-book', 'lab', '--gc', str(self.gc),
                   '--reviewer', 'test/george', '--external-runtime', sys.executable + '=python',
                   '--source-repository', 'test=' + mappings['test'],
                   '--source-repository', 'other=' + mappings['other']])
        queue = m.Queue(home)
        self.assertEqual(queue.config['source_repositories'], mappings)
        self.assertEqual(queue.config['external_runtimes'], {sys.executable: 'python'})
        self.bead('request')
        self.bead('other-scope')
        more_scope = [*self.spec['scope_beads'], {'rig': 'other', 'id': 'other-scope'}]
        source = dict(self.spec['source'], revision=revision)
        candidate = dict(self.spec, source=source, scope_beads=more_scope)
        with self.assertRaisesRegex(ValueError, 'source.rig must identify a rig in scope_beads'):
            queue.submit('request', candidate)
        with self.assertRaisesRegex(ValueError, m.CODE_NOT_LANDED + '.*outside'):
            queue.submit('request', dict(candidate, source=dict(source, rig='test')))
        submitted = queue.submit('request', dict(candidate, source=dict(source, rig='other')))
        self.assertEqual(submitted['state'], 'pending_review')

    def test_unavailable_repository_is_an_operator_error_and_retry_can_succeed(self):
        self.bead('request')
        self.q.config['source_repositories']['test'] = str(self.base / 'missing')
        with self.assertRaisesRegex(ValueError, m.REPOSITORY_UNAVAILABLE + '.*discover'):
            self.q.submit('request', self.spec)
        self.assertFalse(self.q.request_dir('request').exists())
        self.q.config['source_repositories']['test'] = str(self.remote)
        self.assertEqual(self.q.submit('request', self.spec)['state'], 'pending_review')

    def test_intake_rejects_runner_content_outside_the_pinned_tree(self):
        self.bead('request')
        self.script.write_text('print("unlanded change")\n')
        with self.assertRaisesRegex(ValueError, m.CODE_NOT_LANDED + '.*experiment.py differs'):
            self.q.submit('request', self.spec)
        self.assertFalse(self.q.request_dir('request').exists())

    def test_intake_checks_the_runtime_probe_script(self):
        self.bead('request')
        harness = self.base / 'probe.py'
        harness.write_text('print("Python")\n')
        runtime = dict(self.spec['runtime'], argv=[sys.executable, str(harness)])
        candidate = dict(self.spec, runtime=runtime)
        with self.assertRaisesRegex(ValueError, 'seal the runner script .*probe.py'):
            self.q.submit('request', candidate)
        with self.assertRaisesRegex(ValueError, 'probe.py is outside the pinned source checkout'):
            self.q.submit('request', dict(candidate, inputs=[*self.spec['inputs'], str(harness)]))
        with self.assertRaisesRegex(ValueError, 'seal the runner script .*probe.py'):
            self.q.submit('request', dict(candidate, inputs=[*self.spec['inputs'], str(harness)],
                                          external_inputs=[str(harness)]))
        landed = self.source / harness.name
        landed.write_bytes(harness.read_bytes())
        self.git('add', landed.name)
        revision = self.commit_source('landed probe')
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/trunk')
        candidate.update(runtime=dict(runtime, argv=[sys.executable, landed.name]),
                         inputs=[*self.spec['inputs'], str(landed)],
                         source=dict(self.spec['source'], revision=revision))
        self.assertEqual(self.q.submit('request', candidate)['state'], 'pending_review')

    def test_intake_rejects_ineligible_external_paths(self):
        external = self.base / 'external'
        external.write_text('external input or executable\n')
        external.chmod(0o755)
        self.bead('request')
        for candidate in (
            dict(self.spec, external_inputs=[str(self.script)]),
            dict(self.spec, inputs=[*self.spec['inputs'], str(external)],
                 runtime=dict(self.spec['runtime'], external_executables=[sys.executable, str(external)])),
        ):
            with self.subTest(candidate=candidate):
                with self.assertRaisesRegex(ValueError, 'eligible file outside the source checkout'):
                    self.q.submit('request', candidate)
        for candidate in (
            dict(self.spec, argv=[str(external)],
                 runtime=dict(self.spec['runtime'], external_executables=[sys.executable, str(external)])),
            dict(self.spec, runtime=dict(self.spec['runtime'], argv=[str(external), '--version'],
                                         external_executables=[sys.executable, str(external)])),
        ):
            with self.subTest(candidate=candidate):
                with self.assertRaisesRegex(ValueError, 'external runtime is not operator-approved'):
                    self.q.submit('request', candidate)
        self.assertFalse(self.q.request_dir('request').exists())

    def test_intake_rejects_an_external_alias_for_a_pinned_runner(self):
        alias = self.base / 'runner.py'
        alias.symlink_to(self.script)
        self.bead('request')
        with self.assertRaisesRegex(ValueError, 'seal the runner script .*runner.py'):
            self.q.submit('request', dict(self.spec, argv=[sys.executable, str(alias)]))
        self.assertFalse(self.q.request_dir('request').exists())

    def test_intake_rejects_runtime_modes_without_a_pinned_script(self):
        self.bead('request')
        for args in ([], ['-c', 'print(1)'], ['-m', 'runner'], ['-']):
            with self.subTest(args=args):
                with self.assertRaisesRegex(ValueError, 'python requires a pinned script operand'):
                    self.q.submit('request', dict(self.spec, argv=[sys.executable, *args]))
        self.assertFalse(self.q.request_dir('request').exists())

    def test_intake_checks_julia_project_and_runner(self):
        runtime = self.base / 'julia'
        runtime.write_text('test runtime fixture')
        self.q.config['external_runtimes'][str(runtime)] = 'julia'
        project = self.source / 'Project.toml'
        project.touch()
        self.git('add', project.name)
        revision = self.commit_source('landed project')
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/trunk')
        external_project = self.base / 'Project.toml'
        external_project.touch()
        argv = [str(runtime), '--startup-file=no', '--project=' + str(self.base), str(self.script)]
        candidate = dict(self.spec, argv=argv, source=dict(self.spec['source'], revision=revision),
                         inputs=[str(self.script), str(external_project)], external_inputs=[str(external_project)],
                         runtime={'argv': [str(runtime), '--version'], 'expected': 'Julia',
                                  'external_executables': [str(runtime)]})
        self.bead('request')
        with self.assertRaisesRegex(ValueError, 'seal the Julia project file in the pinned checkout'):
            self.q.submit('request', candidate)
        self.queue(spec=dict(candidate, argv=[*argv[:2], '--project=.', self.script.name],
                             inputs=[str(self.script), str(project)], external_inputs=[]))

    def test_intake_normalizes_the_script_path_and_leaves_runner_arguments_opaque(self):
        (self.source / 'scripts').mkdir()
        candidate = dict(self.spec, argv=[sys.executable, 'scripts/../' + self.script.name,
                                         '.1', '0', '--label=README.md', 'x' * 4096])
        self.bead('request')
        self.q.submit('request', candidate)
        (self.source / 'README.md').touch()
        record = self.q.approve('request', {'rig': 'test', 'id': 'authorization'})
        self.assertEqual(record['state'], 'queued')

    def test_intake_preserves_explicit_external_data_authorization(self):
        data = self.base / 'data.csv'
        data.write_text('1,2,3\n')
        candidate = dict(self.spec, inputs=[*self.spec['inputs'], str(data)],
                         argv=[*self.spec['argv'], '--dataset=' + str(data)])
        self.bead('request')
        with self.assertRaisesRegex(ValueError, m.CODE_NOT_LANDED + '.*data.csv is outside'):
            self.q.submit('request', candidate)
        self.queue(spec=dict(candidate, external_inputs=[str(data)]))

    def test_intake_rechecks_request_hold_before_sealing(self):
        self.bead('request')
        intake = self.q.check_intake

        def hold_after_intake(spec):
            intake(spec)
            self.bead('request', metadata={'dispatch_hold': True})

        with patch.object(self.q, 'check_intake', side_effect=hold_after_intake):
            with self.assertRaisesRegex(ValueError, 'explicit hold on request'):
                self.q.submit('request', self.spec)
        self.assertFalse(self.q.request_dir('request').exists())
        self.assertEqual(m.read(self.store)['request']['metadata'], {'dispatch_hold': True})

    def test_approval_rejects_spec_digest_mismatch_before_intake(self):
        self.bead('request')
        self.q.submit('request', self.spec)
        folder = self.q.request_dir('request')
        spec_path = folder / 'spec.json'
        m.write(spec_path, dict(m.read(spec_path), purpose='changed after submission'))
        with patch.object(self.q, 'check_intake') as intake:
            with self.assertRaisesRegex(ValueError, 'request spec digest mismatch'):
                self.q.approve('request', {'rig': 'test', 'id': 'authorization'})
            intake.assert_not_called()
        self.assertEqual(m.read(folder / 'request.json')['state'], 'pending_review')
        self.assertFalse((folder / 'approval.json').exists())
        self.assertNotIn('labtech_approval', m.read(self.store)['request']['metadata'])

    def test_intake_streams_multiple_pinned_blobs_in_one_git_process(self):
        empty = self.source / 'empty input'
        empty.touch()
        binary = self.source / 'binary\tinput\n'
        binary.write_bytes(b'\0\n\xff' * 400000)
        self.git('add', empty.name, binary.name)
        revision = self.commit_source('landed inputs')
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/trunk')
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=revision),
                         inputs=[str(self.script), str(empty), str(binary)])
        self.bead('request')
        with patch.object(subprocess, 'Popen', wraps=subprocess.Popen) as popen:
            self.q.submit('request', candidate)
        commands = [call.args[0] for call in popen.call_args_list]
        self.assertEqual(sum('ls-tree' in command for command in commands), 1)
        self.assertEqual(sum('cat-file' in command and '--batch' in command for command in commands), 1)

    def test_intake_rejects_a_pinned_nonregular_entry(self):
        link = self.source / 'input-link'
        link.symlink_to(self.script.name)
        self.git('add', link.name)
        revision = self.commit_source('landed symlink')
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/trunk')
        link.unlink()
        link.write_bytes(self.script.read_bytes())
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=revision),
                         inputs=[str(self.script), str(link)])
        self.bead('request')
        with self.assertRaisesRegex(ValueError, 'input-link is not a regular file'):
            self.q.submit('request', candidate)

    def test_approval_checks_authorization_before_intake(self):
        self.bead('request')
        self.q.submit('request', self.spec)
        self.bead('authorization', status='blocked')
        with patch.object(self.q, 'check_intake') as intake:
            with self.assertRaisesRegex(ValueError, 'held/blocked bead: authorization'):
                self.q.approve('request', {'rig': 'test', 'id': 'authorization'})
            intake.assert_not_called()
        self.assertEqual(m.read(self.q.request_dir('request') / 'request.json')['state'], 'pending_review')

    def test_approval_does_not_probe_intake_for_a_queued_request(self):
        self.queue()
        with patch.object(self.q, 'check_intake') as intake:
            with self.assertRaisesRegex(ValueError, 'only pending_review requests may be approved'):
                self.q.approve('request', {'rig': 'test', 'id': 'authorization'})
            intake.assert_not_called()

    def test_approval_rechecks_request_and_authorization_holds_after_intake(self):
        self.bead('request')
        self.q.submit('request', self.spec)
        intake = self.q.check_intake
        for bead_id in ('request', 'authorization'):
            with self.subTest(bead_id=bead_id):
                def hold_after_intake(spec):
                    intake(spec)
                    self.bead(bead_id, metadata={'dispatch_hold': True})

                with patch.object(self.q, 'check_intake', side_effect=hold_after_intake):
                    with self.assertRaisesRegex(ValueError, 'explicit hold on ' + bead_id):
                        self.q.approve('request', {'rig': 'test', 'id': 'authorization'})
                folder = self.q.request_dir('request')
                self.assertFalse((folder / 'approval.json').exists())
                self.assertEqual(m.read(folder / 'request.json')['state'], 'pending_review')
                self.bead(bead_id)

    def test_approval_rechecks_landing_for_pending_requests(self):
        revision = self.commit_source('temporary release')
        self.git('tag', 'release')
        self.git('push', '-q', 'origin', 'refs/tags/release')
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=revision))
        self.bead('request')
        submitted = self.q.submit('request', candidate)
        self.git('push', '-q', 'origin', ':refs/tags/release')

        self.assertEqual(self.q.submit('request', candidate), submitted)
        with self.assertRaisesRegex(ValueError, 'code not landed; return to requester'):
            self.q.approve('request', {'rig': 'test', 'id': 'authorization'})
        folder = self.q.request_dir('request')
        self.assertFalse((folder / 'approval.json').exists())
        self.assertEqual(m.read(folder / 'request.json')['state'], 'pending_review')

    def test_cached_default_branch_is_refreshed_after_a_rewrite(self):
        revision = self.commit_source('old upstream tip')
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/trunk')
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=revision))
        self.bead('request')
        self.q.submit('request', candidate)
        self.git('checkout', '-q', '--detach', self.revision)
        self.commit_source('replacement upstream tip')
        self.git('push', '-q', '--force', 'origin', 'HEAD:refs/heads/trunk')
        with self.assertRaisesRegex(ValueError, m.CODE_NOT_LANDED + '.*outside'):
            self.q.approve('request', {'rig': 'test', 'id': 'authorization'})

    def test_approval_rechecks_code_dependencies_without_sealing_approval(self):
        self.bead('request')
        self.q.submit('request', self.spec)
        authorization = {'rig': 'test', 'id': 'authorization'}
        blocker = {'id': 'runner-change', 'status': 'open', 'dependency_type': 'blocks', 'issue_type': 'feature'}
        self.bead('scope', dependencies=[blocker])
        with self.assertRaisesRegex(ValueError, m.CODE_NOT_LANDED + '.*runner-change'):
            self.q.approve('request', authorization)
        folder = self.q.request_dir('request')
        self.assertFalse((folder / 'approval.json').exists())
        self.assertNotIn('labtech_approval', m.read(self.store)['request']['metadata'])
        self.assertEqual(m.read(folder / 'request.json')['state'], 'pending_review')
        self.bead('scope', dependencies=[dict(blocker, status='closed')])
        self.assertEqual(self.q.approve('request', authorization)['state'], 'queued')

    def test_intake_returns_open_code_dependencies_to_requester(self):
        self.bead('request')
        self.bead('scope', dependencies=[{'id': 'runner-change', 'status': 'in_progress',
                                         'dependency_type': 'blocks', 'issue_type': 'feature'}])
        with self.assertRaisesRegex(ValueError, 'code not landed; return to requester.*runner-change'):
            self.q.submit('request', self.spec)
        self.assertFalse(self.q.request_dir('request').exists())

    def test_intake_returns_blocking_implementation_workflow_to_requester(self):
        self.bead('request')
        self.bead('scope', dependencies=[{'id': 'implementation', 'status': 'in_progress',
                                         'dependency_type': 'blocks', 'issue_type': 'task',
                                         'metadata': {'gc.formula_name': 'mol-polecat-implement'}}])
        with self.assertRaisesRegex(ValueError, 'code not landed; return to requester.*implementation'):
            self.q.submit('request', self.spec)
        self.assertFalse(self.q.request_dir('request').exists())

    def test_intake_ignores_nonblocking_links_and_reports_ambiguous_blockers(self):
        self.bead('scope', dependencies=[
            {'id': 'related-feature', 'status': 'open', 'dependency_type': 'tracks', 'issue_type': 'feature'},
            {'id': 'parent-workflow', 'status': 'open', 'dependency_type': 'parent-child', 'issue_type': 'task',
             'metadata': {'gc.formula_name': 'mol-polecat-implement'}},
            {'id': 'possibly-code', 'status': 'open', 'dependency_type': 'blocks', 'issue_type': 'task'},
        ])
        with patch('sys.stderr', new_callable=StringIO) as stderr:
            self.queue()
        note = 'Scope bead scope has open dependency possibly-code. Check whether it requires code.\n'
        self.assertEqual(stderr.getvalue(), note * 2)
        self.assertEqual(m.read(self.q.request_dir('request') / 'request.json')['state'], 'queued')

    def test_unreadable_scope_dependencies_do_not_block_intake(self):
        candidate = dict(self.spec, scope_beads=[{'rig': 'test', 'id': 'missing-scope'}])
        with patch('sys.stderr', new_callable=StringIO) as stderr:
            self.queue(spec=candidate)
        self.assertIn('Could not read scope dependencies on missing-scope', stderr.getvalue())
        self.assertEqual(m.read(self.q.request_dir('request') / 'request.json')['state'], 'queued')

    def test_serial_restart_receipt_and_no_completed_rerun(self):
        slow = dict(self.spec, argv=[sys.executable, str(self.script), '.7', '0'])
        self.queue('first', slow)
        self.queue('second')
        a = self.q.run_next()
        self.assertTrue(a['launched'])
        self.assertTrue((Path(a['record'])).exists())
        resumed = m.Queue(self.home)
        self.assertFalse(resumed.run_next()['launched'])
        receipt = self.await_receipt(a['attempt_id'])
        self.assertEqual(receipt['exit_code'], 0)
        self.assertEqual(receipt['outcome']['measured_outcome']['count'], 42)
        b = resumed.run_next()
        self.assertTrue(b['launched'])
        self.await_receipt(b['attempt_id'])
        self.assertFalse(resumed.run_next()['launched'])
        self.assertEqual(len(resumed.attempts()), 2)
        self.assertEqual(self.q.bead({'rig': '', 'id': 'city-authorization'})['id'], 'city-authorization')
        for path in resumed.attempts():
            evidence = m.read(path.parent / 'provenance.json')
            self.assertEqual(evidence['source']['revision'], self.revision)
            self.assertTrue(evidence['inputs'][0]['snapshot'])
            self.assertNotIn('GC_AGENT', evidence['inherited_environment_keys'])

    def test_competing_launchers_only_one_wins(self):
        slow = dict(self.spec, argv=[sys.executable, str(self.script), '.7', '0'])
        self.queue('one', slow)
        self.queue('two', slow)
        with ThreadPoolExecutor(max_workers=2) as pool:
            answers = list(pool.map(lambda _: m.Queue(self.home).run_next(), range(2)))
        self.assertEqual(sum(a['launched'] for a in answers), 1)
        self.await_receipt(next(a['attempt_id'] for a in answers if a['launched']))
        self.assertEqual(len(self.q.attempts()), 1)

    def test_failed_attempt_retained_explicit_retry_link(self):
        failed = dict(self.spec, argv=[sys.executable, str(self.script), '.01', '7'])
        self.queue(spec=failed)
        a = self.q.run_next()
        self.assertEqual(self.await_receipt(a['attempt_id'])['exit_code'], 7)
        self.assertFalse(self.q.run_next()['launched'])
        self.q.retry('request', {'rig': 'test', 'id': 'authorization'})
        b = self.q.run_next()
        self.await_receipt(b['attempt_id'])
        self.assertEqual(m.read(b['record'])['previous_attempt_id'], a['attempt_id'])
        self.assertTrue((Path(a['record']).parent / 'exit.json').exists())

    def test_hold_and_authorization_digest(self):
        self.queue()
        self.bead('scope', 'blocked')
        self.assertFalse(self.q.run_next()['launched'])
        self.bead('scope')
        path = self.root / 'requests/request/spec.json'
        changed = m.read(path)
        changed['parameters'] = {'N': 200}
        m.write(path, changed)
        self.assertFalse(self.q.run_next()['launched'])
        self.assertEqual(len(self.q.attempts()), 0)

    def test_changed_input_fails_before_experiment(self):
        data = self.base / 'data.csv'
        data.write_text('1,2,3\n')
        self.queue(spec=dict(self.spec, inputs=[*self.spec['inputs'], str(data)], external_inputs=[str(data)]))
        data.write_text('4,5,6\n')
        a = self.q.run_next()
        receipt = self.await_receipt(a['attempt_id'])
        self.assertEqual(receipt['exit_code'], 125)
        self.assertIn('changed since approval', receipt['error'])
        self.assertFalse((Path(a['record']).parent / 'start.json').exists())

    def test_ambiguous_reservation_never_launches(self):
        self.queue()
        m.write(self.root / 'active.json', {'attempt_id': 'lost.a1', 'token': 'lost'})
        (self.root / 'attempts/lost.a1').mkdir()
        checkpoint = self.q.reconcile()
        self.assertIn('uncertain', checkpoint['active']['observation'])
        self.assertFalse(self.q.run_next()['launched'])

    def test_foreign_host_and_invalid_paths_refuse(self):
        config = m.read(self.root / 'config.json')
        config['machine'] = 'different-host'
        m.write(self.root / 'config.json', config)
        with self.assertRaisesRegex(ValueError, 'another host'):
            m.Queue(self.home)
        with self.assertRaises(ValueError):
            m.label('../escape')

    def test_workflow_reference_registration_is_validated_idempotent_and_conflict_safe(self):
        data = m.read(self.store)
        data['request-link'] = {
            'id': 'request-link', 'status': 'open', 'parent': 'lab',
            'labels': ['labtech-request'], 'metadata': {}, 'dependencies': [],
        }
        data['preparation'] = {
            'id': 'preparation', 'status': 'open', 'metadata': {}, 'dependencies': [],
        }
        data['different'] = {'id': 'different', 'status': 'open', 'metadata': {}, 'dependencies': []}
        m.write(self.store, data)

        first = self.q.record_workflow_ref('request-link', 'source-rig', 'preparation')
        self.assertEqual(first['status'], 'recorded')
        self.assertEqual(first['workflow_ref'], 'rig:source-rig/preparation')
        second = self.q.record_workflow_ref('request-link', 'source-rig', 'preparation')
        self.assertEqual(second['status'], 'already_recorded')
        stored = m.read(self.store)['request-link']['metadata'][m.WORKFLOW_REF_KEY]
        self.assertEqual(stored, 'rig:source-rig/preparation')

        with self.assertRaisesRegex(ValueError, 'conflicting overwrite'):
            self.q.record_workflow_ref('request-link', 'source-rig', 'different')
        self.assertEqual(m.read(self.store)['request-link']['metadata'][m.WORKFLOW_REF_KEY],
                         'rig:source-rig/preparation')
        with self.assertRaisesRegex(ValueError, 'invalid workflow rig'):
            self.q.record_workflow_ref('request-link', '../outside', 'preparation')
        with self.assertRaisesRegex(ValueError, 'invalid id'):
            self.q.record_workflow_ref('request-link', 'source-rig', '../outside')

    def test_workflow_reference_requires_a_live_labbook_request(self):
        self.bead('not-request')
        self.bead('preparation')
        with self.assertRaisesRegex(ValueError, 'configured lab book'):
            self.q.record_workflow_ref('not-request', 'test', 'preparation')
        data = m.read(self.store)
        data['not-request']['parent'] = 'lab'
        data['not-request']['labels'] = ['labtech-request']
        data['not-request']['status'] = 'blocked'
        m.write(self.store, data)
        with self.assertRaisesRegex(ValueError, 'held/blocked bead'):
            self.q.record_workflow_ref('not-request', 'test', 'preparation')

    def test_pending_review_and_changed_source(self):
        self.bead('request')
        self.q.submit('request', self.spec)
        self.assertFalse(self.q.run_next()['launched'])
        self.q.approve('request', {'rig': 'test', 'id': 'authorization'})
        (self.source / 'dirty').write_text('changed source')
        a = self.q.run_next()
        self.assertEqual(self.await_receipt(a['attempt_id'])['exit_code'], 125)

    def test_killed_supervisor_leaves_lock_with_child_and_needs_review(self):
        slow = dict(self.spec, argv=[sys.executable, str(self.script), '1', '0'])
        self.queue(spec=slow)
        a = self.q.run_next()
        folder = Path(a['record']).parent
        deadline = time.monotonic() + 10
        while not (folder / 'child.json').exists() and time.monotonic() < deadline:
            time.sleep(.03)
        identity = m.read(folder / 'identity.json')
        os.kill(identity['pid'], signal.SIGKILL)
        self.assertFalse(self.q.run_next()['launched'])
        evidence = self.base / 'review.txt'
        evidence.write_text('Task-owned supervisor was killed in test; await inherited lock release and verify process group gone.')
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                result = self.q.resolve_interrupted(a['attempt_id'], {'rig': 'test', 'id': 'authorization'}, evidence)
                break
            except (BlockingIOError, ValueError):
                time.sleep(.05)
        else:
            self.fail('interruption could not be resolved')
        self.assertIsNone(result['active'])
        receipt = m.read(folder / 'exit.json')
        self.assertIsNone(receipt['exit_code'])
        self.assertEqual(receipt['status'], 'interrupted')
        self.assertFalse(self.q.run_next()['launched'])


if __name__ == '__main__':
    unittest.main()
