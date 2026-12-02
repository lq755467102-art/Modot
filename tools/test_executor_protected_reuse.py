"""Real check API: source reuse, external invalidation and explicit writable copies."""
import os
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from tools import test_light_file_editing as fixtures
from tools.test_conversations import ConversationFixture
from loop import workbench as W, code_service as C, directory_generation as D, safe_executor as S, verification_workspace as pool


class ExecutorReuse(ConversationFixture, unittest.TestCase):
    setup_code=fixtures.LightFileTests.setup_code
    grant=fixtures.LightFileTests.grant
    actor=fixtures.LightFileTests.actor

    def setUp(self):
        super().setUp()
        self.code=self.setup_code()
        W.git(self.ws,['switch','-c','agent/reuse'])
        env=patch.dict(os.environ,HARNESS_SANDBOX_PYTHON_ROOT=str(Path(sys.executable).parent))
        env.start();self.addCleanup(env.stop)
        self.n=0
        self.addCleanup(self.release_retained_leases)

    def release_retained_leases(self):
        for lease in list(pool._leases):
            if lease["scope"][0] != self.t["id"]:
                continue
            deadline = time.monotonic() + 5
            while lease["busy"] and time.monotonic() < deadline:
                time.sleep(.01)
            pool.discard(lease)

    def check(self,script,**kw):
        self.n+=1
        with self.actor(self.n):
            return C.invoke(self.execution_root,'check',self.r['id'],argv=['python','-c',script],
                            timeout=20,scope_reason='Additional fixture '+str(self.n),**kw)

    def test_protected_reuse_external_edit_and_writable_copy(self):
        one=self.check("from calc import add;assert add(3,1)==2;print('one')")
        self.assertTrue(one.get('ok'),one)
        two=self.check("from calc import add;assert add(4,1)==3;print('two')")
        self.assertTrue(two.get('ok'),two)
        self.assertTrue(two['process']['timingsMs']['sourceDirectReused'],two)
        (self.code/'calc.py').write_text('def add(a,b):\n    return a+b\n',encoding='utf8')
        changed=self.check("from calc import add;assert add(4,1)==5;print('three')")
        self.assertTrue(changed.get('ok'),changed)
        self.assertFalse(changed['process']['timingsMs']['sourceDirectReused'])
        blocked=self.check("from pathlib import Path;Path('calc.py').write_text('bad')",purpose='exploration')
        self.assertFalse(blocked.get('ok'),blocked)
        writable=self.check("from pathlib import Path;Path('scratch.txt').write_text('temporary');print('four')",writable_copy=True)
        self.assertTrue(writable.get('ok'),writable)
        self.assertFalse((self.code/'scratch.txt').exists())
        self.assertIn('a+b',(self.code/'calc.py').read_text())

    def test_ignored_external_file_also_invalidates(self):
        (self.code/'.gitignore').write_text('ignored.txt\n')
        (self.code/'ignored.txt').write_text('before')
        one=self.check("from pathlib import Path;assert Path('ignored.txt').read_text()=='before'")
        self.assertTrue(one.get('ok'),one)
        (self.code/'ignored.txt').write_text('after')
        two=self.check("from pathlib import Path;assert Path('ignored.txt').read_text()=='after';print('changed')")
        self.assertTrue(two.get('ok'),two)
        self.assertFalse(two['process']['timingsMs']['sourceDirectReused'])

    def test_runtime_signature_skips_walk_but_detects_modified_file(self):
        runtime=self.root/'runtime-fixture';runtime.mkdir();file=runtime/'lib.py';file.write_text('one')
        first=S._runtime_fingerprint(runtime)
        with patch.object(S.os,'walk',side_effect=AssertionError('no repeated tree walk')):
            self.assertEqual(S._runtime_fingerprint(runtime),first)
        file.write_text('two')
        self.assertNotEqual(S._runtime_fingerprint(runtime),first)

    def test_watch_survives_tool_worker_exit_and_detects_external_edit(self):
        root=self.root/'ephemeral-worker';root.mkdir();target=root/'file.txt';target.write_text('one')
        with ThreadPoolExecutor(max_workers=1) as worker:
            before=worker.submit(D.generation,root).result()
        with ThreadPoolExecutor(max_workers=1) as worker:
            self.assertEqual(worker.submit(D.generation,root).result(),before)
        target.write_text('two')
        self.assertNotEqual(D.generation(root),before)

    def test_unc_never_certifies_reuse_or_contacts_the_share(self):
        with patch.object(D._owner,'submit',side_effect=AssertionError('must not contact remote share')):
            self.assertIsNone(D.generation(r'\\unknown.invalid\share\project'))

if __name__=='__main__': unittest.main()
