"""Exercise project draft and output management through the conversation route."""

from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import unittest

from loop import code_service, project_shell, project_task_view
from loop.tools import current_call, reset_call, set_call
from tools import test_checkout_permissions


@unittest.skipUnless(os.name == 'nt', 'uses Windows project staging')
class ProjectWork(unittest.TestCase):
    def setUp(self):
        self.case = test_checkout_permissions.CheckoutPermissions('test_open_existing_project_in_each_preset')
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.chat = self.case.chat('ask', sandbox_draft=True)
        self.case.start(self.chat)
        self.rid = self.case.rid
        self.target = self.case.folder / 'existing.txt'

    @contextmanager
    def owner(self, task, chat=None):
        chat = chat or self.chat
        with self.case.owner(chat) as root:
            token = set_call(dict(current_call(), logicalTaskId=task, demandRevision=1))
            try:
                yield root
            finally:
                project_task_view.settle(chat, current_call()['runId'], 'paused')
                reset_call(token)

    def invoke(self, root, operation, **args):
        result = code_service.invoke(root, operation, self.rid, relative_path='existing.txt', **args)
        self.assertTrue(result['ok'], result)
        return result

    def edit(self, root, text):
        previous = self.invoke(root, 'inspect')
        return self.invoke(root, 'edit', expected_revision=previous['revision'], old_text=previous['text'], new_text=text)

    def panel(self, suffix='', body=None, chat=None, expected=200):
        status, result = self.case.call('GET' if body is None else 'POST',
            '/' + (chat or self.chat) + '/project-work' + suffix, body)
        self.assertEqual(status, expected, result)
        return result

    def test_stop_retains_draft_for_the_same_task_only(self):
        with self.owner('primary') as root:
            self.edit(root, 'candidate')
            project_task_view.lookup(self.chat, self.rid).guard = lambda: self.fail('stop still required a live grant')
        self.assertEqual(self.target.read_text(), 'original')
        saved, = self.panel()['drafts']
        with self.owner('new-task') as root:
            self.assertEqual(self.invoke(root, 'inspect')['text'], 'original')
        with self.owner('primary') as root:
            run = current_call()['runId']
            loaded, = project_task_view.resume(root, self.chat, run, dict(id='primary', kind='resume', revision=2), lambda: False)
            self.assertEqual((loaded['draftId'], loaded['state']), (saved['id'], 'resumed'))
            self.assertEqual(self.invoke(root, 'inspect')['text'], 'candidate')
            delivered, = project_task_view.settle(self.chat, run, 'success')
            self.assertEqual(delivered['rollbackId'], saved['id'])
        self.assertEqual(self.target.read_text(), 'candidate')

    def test_manual_writeback_rollback_and_conflict(self):
        with self.owner('manual') as root:
            self.edit(root, 'candidate')
        saved, = self.panel()['drafts']
        self.assertEqual(self.target.read_text(), 'original')
        receipt = self.panel('/drafts/' + saved['id'], dict(action='writeback', confirm=True))
        self.assertEqual(receipt['rollbackId'], saved['id'])
        self.target.write_text('later edit')
        denied = self.panel('/rollbacks/' + saved['id'], dict(action='rollback', confirm=True), expected=409)
        self.assertEqual(denied['code'], 'revision_conflict')
        self.assertEqual(self.target.read_text(), 'later edit')
        self.target.write_text('candidate')
        self.panel('/rollbacks/' + saved['id'], dict(action='rollback', confirm=True))
        self.assertEqual(self.target.read_text(), 'original')
        self.assertEqual(self.panel()['drafts'], [])
        self.assertTrue(next(r for r in self.panel()['rollbacks'] if r['id'] == saved['id'])['reverted'])

    def test_only_explicit_discard_removes_the_selected_draft(self):
        with self.owner('one') as root:
            self.edit(root, 'one')
        with self.owner('two') as root:
            self.edit(root, 'two')
        first = next(r for r in self.panel()['drafts'] if r['taskId'] == 'one')
        suffix = '/drafts/' + first['id']
        other = self.case.chat()
        self.case.start(other)
        self.assertEqual(self.panel(chat=other)['drafts'], [])
        denied = self.panel(suffix, dict(action='discard', confirm=True), chat=other, expected=403)
        self.assertEqual(denied['code'], 'resource_denied')
        denied = self.panel(suffix, dict(action='discard'), expected=400)
        self.assertEqual(denied['code'], 'invalid_action')
        self.assertEqual(len(self.panel()['drafts']), 2)
        self.panel(suffix, dict(action='discard', confirm=True))
        self.assertEqual([r['taskId'] for r in self.panel()['drafts']], ['two'])
        self.assertEqual(self.target.read_text(), 'original')

    @unittest.skipUnless((Path(os.environ.get('WINDIR', '')) / 'System32/dokan2.dll').is_file(),
                         'uses real Dokan mounts and an isolated Python')
    def test_outputs_remain_separate_across_commands_and_draft_discard(self):
        command = ("import os; from pathlib import Path; "
                   "p=Path(os.environ['MODOT_TASK_OUTPUT']); (p/'report.txt').write_text('fixture')")
        with self.owner('one') as root:
            self.edit(root, 'candidate')
            self.assertTrue(project_shell.run(root, self.rid, ['python', '-c', command])['ok'])
        with self.owner('two') as root:
            self.assertTrue(project_shell.run(root, self.rid, ['python', '-c', command])['ok'])
        state = self.panel()
        saved, = state['drafts']
        first = next(r for r in state['outputs'] if r['taskId'] == 'one')
        second = next(r for r in state['outputs'] if r['taskId'] == 'two')
        self.assertFalse((self.case.folder / 'report.txt').exists())
        self.panel('/drafts/' + saved['id'], dict(action='discard', confirm=True))
        file = Path(first['directory']) / 'report.txt'
        self.assertEqual(file.read_text(), 'fixture')
        self.panel('/outputs/' + first['id'], dict(action='clear', confirm=True))
        self.assertFalse(file.exists())
        self.assertEqual((Path(second['directory']) / 'report.txt').read_text(), 'fixture')

    @unittest.skipUnless(os.path.isfile(os.path.join(os.environ.get('WINDIR', ''), 'System32', 'dokan2.dll'))
                         and shutil.which('node'), 'uses Node and the installed Dokan driver')
    def test_node_recursively_lists_a_wide_project_directory(self):
        folder = self.case.folder / 'nested' / 'wide'
        folder.mkdir(parents=True)
        for i in range(145):
            (folder / f'{i:04d}-sample-output-for-directory-enumeration.txt').touch()
        script = ("const fs = require('node:fs'); "
                  "const rows = fs.readdirSync('nested', {recursive:true, withFileTypes:true}); "
                  "console.log('entries=' + rows.length);")
        (self.case.folder / 'enumerate.cjs').write_text(script, encoding='utf8')
        with self.owner('directory-enumeration') as root:
            result = project_shell.run(root, self.rid, ['cmd', '/d', '/c', 'node', 'enumerate.cjs'], timeout=6)
            self.assertTrue(result['ok'], result)
            self.assertIn('entries=146', result['output'])
