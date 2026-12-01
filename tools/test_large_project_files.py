"""Large transaction files use real free space and can be recovered after an interrupted publication."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from loop import project_transaction as tx, workbench as W
from tools.test_conversations import ConversationFixture


@unittest.skipUnless(os.name == 'nt', 'Windows project transaction')
class LargeProjectFiles(ConversationFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.project = self.root / 'project'
        self.project.mkdir()
        self.store = self.root / 'stage'
        self.target = self.project / 'asset.bin'
        self.original = b'old!' * (1024 * 1024)
        self.candidate = b'new!' * (1024 * 1024)
        self.target.write_bytes(self.original)

    def test_streamed_overwrite_uses_disk_headroom_and_bounded_reads(self):
        view = tx.View.create(self.store, self.project, 'download')
        metadata = Path(str(self.target) + ':metadata')
        metadata.write_bytes(b'preserved stream')
        try:
            with patch.object(tx.safe_executor, 'MAX_BYTES', 127):
                before = view.download_base('asset.bin')
                view.receive_file('asset.bin', before, (self.candidate,), lambda: None)
                self.assertEqual(self.target.read_bytes(), self.original)
                real_read = Path.read_bytes
                def no_payload_reads(path):
                    if path.suffix in ('.upper', '.before', '.bin'):
                        raise AssertionError('whole payload read during writeback')
                    return real_read(path)
                with patch.object(Path, 'read_bytes', no_payload_reads):
                    self.assertEqual(view.publish(lambda: None), ['asset.bin'])
            self.assertEqual(self.target.read_bytes(), self.candidate)
            self.assertEqual(metadata.read_bytes(), b'preserved stream')
        finally:
            if view.record['phase']=='open':
                view.discard()

    def test_managed_rollback_uses_only_the_saved_original(self):
        view = tx.View.create(self.store, self.project, ['chat', 'run', 'resource'],
                              delivery={'taskId': 'task'})
        previous = view.download_base('asset.bin')
        view.receive_file('asset.bin', previous, (self.candidate,), lambda: None)
        self.assertEqual(view.publish(lambda: None), ['asset.bin'])
        self.assertEqual(self.target.read_bytes(), self.candidate)
        self.assertEqual(list(view.directory.glob('*.upper')), [])
        self.assertEqual(len(list(view.directory.glob('*.before'))), 1)
        loaded = tx.View.load(self.store, view.marker.stem)
        rollback_id, paths = loaded.revert(lambda: None, lambda path, write: False)
        self.assertEqual(paths, ['asset.bin'])
        self.assertNotEqual(rollback_id, view.marker.stem)
        self.assertEqual(self.target.read_bytes(), self.original)

    def test_low_space_keeps_old_bytes_and_cleans_attempt_files(self):
        from loop import project_file_publish as publish
        view = tx.View.create(self.store, self.project, 'low')
        try:
            before = view.download_base('asset.bin')
            with patch.object(publish, 'available', return_value=2), self.assertRaises(W.Problem) as error:
                view.receive_file('asset.bin', before, (b'1234',), lambda: None)
            self.assertEqual(error.exception.code, 'stage_capacity')
            self.assertEqual(self.target.read_bytes(), self.original)
            self.assertEqual(view.changes(), {})
            self.assertFalse(list(view.directory.glob('*.incoming')))
        finally:
            view.discard()

    def test_journal_failure_invalidates_prior_verification(self):
        view = tx.View.create(self.store, self.project, 'journal')
        view.replace('first.txt', b'previously tested')
        view.verified = view.revision()
        try:
            with patch.object(view, 'save', side_effect=OSError('disk write interrupted')), self.assertRaises(OSError):
                view.receive_file('second.bin', None, (b'next candidate',), lambda: None)
            self.assertIsNone(view.verified)
            self.assertFalse((self.project / 'second.bin').exists())
        finally:
            view.discard()

    def crash(self, moment):
        code = """import os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from loop import project_transaction as tx, project_file_publish as pub
store,project=Path(sys.argv[2]),Path(sys.argv[3])
view=tx.View.create(store,project,'crash')
view.receive_file('asset.bin',view.download_base('asset.bin'),(b'new!'*(1024*1024),),lambda:None)
space=pub.require_space
def watch_write(directory, amount, label):
    space(directory,amount,label)
    if sys.argv[4]=='copy' and label=='项目' and any(0 < p.stat().st_size < 4*1024**2 for p in project.glob('.modot-record-*.new')):
        os._exit(53)
pub.require_space=watch_write
replace=pub._replace
def watch_replace(target, pending, backup):
    if sys.argv[4]=='before-swap':
        os._exit(53)
    replace(target,pending,backup)
