"""Bundled Git through the actual Windows project check entry point."""

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from loop import code_service as C, safe_executor as S, workbench as W
from loop.tools import current_call, reset_call, set_call
from tools import test_executor_protected_reuse as fixtures
from tools.test_conversations import ConversationFixture


GIT_CHECK = r"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

git = Path(os.environ['HARNESS_GIT'])
on_path = shutil.which('git')
assert on_path and Path(on_path) == git, (on_path, git)
assert os.environ.get('GIT_CONFIG_VALUE_0') != 'host-only'
folder = Path(os.environ['TEMP'])
assert folder == Path(os.environ['TMP']) == Path(os.environ['TMPDIR'])

native_folder = Path('\\\\?\\' + str(folder))
with tempfile.TemporaryDirectory(prefix='git-check-', dir=native_folder) as scratch:
    repo = Path(scratch)
    assert repo.parent == native_folder, (repo, folder)
    cwd = folder / repo.name

    def run(*args, executable=git, expected=0):
        completed = subprocess.run([executable, *args], cwd=cwd, capture_output=True, timeout=10)
        assert completed.returncode == expected, (args, completed.returncode, completed.stderr)
        return completed.stdout

    run('init')
    assert not run('config', '--get', 'modot.sandboxhostglobal', expected=1)
    assert not run('config', '--get', 'modot.sandboxhostenv', expected=1)
    run('config', 'user.name', 'Local check fixture')
    run('config', 'user.email', 'fixture@example.invalid')
    nested = repo / ('中文目录' * 25) / ('检查资料' * 25)
    relative = (nested / 'probe.txt').relative_to(repo).as_posix()
    assert len(str(cwd / relative)) > 260
    nested.mkdir(parents=True)
    probe = nested / 'probe.txt'
    probe.write_bytes(b'Git fixture')
    child = subprocess.check_output([sys.executable, '-c',
        'import sys; from pathlib import Path; print(Path(sys.argv[1]).read_text())', str(probe)],
        cwd=cwd, timeout=10)
    assert child.strip() == b'Git fixture'
    run('add', '--', relative, executable='git')
    run('commit', '-m', 'Commit temporary fixture')
    assert run('show', 'HEAD:' + relative, executable='git') == b'Git fixture'
    assert not run('status', '--porcelain')

assert not repo.exists()
print(json.dumps({'git': str(git)}))
"""


@unittest.skipUnless(os.name == 'nt', 'uses the Windows check sandbox')
class CheckGitRuntime(ConversationFixture, unittest.TestCase):
    setup_code = fixtures.ExecutorReuse.setup_code
    grant = fixtures.ExecutorReuse.grant
    actor = fixtures.ExecutorReuse.actor
    release_retained_leases = fixtures.ExecutorReuse.release_retained_leases

    def setUp(self):
        super().setUp()
        if not W.git_exe():
            self.skipTest('requires host Git to create the project fixture')
        self.code = self.setup_code()
        env = patch.dict(os.environ, HARNESS_SANDBOX_PYTHON_ROOT=str(Path(sys.executable).parent))
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.release_retained_leases)
        self.action = 0

    def check(self, script, *, native=False, **options):
        self.action += 1
        with self.actor(self.action):
            token = set_call(dict(current_call(), nativeExecutor=native, logicalTaskId='git-runtime-check'))
            try:
                return C.invoke(self.execution_root, 'check', self.r['id'], argv=['python', '-c', script],
                                purpose='exploration', timeout=30, scope_reason=f'Bundled Git check {self.action}',
                                **options)
            finally:
                reset_call(token)

    def check_with_git(self, **options):
        source = S.bundled_git()
        if source is None:
            self.skipTest('requires installed MinGit or HARNESS_GIT pointing to a portable layout')
        config = self.root / 'host-only.gitconfig'
        config.write_text('[modot]\n\tsandboxhostglobal = host-global\n', encoding='utf8')
        head = W.git(self.ws, ['rev-parse', 'HEAD']).stdout
        status = W.git(self.ws, ['status', '--porcelain']).stdout
        contents = (self.code / 'calc.py').read_bytes()
        with patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_COUNT='1',
                        GIT_CONFIG_KEY_0='modot.sandboxhostenv', GIT_CONFIG_VALUE_0='host-only'):
            self.assertEqual(W.git(self.ws, ['config', '--get', 'modot.sandboxhostglobal']).stdout.strip(),
                             b'host-global')
            self.assertEqual(W.git(self.ws, ['config', '--get', 'modot.sandboxhostenv']).stdout.strip(),
                             b'host-only')
            result = self.check(GIT_CHECK, **options)
        self.assertTrue(result.get('ok'), result)
        self.assertEqual(result['process']['exitCode'], 0, result)
        self.assertIs(result['executionEnvironment']['gitAvailable'], True)
        log = W.home() / 'processes' / (result['process']['id'] + '.log')
        staged = Path(json.loads(log.read_text(encoding='utf8').strip())['git'])
        self.assertNotEqual(staged, source)
        self.assertEqual(W.git(self.ws, ['rev-parse', 'HEAD']).stdout, head)
        self.assertEqual(W.git(self.ws, ['status', '--porcelain']).stdout, status)
        self.assertEqual((self.code / 'calc.py').read_bytes(), contents)
        return result, staged

    def test_git_commit_in_private_temp_for_scoped_check(self):
        self.check_with_git()

    @unittest.skipUnless((Path(os.environ.get('WINDIR', '')) / 'System32/dokan2.dll').is_file(),
                         'uses a real Dokan 2 mount')
    def test_git_runtime_reused_in_native_checks(self):
        first, staged = self.check_with_git(native=True, environment_id='new')
        environment = first['process']['environmentId']
        second, reused_git = self.check_with_git(native=True, environment_id=environment)
        self.assertEqual(second['process']['environmentId'], environment)
        self.assertEqual(reused_git, staged)

    def test_python_check_still_works_when_git_is_unavailable(self):
        with patch.object(S, 'bundled_git', return_value=None):
            result = self.check("import os; assert not os.environ.get('HARNESS_GIT')")
        self.assertTrue(result.get('ok'), result)
        self.assertEqual(result['process']['exitCode'], 0, result)
        self.assertIs(result['executionEnvironment']['gitAvailable'], False)
