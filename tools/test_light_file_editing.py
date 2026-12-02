"""Real code-service regressions for Git-independent file operations."""
from contextlib import contextmanager
from pathlib import Path
from subprocess import CompletedProcess
import threading
import unittest
from unittest.mock import patch

from tools.test_conversations import ConversationFixture
from tools import test_agent_code as fixture
from loop import code_service as C, workbench as W
from loop import change_history as H, change_ranges
from loop.tools import reset_call, set_call


class LightFileTests(ConversationFixture, unittest.TestCase):
    setup_code=fixture.AgentCodeTests.setup_code
    grant=fixture.AgentCodeTests.grant

    @contextmanager
    def actor(self, action=1):
        token=set_call(dict(sessionId=self.t['id'],runId='a'*32,actionId=f'{action:032x}',role='executor'))
        try:yield
        finally:reset_call(token)

    def edit(self,path='calc.py',action=1,old='return a-b',new='return a+b'):
        with self.actor(action):
            return C.invoke(self.execution_root,'edit',self.r['id'],relative_path=path,
                expected_revision=W.digest((Path(self.r['path'])/path).read_bytes()),old_text=old,new_text=new)

    def test_regular_read_and_edit_do_not_spawn_git(self):
        self.setup_code();W.safe_git(self.ws,['switch','-c','agent/light-edit'])
        # A task's initial full baseline is an explicit, once-only boundary.
        first=self.edit();self.assertTrue(first['ok'],first)
        with patch.object(W,'git',wraps=W.git) as git:
            with self.actor():
                read=C.invoke(self.execution_root,'inspect',self.r['id'],relative_path='calc.py')
            self.assertTrue(read['ok'],read)
            changed=self.edit(action=2,old='return a+b',new='return a-b')
            self.assertTrue(changed['ok'],changed)
            self.assertEqual(git.call_count,0,'ordinary read/edit must not launch Git')

    def test_git_executable_is_optional_and_cold_baseline_is_only_captured_once(self):
        root=self.setup_code();W.safe_git(self.ws,['switch','-c','agent/no-executable'])
        snapshot=H.snapshot;full=[]
        def capturing(*args,**kwargs):
            if not kwargs.get('explicit',False):full.append(True)
            return snapshot(*args,**kwargs)
        with patch.object(W,'git_exe',return_value=None), patch.object(W,'git',side_effect=AssertionError('no Git executable')), \
                patch.object(H,'snapshot',side_effect=capturing):
            first=self.edit();self.assertTrue(first['ok'],first)
            second=self.edit(action=2,old='return a+b',new='return a-b');self.assertTrue(second['ok'],second)
            self.assertEqual(len(full),1)
        with H.database() as db:
            row=H.get_record(db,self.t['id'],first['changeId'])
            initial=H.load_snapshot(db,row['baseline'])
        self.assertIn('filesystem-source',initial['coverage'])
        self.assertIn('check.py',initial['files'])
        self.assertEqual(H.raw_content(initial['files']['calc.py']),(root/'calc.py').read_bytes())

    def test_unborn_feature_branch_allows_first_write(self):
        with patch.object(W,'git',return_value=CompletedProcess([],128,b'',b'not a repository')):
            root=self.setup_code()
        W.safe_git(self.ws,['init','-b','agent/first-write'])
        result=self.edit();self.assertTrue(result['ok'],result)
        self.assertIn('return a+b',(root/'calc.py').read_text())

    def test_broken_git_cli_does_not_prevent_a_file_baseline(self):
        self.setup_code();W.safe_git(self.ws,['switch','-c','agent/broken-cli'])
        with patch.object(W,'git',side_effect=W.Problem('git_config','fixture Git unavailable',409)):
            result=self.edit()
        self.assertTrue(result['ok'],result)

    def test_human_file_save_also_uses_no_git(self):
        with patch.object(W,'git',return_value=CompletedProcess([],128,b'',b'not a repository')):
            root=self.setup_code()
        route='/api/v2/workspaces/'+self.ws['id']+'/file'
        body=dict(path='calc.py',text='human saved\n',expectedRevision=W.digest((root/'calc.py').read_bytes()))
        with patch.object(W,'git',side_effect=AssertionError('human file saves do not need Git')):
            code,result=W.handle('POST',route,{},body,self.sv)
        self.assertEqual(code,200,result)
        self.assertEqual((root/'calc.py').read_text(),'human saved\n')

    def test_plain_file_interrupted_receipt_recovers_without_git_or_replay(self):
        with patch.object(W,'git',return_value=CompletedProcess([],128,b'',b'not a repository')):
            root=self.setup_code()
        save=W.save_bytes
        def interrupted(*args,**kwargs):
            save(*args,**kwargs)
            raise SystemExit(74)
        with patch.object(W,'git',side_effect=AssertionError('recovery must not require Git')):
            with patch.object(W,'save_bytes',side_effect=interrupted), self.assertRaises(SystemExit):
                self.edit()
            human=b'# human saved after interrupted receipt\n'
            (root/'calc.py').write_bytes(human)
            with W.FileLock(W.writer_lock_path(root)):
                rows=C.reconcile_interrupted_writes(self.t['id'],[root])
                self.assertEqual(C.reconcile_interrupted_writes(self.t['id'],[root]),[])
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['state'],'unknown')
        self.assertEqual(rows[0]['observedFileRevision'],W.digest(human))
        self.assertIsNone(rows[0]['projectRevision'])
        self.assertEqual((root/'calc.py').read_bytes(),human)

    def test_windows_explicit_history_preserves_retained_executable_mode(self):
        self.setup_code();W.safe_git(self.ws,['switch','-c','agent/file-mode'])
        W.safe_git(self.ws,['update-index','--chmod=+x','calc.py'])
        result=self.edit();self.assertTrue(result['ok'],result)
        with H.database() as db:
            row=H.get_record(db,self.t['id'],result['changeId'])
            self.assertEqual(row['files'][0]['before']['mode'],'100755')
            self.assertEqual(row['files'][0]['after']['mode'],'100755')

    def test_plain_directory_edit_create_and_conflict_without_git(self):
        with patch.object(W,'git',return_value=CompletedProcess([],128,b'',b'not a repository')):
            root=self.setup_code()
        self.assertFalse((root/'.git').exists())
        original=W.digest((root/'calc.py').read_bytes())
        with patch.object(W,'git',side_effect=AssertionError('Git is unavailable')):
            result=self.edit();self.assertTrue(result['ok'],result)
            with self.actor(2):
                created=C.invoke(self.execution_root,'write',self.r['id'],relative_path='new.py',text='answer = 42\n',create=True)
            self.assertTrue(created['ok'],created)
            human=b'# human saved this\n';(root/'calc.py').write_bytes(human)
            with self.actor(3):
                conflict=C.invoke(self.execution_root,'edit',self.r['id'],relative_path='calc.py',
                    expected_revision=original,old_text='return a-b',new_text='return 0')
            self.assertEqual(conflict['code'],'revision_conflict')
            self.assertEqual((root/'calc.py').read_bytes(),human)
            archived=H.detail(self.t['id'],result['changeId'])
            self.assertEqual(archived['files'][0]['attribution'],'verified_file_write')
            page=H.file_page(self.t['id'],archived['id'],0,archived['revision'])
            self.assertIn('+    return a+b',page['text'])
            cumulative=change_ranges.materialize(self.t['id'],self.r['id'],'run','a'*32)
            self.assertFalse(cumulative['incomplete'],cumulative)
            self.assertEqual({f['path'] for f in cumulative['files']},{'calc.py','new.py'})

    def test_same_file_conflicts_and_unrelated_file_can_finish_during_save(self):
        root=self.setup_code();W.safe_git(self.ws,['switch','-c','agent/concurrent'])
        self.assertTrue(self.edit()['ok'])
        # Delay the real OS write, after its history and baseline are prepared.
        entered=threading.Event();release=threading.Event();outputs={}
        revision=W.digest((root/'calc.py').read_bytes());save=W.save_bytes
        def saving(ws,path,*args):
            if path=='calc.py':entered.set();release.wait(8)
            return save(ws,path,*args)
        def first():outputs['one']=self.edit(action=12,old='return a+b',new='return 7')
        def second():
            with self.actor(13):
                outputs['two']=C.invoke(self.execution_root,'edit',self.r['id'],relative_path='calc.py',
                    expected_revision=revision,old_text='return a+b',new_text='return 9')
        one=threading.Thread(target=first);two=threading.Thread(target=second)
        with patch.object(W,'save_bytes',side_effect=saving):
            one.start()
            try:
                self.assertTrue(entered.wait(8));two.start()
                with self.actor(14):
                    other=C.invoke(self.execution_root,'write',self.r['id'],relative_path='other.py',text='x=1\n',create=True)
                self.assertTrue(other['ok'],other)
                self.assertTrue(one.is_alive(),'first write should still be waiting')
            finally:
                release.set();one.join(20)
                if two.ident is not None:two.join(20)
        self.assertTrue(outputs['one']['ok'],outputs)
        self.assertEqual(outputs['two']['code'],'revision_conflict',outputs)
        self.assertIn('return 7',(root/'calc.py').read_text())

    def test_checkout_gate_blocks_edits_during_snapshot_and_observes_external_branch_switch(self):
        root=self.setup_code();W.safe_git(self.ws,['switch','-c','agent/checkout-gate'])
        entered=threading.Event();finished=threading.Event();outputs={}
        def writing():
            entered.set()
            try:outputs['write']=self.edit()
            finally:finished.set()
        worker=threading.Thread(target=writing)
        with W.FileLock(W.writer_lock_path(root)):
            worker.start();self.assertTrue(entered.wait(3))
            self.assertFalse(finished.wait(.15),'edit crossed exclusive snapshot gate')
        worker.join(20);self.assertTrue(outputs['write']['ok'],outputs)
        W.safe_git(self.ws,['switch','master'])
        denied=self.edit(action=2,old='return a+b',new='return 0')
        self.assertEqual(denied['code'],'protected_branch',denied)
        self.assertIn('return a+b',(root/'calc.py').read_text())

    def test_unrelated_edit_is_not_blocked_by_check_runtime_preparation(self):
        root=self.setup_code();W.safe_git(self.ws,['switch','-c','agent/preparation'])
        entered=threading.Event();release=threading.Event();done=threading.Event();outputs={}
        revision=W.current_revision(self.ws)
        def launching(*args,**kwargs):
            entered.set();release.wait(8)
            raise W.Problem('fixture_preparation_ended','controlled preparation boundary')
        def checking():
            with self.actor(10):
                outputs['check']=C.invoke(self.execution_root,'check',self.r['id'],argv=['python','check.py'],expected_revision=revision)
        def editing():
            try:outputs['edit']=self.edit(action=11)
            finally:done.set()
        first=threading.Thread(target=checking);second=threading.Thread(target=editing)
        with patch.object(W,'launch',side_effect=launching):
            first.start()
            try:
                self.assertTrue(entered.wait(10),'check did not reach runtime preparation')
                second.start()
                self.assertTrue(done.wait(1.5),'unrelated edit waited for runtime preparation')
                self.assertTrue(outputs['edit']['ok'],outputs['edit'])
            finally:
                release.set();first.join(20)
                if second.ident is not None:second.join(20)
        self.assertFalse(first.is_alive());self.assertFalse(second.is_alive())


if __name__=='__main__':unittest.main(verbosity=2)