pub._replace=watch_replace
def live():
    target=project/'asset.bin'
    if sys.argv[4]=='installed' and (project / 'asset.bin').exists() and list(project.glob('.modot-record-*.old')) and not list(project.glob('.modot-record-*.new')):
        os._exit(53)
view.publish(live)
"""
        return subprocess.run([sys.executable,'-I','-B','-c',code,str(Path(__file__).resolve().parents[1]),
                               str(self.store),str(self.project),moment], capture_output=True, text=True)

    def test_crash_while_copying_and_after_replacing_preserves_other_task(self):
        other = tx.View.create(self.store,self.project,'other')
        other.replace('unrelated.txt',b'still pending')
        try:
            for when in ('copy','before-swap','installed'):
                with self.subTest(when=when):
                    child=self.crash(when)
                    self.assertEqual(child.returncode,53,child.stderr)
                    self.assertEqual(len(tx.recover(self.store)),1)
                    self.assertEqual(self.target.read_bytes(),self.original)
                    self.assertFalse(list(self.project.glob('.modot-record-*')))
                    self.assertEqual(other.read('unrelated.txt',0,16),b'still pending')
        finally:
            other.discard()

    def test_recovery_preserves_a_later_external_edit(self):
        child=self.crash('installed')
        self.assertEqual(child.returncode,53,child.stderr)
        self.target.write_bytes(b'changed outside Modot')
        self.assertEqual(tx.recover(self.store),[])
        self.assertEqual(self.target.read_bytes(),b'changed outside Modot')
        backups=list(self.project.glob('.modot-record-*.old'))
        self.assertEqual(len(backups),1)
        self.assertEqual(backups[0].read_bytes(),self.original)

    def test_checkout_renamed_at_the_publication_boundary_is_preserved(self):
        from loop import project_file_publish as publish
        view = tx.View.create(self.store, self.project, 'concurrent edit')
        view.receive_file('asset.bin', view.download_base('asset.bin'), (self.candidate,), lambda: None)
        native_replace = publish._replace
        moved = self.project / 'user-moved.bin'
        def replace_after_external_rename(target, pending, backup):
            os.rename(target, moved)
            target.write_bytes(b'later user version')
            native_replace(target, pending, backup)
        try:
            with patch.object(publish, '_replace', replace_after_external_rename), self.assertRaises(W.Problem):
                view.publish(lambda: None)
            self.assertEqual(self.target.read_bytes(), b'later user version')
            self.assertEqual(moved.read_bytes(), self.original)
            self.assertFalse(list(self.project.glob('.modot-record-*')))
        finally:
            if view.record['phase']=='open':
                view.discard()

    def test_disk_fills_or_permission_changes_during_publication(self):
        from loop import project_file_publish as publish
        actual = publish.available
        for scenario in ('space', 'permission', 'after-install'):
            with self.subTest(scenario=scenario):
                view = tx.View.create(self.store,self.project,scenario)
                view.receive_file('asset.bin',view.download_base('asset.bin'),(self.candidate,),lambda:None)
                def copying():
                    return any(p.stat().st_size for p in self.project.glob('.modot-record-*.new'))
                def free(folder):
                    return 0 if scenario=='space' and folder==self.project and copying() else actual(folder)
                def live():
                    if scenario=='permission' and copying() or scenario=='after-install' and list(self.project.glob('*.old')):
                        raise W.Problem('resource_denied','access revoked',403)
                with patch.object(publish,'available',side_effect=free),self.assertRaises(W.Problem) as reason:
                    view.publish(live)
                self.assertEqual(reason.exception.code,'stage_capacity' if scenario=='space' else 'resource_denied')
                self.assertEqual(self.target.read_bytes(),self.original)
                self.assertFalse(list(self.project.glob('.modot-record-*')))
                view.discard()

    def test_preflight_accounts_for_both_volumes(self):
        from loop import project_file_publish as publish
        view=tx.View.create(self.store,self.project,'preflight')
        try:
            # On the same volume the backup, the incoming data and the final copy contend for space.
            with patch.object(publish,'available',return_value=25),self.assertRaises(W.Problem):
                view.download_space(10,0,6)
            view.record['stageKey'] = [view.record['rootKey'][0]+1, *view.record['stageKey'][1:]]
            with patch.object(publish,'available',side_effect=lambda path: 30 if path==view.directory else 9),self.assertRaises(W.Problem) as error:
                view.download_space(10,0,6)
            self.assertIn('项目',error.exception.message)
        finally:
            view.record['stageKey'] = tx._key(view.directory)
            view.discard()
