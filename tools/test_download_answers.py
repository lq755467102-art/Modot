"""Public answers follow the transfer and checkout receipts of the same run."""
import hashlib
import json
import unittest
from unittest.mock import patch

from loop import project_delivery, project_download, project_task_view, workbench as W
from loop.conversation_record import timeline_events
from loop.provider import ProviderError, Reply, stream_reply
from loop.tools import current_call
from tools import test_checkout_permissions


MARKUP = ('<｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name="read_project_resource">'
          '<｜｜DSML｜｜ parameter name="path" string="true">private-argument.dat'
          '</｜｜DSML｜｜ parameter></｜｜DSML｜｜ invoke> </｜｜DSML｜｜ calls>')


class PublicToolText(unittest.TestCase):
    def stream(self, chunks, calls=None, seen=None):
        seen = [] if seen is None else seen
        deltas = [{'content': c} for c in chunks]
        if calls:
            deltas.append({'tool_calls': calls})
        lines = [b'data: ' + json.dumps({'choices': [{'delta': delta}]}).encode() for delta in deltas]
        reply = stream_reply([*lines, b'data: [DONE]'], lambda k, v: seen.append((k, v)), strict=True)
        return reply, ''.join(v for k, v in seen if k == 'text')

    def test_adjacent_prose_and_split_markers(self):
        for tag in (MARKUP, MARKUP.replace('｜｜','｜').replace(' calls>', 'function_calls>'),
                    '<｜tool▁calls▁begin｜><｜tool▁call▁begin｜>read_hidden<｜tool▁call▁end｜><｜tool▁calls▁end｜>'):
            text = '步骤一 < 2。' + tag + '保留结论。'
            expected = '步骤一 < 2。保留结论。'
            for chunks in ([text], list(text)):
                result, streamed = self.stream(chunks)
                self.assertEqual((result.text, streamed), (expected, expected))
                self.assertFalse(result.wants_tool)
            self.assertEqual(Reply(text=text).text, expected)

    def test_only_structured_calls_can_dispatch(self):
        actual = [{'index':0, 'id':'real', 'function':{'name':'real_tool','arguments':'{}'}}]
        reply, public = self.stream(list(MARKUP), actual)
        self.assertEqual((public, reply.text), ('', ''))
        self.assertEqual([call['name'] for call in reply.tool_calls], ['real_tool'])
        seen = []
        with self.assertRaises(ProviderError):
            self.stream(list(MARKUP), seen=seen)
        self.assertEqual(seen, [])
        self.assertEqual(Reply(text='先说明。<｜DSML｜invoke name="x">unfinished argument').text, '先说明。')
        prose = '示例 <div>1</div>，使用 tool_calls。x < y。'
        self.assertEqual(self.stream(list(prose))[1], prose)

    def test_old_reply_is_clean_only_in_public_page(self):
        row = dict(act='say', role='executor', text=MARKUP+'已核对。', sourceOffset=0)
        question = dict(act='user', text=MARKUP, sourceOffset=1)
        page = timeline_events(None, [row, question], {})
        self.assertEqual([e['text'] for e in page], ['已核对。', MARKUP])
        self.assertTrue(row['text'].startswith('<'))


