"""Exercise the normal project file and writeback routes past Win32 MAX_PATH."""

import os
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from loop import code_read_receipts, code_service, project_task_view, workbench as W
from loop.tools import current_call, reset_call, set_call
from loop.windows_paths import io_path
from tools import test_checkout_permissions
from tools.test_conversations import ConversationFixture


@unittest.skipUnless(os.name == 'nt', 'exercises Windows long path I/O and staging')
class LongProjectPaths(ConversationFixture, unittest.TestCase):
    chat = test_checkout_permissions.CheckoutPermissions.chat
    start = test_checkout_permissions.CheckoutPermissions.start
    owner = test_checkout_permissions.CheckoutPermissions.owner

    def test_ask_lists_searches_stages_and_publishes_long_project(self):
        project = self.root / '工程'
        while len(str(project).encode('utf-16-le')) <= 560:
            project /= '本地项目目录与源代码归档分组'
        target = project / '源码' / '现有文件.txt'
        io_path(target).parent.mkdir(parents=True)
        io_path(target).write_bytes('原始正文\n'.encode('utf8'))

        status, result = W.handle('POST', '/api/v2/projects', {},
                                  {'path': str(project), 'confirm': True}, self.sv)
        self.assertEqual(status, 200, result)
        self.pid, self.rid = result['id'], result['folderResourceId']
        selected = result['resources'][self.rid]
        self.assertEqual(Path(selected['path']), project)
        self.assertFalse(selected['write'])
        self.assertFalse(selected['execute'])
        chat = self.chat('ask', sandbox_draft=True)
        self.assertEqual(self.start(chat), 'workspace')

        ws = W.register(str(project))
        self.assertFalse(W.capability(ws)['git']['available'])
        self.assertEqual(W.files(ws), [dict(path='源码', name='源码', directory=True)])
        relative = '源码/现有文件.txt'
        with self.owner(chat) as root:
            from loop import verification_workspace

            self.assertTrue(verification_workspace.fingerprint(project, source=True))
            listing = code_service.invoke(root, 'inspect', self.rid, relative_path='源码')
            self.assertEqual([item['path'] for item in listing['entries']], [relative])
            search = code_service.invoke(root, 'search', self.rid, query='原始正文')
            self.assertTrue(search.get('ok'), search)
            self.assertEqual([(m['path'], m['line']) for m in search['matches']], [(relative, 1)])
            context = current_call()
            token = set_call(dict(context, tool='inspect_code'))
            try:
                source = code_service.invoke(root, 'inspect', self.rid, relative_path=relative)
            finally:
                reset_call(token)
            self.assertEqual(source['text'], '原始正文\n')
            self.assertIn('_harnessCodePage', source)
            call = dict(id='long-path-read', function=dict(name='inspect_code'))
            body = dict(messages=[
                dict(role='assistant', tool_calls=[call]),
                dict(role='tool', tool_call_id=call['id'], content=json.dumps(source)),
            ])
            request = code_read_receipts.for_request(SimpleNamespace(dir=chat, run_id=context['runId']), body)
            self.assertEqual(json.loads(request['messages'][-1]['content'])['text'], source['text'])
            edit = code_service.invoke(root, 'edit', self.rid, relative_path=relative,
                                       expected_revision=source['revision'],
                                       old_text='原始正文', new_text='暂存正文')
            self.assertTrue(edit.get('staged'), edit)
            self.assertEqual(io_path(target).read_text(encoding='utf8'), '原始正文\n')
            self.assertEqual(code_service.invoke(root, 'inspect', self.rid,
                                               relative_path=relative)['text'], '暂存正文\n')
            staged = code_service.invoke(root, 'inspect', self.rid, relative_path='源码')
            self.assertEqual([item['path'] for item in staged['entries']], [relative])
            result, = project_task_view.settle(chat, current_call()['runId'], 'success')
            self.assertEqual(result['state'], 'published', result)
            self.assertEqual(result['paths'], [relative])
        self.assertEqual(io_path(target).read_text(encoding='utf8'), '暂存正文\n')
        self.assertEqual(W.file_read(ws, relative)['text'], '暂存正文\n')
