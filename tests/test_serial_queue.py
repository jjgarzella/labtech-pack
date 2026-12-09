import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import shlex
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
                'reviewers': ['test/george'], 'gc': str(self.gc), 'machine': m.host()['machine'], 'lab_book': 'lab'})
        (self.root / 'requests').mkdir()
        (self.root / 'attempts').mkdir()
        self.env = patch.dict(os.environ, {'GC_AGENT': 'test/george'})
        self.env.start()
        self.q = m.Queue(self.home)
        self.script = self.base / 'experiment.py'
        self.script.write_text('''import json,os,pathlib,sys,time
out=pathlib.Path(os.environ['LABTECH_RESULTS_DIR'])
assert all((out.parent/name).is_file() for name in ('record.json','provenance.json','start.json'))
assert not any(k.startswith('GC_') for k in os.environ)
time.sleep(float(sys.argv[1]))
(out/'outcome.json').write_text(json.dumps({'measured_outcome': {'count': 42}}))
print('ran',flush=True)
sys.exit(int(sys.argv[2]))
''')
        self.spec = {'argv': [sys.executable, str(self.script), '.1', '0'], 'cwd': str(self.source),
                     'source': {'path': str(self.source), 'revision': self.revision},
                     'runtime': {'argv': [sys.executable, '--version'], 'expected': 'Python'},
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

    def advance_remote_default(self):
        upstream = self.base / 'upstream'
        self.git('clone', '-q', str(self.remote), str(upstream))
        git = ['git', '-C', str(upstream), '-c', 'user.name=Test', '-c', 'user.email=test@example.com']
        m.capture([*git, 'commit', '-q', '--allow-empty', '-m', 'advance trunk'])
        m.capture([*git, 'push', '-q'])
        return m.capture([*git, 'rev-parse', 'HEAD'])

    def publish_descendant_tag(self):
        revision = self.commit_source('release branch')
        publisher = self.base / 'publisher'
        self.git('clone', '-q', str(self.source), str(publisher))
        git = ['git', '-C', str(publisher), '-c', 'user.name=Test', '-c', 'user.email=test@example.com']
        m.capture([*git, 'commit', '-q', '--allow-empty', '-m', 'publish a descendant'])
        tip = m.capture([*git, 'rev-parse', 'HEAD'])
        m.capture([*git, 'tag', '-a', 'release', '-m', 'published release'])
        m.capture([*git, 'push', '-q', str(self.remote), 'refs/tags/release'])
        self.git('checkout', '-q', '--detach', revision)
        return revision, tip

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
        tip = self.advance_remote_default()
        self.queue()
        self.assertEqual(m.read(self.q.request_dir('request') / 'request.json')['state'], 'queued')
        with self.assertRaises(subprocess.CalledProcessError):
            self.git('cat-file', '-e', tip)

    def test_intake_fetches_only_the_default_branch_from_shallow_remote(self):
        revision = self.commit_source('landed branch ancestor')
        self.commit_source('landed branch tip')
        self.git('tag', 'unrelated', self.revision)
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/trunk',
                 self.revision + ':refs/heads/other', 'refs/tags/unrelated')
        shallow = self.base / 'shallow.git'
        self.git('clone', '-q', '--bare', '--depth=2', '--no-single-branch', self.remote.as_uri(), str(shallow))
        self.git('remote', 'set-url', 'origin', str(shallow))
        self.assertIn('refs/tags/unrelated', self.git('ls-remote', '--tags', 'origin'))

        with patch.object(m, 'capture', wraps=m.capture) as capture:
            m.require_landed_revision(dict(self.spec['source'], revision=revision))

        commands = [call.args[0] for call in capture.call_args_list]
        fetches = [command for command in commands if 'fetch' in command]
        self.assertEqual([command[-1] for command in fetches], ['refs/heads/trunk:refs/heads/trunk'])
        self.assertIn('--no-tags', fetches[0])

    def test_intake_accepts_advertised_tips_from_shallow_source_without_fetching(self):
        branch_tip = self.commit_source('landed trunk tip')
        self.git('push', '-q', 'origin', 'HEAD:refs/heads/trunk')
        tag_tip = self.commit_source('tagged commit off trunk')
        self.git('tag', '-a', 'release', '-m', 'published release')
        self.git('push', '-q', 'origin', 'refs/tags/release')

        for ref, revision in (('trunk', branch_tip), ('release', tag_tip)):
            with self.subTest(ref=ref):
                source = self.base / ref
                self.git('clone', '-q', '--depth=1', '--branch', ref, self.remote.as_uri(), str(source))
                self.assertEqual(m.capture(['git', '-C', str(source), 'rev-parse', '--is-shallow-repository']), 'true')
                with patch.object(m, 'capture', wraps=m.capture) as capture:
                    m.require_landed_revision({'path': str(source), 'revision': revision})
                self.assertFalse(any('fetch' in call.args[0] for call in capture.call_args_list))

    def test_intake_ignores_inherited_git_repository_paths(self):
        self.advance_remote_default()
        elsewhere = self.base / 'elsewhere'
        elsewhere.mkdir()
        paths = ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY',
                 'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_COMMON_DIR', 'GIT_SHALLOW_FILE', 'GIT_GRAFT_FILE')
        with patch.dict(os.environ, {key: str(elsewhere / key) for key in paths}):
            m.require_landed_revision(self.spec['source'])

        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_intake_uses_checkout_ssh_command_and_named_remote(self):
        tip = self.advance_remote_default()
        ssh = self.base / 'configured ssh'
        ssh.write_text(
            '#!/bin/sh\n'
            '[ "$1" = "--labtech-test" ] && [ "$2" = "labtech-test.invalid" ] || exit 1\n'
            'case "$3" in\n'
            f'  "labtech-upload-pack "*) exec git upload-pack {shlex.quote(str(self.remote))} ;;\n'
            '  *) exit 1 ;;\n'
            'esac\n'
        )
        ssh.chmod(0o755)
        transport_config = self.base / 'transport.gitconfig'
        self.git('config', '--file', str(transport_config), 'core.sshCommand',
                 f'{shlex.quote(str(ssh))} --labtech-test')
        branch = self.git('branch', '--show-current')
        self.git('config', f'includeIf.onbranch:{branch}.path', str(transport_config))
        self.git('config', 'ssh.variant', 'simple')
        self.git('config', 'remote.origin.uploadpack', 'labtech-upload-pack')
        self.git('remote', 'set-url', 'origin', 'labtech-test.invalid:repo')

        with patch.dict(os.environ, {'GIT_SSH': str(ssh)}):
            os.environ.pop('GIT_SSH_COMMAND', None)
            os.environ.pop('GIT_SSH_VARIANT', None)
            self.assertIn(tip, self.git('ls-remote', 'origin', 'HEAD'))
            self.queue()
        self.assertEqual(m.read(self.q.request_dir('request') / 'request.json')['state'], 'queued')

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
        self.git('tag', 'unrelated', self.revision)
        self.git('push', '-q', 'origin', 'refs/tags/release', 'refs/tags/unrelated')
        self.git('checkout', '-q', '--detach', revision)
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=revision))
        with patch.object(m, 'capture', wraps=m.capture) as capture:
            self.queue(spec=candidate)

        fetches = [call.args[0][-1] for call in capture.call_args_list if 'fetch' in call.args[0]]
        self.assertEqual(fetches, ['refs/heads/trunk:refs/heads/trunk', 'refs/tags/release:refs/tags/release'] * 2)
        self.assertEqual(m.read(self.q.request_dir('request') / 'request.json')['state'], 'queued')

    def test_intake_accepts_published_tag_ancestor_without_local_tag_or_tip(self):
        revision, tip = self.publish_descendant_tag()
        self.git('config', '--file', str(self.remote / 'config'), 'uploadpack.allowFilter', 'true')
        self.assertEqual(self.git('tag', '--list'), '')
        with self.assertRaises(subprocess.CalledProcessError):
            self.git('cat-file', '-e', tip)

        candidate = dict(self.spec, source=dict(self.spec['source'], revision=revision))
        with patch.object(m, 'capture', wraps=m.capture) as capture:
            self.queue(spec=candidate)

        fetches = [call.args[0] for call in capture.call_args_list if 'fetch' in call.args[0]]
        self.assertEqual([command[-1] for command in fetches],
                         ['refs/heads/trunk:refs/heads/trunk', 'refs/tags/release:refs/tags/release'] * 2)
        self.assertTrue(all('--no-tags' in command for command in fetches))
        self.assertTrue(all('--filter=tree:0' in command for command in fetches[1::2]))
        self.assertEqual(m.read(self.q.request_dir('request') / 'request.json')['state'], 'queued')
        with self.assertRaises(subprocess.CalledProcessError):
            self.git('cat-file', '-e', tip)

    def test_intake_tag_ranking_timeout_still_checks_published_tags(self):
        revision, _ = self.publish_descendant_tag()
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=revision))
        real_capture = m.capture

        def capture(command, cwd=None, env=None):
            # Only the optional ranking walk over the requester's checkout times out.
            if '-C' in command and any(arg.startswith('--contains=') for arg in command):
                raise subprocess.TimeoutExpired(command, m.SUBPROCESS_PROBE_TIMEOUT)
            return real_capture(command, cwd=cwd, env=env)

        with patch.object(m, 'capture', side_effect=capture):
            self.queue(spec=candidate)
        self.assertEqual(m.read(self.q.request_dir('request') / 'request.json')['state'], 'queued')

    def test_intake_ignores_git_tracing_in_the_environment(self):
        revision = self.git('rev-parse', 'HEAD')
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=revision))
        with patch.dict(os.environ, GIT_TRACE='1', GIT_TRACE_PACKET='1'):
            self.queue(spec=candidate)
        self.assertEqual(m.read(self.q.request_dir('request') / 'request.json')['state'], 'queued')

    def test_intake_continues_after_default_fetch_timeout_and_vanished_tag(self):
        revision = self.commit_source('tagged ancestor')
        self.commit_source('release tip')
        self.git('tag', 'a-gone')
        self.git('tag', 'z-release')
        self.git('push', '-q', 'origin', 'refs/tags/a-gone', 'refs/tags/z-release')

        default = 'refs/heads/trunk:refs/heads/trunk'
        gone = 'refs/tags/a-gone:refs/tags/a-gone'
        release = 'refs/tags/z-release:refs/tags/z-release'
        targets = []
        real_capture = m.capture

        def capture(command, cwd=None, env=None):
            if 'fetch' in command:
                target = command[-1]
                targets.append(target)
                if target == default:
                    raise subprocess.TimeoutExpired(command, m.SUBPROCESS_PROBE_TIMEOUT)
                if target == gone:
                    raise subprocess.CalledProcessError(128, command, output=b'could not find remote ref')
            return real_capture(command, cwd=cwd, env=env)

        with patch.object(m, 'capture', side_effect=capture):
            m.require_landed_revision(dict(self.spec['source'], revision=revision))
        self.assertEqual(targets, [default, gone, gone, release])

    def test_intake_retries_rejected_tag_filter_with_no_filter(self):
        revision, _ = self.publish_descendant_tag()
        config = self.remote / 'config'
        self.git('config', '--file', str(config), 'uploadpack.allowFilter', 'true')
        self.git('config', '--file', str(config), 'uploadpackfilter.tree.allow', 'false')

        with patch.object(m, 'capture', wraps=m.capture) as capture:
            m.require_landed_revision(dict(self.spec['source'], revision=revision))

        tag = 'refs/tags/release:refs/tags/release'
        first, retry = [call.args[0] for call in capture.call_args_list if call.args[0][-1] == tag]
        self.assertIn('--filter=tree:0', first)
        self.assertIn('--no-filter', retry)

    def test_intake_rejects_annotated_tag_object_id_as_commit_pin(self):
        self.git('tag', '-a', 'release', '-m', 'reviewed release')
        self.git('push', '-q', 'origin', 'refs/tags/release')
        tag_id = self.git('rev-parse', 'refs/tags/release')
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=tag_id))
        self.bead('request')

        with self.assertRaisesRegex(ValueError, 'code not landed; return to requester.*full Git commit ID'):
            self.q.submit('request', candidate)
        self.assertFalse(self.q.request_dir('request').exists())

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

    def test_approval_checks_authorization_before_source_remote(self):
        self.bead('request')
        self.q.submit('request', self.spec)
        self.bead('authorization', 'blocked')

        with patch.object(m, 'require_landed_revision') as check_landing:
            with self.assertRaisesRegex(ValueError, 'held/blocked bead: authorization'):
                self.q.approve('request', {'rig': 'test', 'id': 'authorization'})
        check_landing.assert_not_called()

    def test_approval_checks_scope_hold_before_source_remote(self):
        self.bead('request')
        self.q.submit('request', self.spec)
        self.bead('scope', metadata={'dispatch_hold': 'true'})

        with patch.object(m, 'require_landed_revision') as check_landing:
            with self.assertRaisesRegex(ValueError, 'explicit hold on scope: dispatch_hold'):
                self.q.approve('request', {'rig': 'test', 'id': 'authorization'})

        check_landing.assert_not_called()
        folder = self.q.request_dir('request')
        self.assertEqual(m.read(folder / 'request.json')['state'], 'pending_review')
        self.assertFalse((folder / 'approval.json').exists())

    def test_repeat_approval_checks_state_before_intake(self):
        self.queue()
        with patch.object(self.q, 'check_intake') as check_intake:
            with self.assertRaisesRegex(ValueError, 'only pending_review requests may be approved'):
                self.q.approve('request', {'rig': 'test', 'id': 'authorization'})
        check_intake.assert_not_called()

    def test_intake_returns_open_code_dependencies_to_requester(self):
        self.bead('request')
        self.bead('scope', dependencies=[{'id': 'runner-change', 'status': 'in_progress',
                                         'dependency_type': 'blocks', 'issue_type': 'feature'}])
        with self.assertRaisesRegex(ValueError, 'code not landed; return to requester.*runner-change'):
            self.q.submit('request', self.spec)
        self.assertFalse(self.q.request_dir('request').exists())

    def test_intake_reports_nonblocking_code_links_and_accepts_landed_revision(self):
        self.bead('scope', dependencies=[
            {'id': 'related-bug', 'status': 'open', 'dependency_type': 'related', 'issue_type': 'bug'},
            {'id': 'tracked-workflow', 'status': 'in_progress', 'type': 'tracks',
             'metadata': {'gc.formula_name': 'mol-polecat-implement'}},
        ])

        with patch('sys.stderr', new_callable=StringIO) as stderr:
            self.queue()

        self.assertIn('links to open code work related-bug', stderr.getvalue())
        self.assertIn('links to open code work tracked-workflow', stderr.getvalue())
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

    def test_retry_rechecks_landing_and_preserves_failed_request(self):
        revision = self.commit_source('temporary release')
        self.git('tag', 'release')
        self.git('push', '-q', 'origin', 'refs/tags/release')
        candidate = dict(self.spec, source=dict(self.spec['source'], revision=revision),
                         argv=[sys.executable, str(self.script), '.01', '7'])
        self.queue(spec=candidate)
        attempt = self.q.run_next()
        self.assertEqual(self.await_receipt(attempt['attempt_id'])['exit_code'], 7)
        folder = self.q.request_dir('request')
        request = m.read(folder / 'request.json')
        approval = m.read(folder / 'approval.json')
        self.git('push', '-q', 'origin', ':refs/tags/release')

        with self.assertRaisesRegex(ValueError, 'code not landed; return to requester'):
            self.q.retry('request', {'rig': 'test', 'id': 'authorization'})

        self.assertEqual(request['state'], 'failed')
        self.assertEqual(m.read(folder / 'request.json'), request)
        self.assertEqual(m.read(folder / 'approval.json'), approval)
        stored_approval = m.read(self.store)['request']['metadata']['labtech_approval']
        self.assertEqual(json.loads(stored_approval), approval)

    def test_retry_checks_intake_without_locks_and_rechecks_failed_attempt(self):
        failed = dict(self.spec, argv=[sys.executable, str(self.script), '.01', '7'])
        self.queue(spec=failed)
        attempt = self.q.run_next()
        self.assertEqual(self.await_receipt(attempt['attempt_id'])['exit_code'], 7)
        folder = self.q.request_dir('request')
        approval = m.read(folder / 'approval.json')

        def advance_failed_attempt(_spec):
            with m.lock(self.root / 'serial.lock', blocking=False), m.lock(self.root / 'state.lock', blocking=False):
                request = m.read(folder / 'request.json')
                request['last_attempt_id'] = request['run_id'] + '.a2'
                m.write(folder / 'request.json', request)

        with patch.object(self.q, 'check_intake', side_effect=advance_failed_attempt):
            with self.assertRaisesRegex(ValueError, 'request changed during retry intake'):
                self.q.retry('request', {'rig': 'test', 'id': 'authorization'})

        self.assertEqual(m.read(folder / 'request.json')['state'], 'failed')
        self.assertEqual(m.read(folder / 'approval.json'), approval)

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
        self.queue()
        self.script.write_text('raise Exception("MUST NOT EXECUTE")')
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