class DownloadAnswers(unittest.TestCase):
    def setUp(self):
        case = test_checkout_permissions.CheckoutPermissions('test_open_existing_project_in_each_preset')
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.case = case
        self.session = case.chat('full')
        case.start(self.session)
        self.root = self.enterContext(case.owner(self.session))
        self.run = current_call()['runId']
        self.addCleanup(project_task_view.settle, self.session, self.run, 'paused')
        self.receipts = project_delivery.DownloadReceipts()

    def transfer(self, name, data):
        args = dict(resource_id=self.case.rid, url='https://files.example.org/a', relative_path=name,
                    replace_existing=True)
        with patch.object(project_download, 'download_chunks',
                          side_effect=data if isinstance(data, Exception) else None,
                          return_value=(block for block in (data,))):
            try:
                result = project_download.run(self.root, **args)
            except W.Problem as e:
                result = dict(ok=False, code=e.code, error=e.message)
        self.receipts.observe(args, result)

    def settle(self, *, verify=False):
        view = project_task_view.lookup(self.session, self.case.rid)
        if verify:
            project_task_view.note_check(view, 'process', dict(state='passed'), passed=True, check_key='test',
                                         diagnostics=dict(counts=dict(passed=1)), exit_code=0)
        rows = project_task_view.settle(self.session, self.run, 'success', downloads=self.receipts)
        return rows, project_delivery.facts(rows), json.loads(project_delivery.receipt_message(rows).split('\n', 1)[1])

    def test_failed_retry_then_success_matches_disk_and_closing_request(self):
        self.transfer('existing.txt', W.Problem('download_network', '连接中断', 502))
        self.transfer('EXISTING.txt', b'')
        rows, public, request = self.settle(verify=True)
        self.assertEqual((self.case.folder/'existing.txt').read_bytes(), b'')
        self.assertEqual(len(rows), 1)
        fact, = request['resources'][0]['downloads']
        self.assertEqual((fact['bytes'], fact['sha256'], fact['state']),
                         (0, hashlib.sha256(b'').hexdigest(), 'published'))
        self.assertIn('0 字节', public)
        self.assertNotIn('连接中断', public)

    def test_first_unresolved_download_failure_survives_empty_stage_and_another_error(self):
        self.transfer('existing.txt', W.Problem('stage_capacity', '暂存空间不足。', 507))
        self.transfer('existing.txt', W.Problem('download_timeout', '稍后超时。', 504))
        rows, public, request = self.settle()
        self.assertEqual(request['resources'][0]['code'], 'stage_capacity')
        self.assertIn('暂存空间不足', public)
        self.assertNotIn('稍后超时', public)
        self.assertEqual((self.case.folder/'existing.txt').read_bytes(), b'original')

    def test_later_edit_cannot_claim_download_was_published(self):
        self.transfer('existing.txt', b'asset')
        view = project_task_view.lookup(self.session, self.case.rid)
        view.write('existing.txt', 0, b'other')
        rows, public, request = self.settle(verify=True)
        self.assertEqual((self.case.folder/'existing.txt').read_bytes(), b'other')
        self.assertEqual(request['resources'][0]['downloads'][0]['state'], 'superseded')
        self.assertIn('5 字节', public)
        self.assertIn('后续', public)

    def test_legacy_primary_directory_switch_does_not_hide_download_receipt(self):
        self.transfer('existing.txt', b'old private material')
        self.case.grant(self.case.rid, 'none')
        rows, public, request = self.settle()
        self.assertEqual(request['resources'][0]['downloads'][0]['bytes'], len(b'old private material'))
        self.assertEqual(request['resources'][0]['state'], 'published')
        self.assertIn('existing.txt', public)
        self.assertEqual((self.case.folder/'existing.txt').read_bytes(), b'old private material')

    def test_unrelated_check_does_not_replace_initial_blocker(self):
        self.transfer('existing.txt', W.Problem('stage_capacity', '暂存磁盘空间不足。', 507))
        view = project_task_view.lookup(self.session, self.case.rid)
        project_task_view.note_check(view, 'prior', dict(state='passed'), passed=True, check_key='test', exit_code=0)
        view.write('existing.txt', 0, b'incidental')
        rows, public, request = self.settle()
        self.assertEqual([row['state'] for row in rows], ['download_failed', 'published'])
        self.assertLess(public.index('暂存磁盘空间不足'), public.index('测试对应之前的暂存版本'))
        self.assertEqual((self.case.folder/'existing.txt').read_bytes(), b'incidental')

    def test_identical_download_and_different_failed_target_are_separate(self):
        self.transfer('bad.txt', W.Problem('download_network', '连接中断', 502))
        self.transfer('existing.txt', b'original')
        rows, public, request = self.settle()
        self.assertEqual([r['state'] for r in rows], ['download_failed', 'unchanged'])
        self.assertEqual(rows[1]['downloads'][0]['state'], 'unchanged')
        self.assertIn('8 字节', public)
        self.assertIn('bad.txt', public)
