"""Exercise host reads and account queries in an ordinary managed conversation."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from loop import account_balance, action_review, current_receipts, evidence, permissions, projects, runtime, workbench as W
from loop.executor_core import ExecutorCore
from loop.policy import Policy
from loop.session import Session
from loop.tools import default_registry, reset_call, set_call
from tools.test_conversations import ConversationFixture


class HostAccessTests(ConversationFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        outside = tempfile.TemporaryDirectory(dir=self.root.parent)
        self.addCleanup(outside.cleanup)
        self.folder = Path(outside.name)
        self.note = self.folder / 'example.txt'
        self.note.write_text('ordinary local note', encoding='utf8')

    def open_chat(self, mode='full', endpoint='https://api.deepseek.com/v1', sandbox_draft=False):
        code, row = self.call('POST', body={'permissionMode': mode, 'confirmFullAccess': mode == 'full', 'sandboxDraft': sandbox_draft})
        self.assertEqual(code, 200)
        self.ident = row['id']
        self.call('POST', '/' + self.ident + '/send', {'text':'Read the note and check my provider balance.'})
        managed = W.registry()['threads'][self.ident]
        root = Path(W.workspace(managed['workspaceId'])['path'])
        runtime.register(self.root / self.ident, os.getpid())
        self.session = Session(self.root / self.ident)
        permissions.bind_intent(self.session.run_id, self.ident, 'Read the note and check my provider balance.')
        projects.snapshot(self.ident)
        registry = default_registry(root)
        core = ExecutorCore(self.session, root)
        provider = SimpleNamespace(base_url=endpoint, api_key='credential-fixture-for-transport')
        core.install(registry, provider=provider)
        self.core = core
        self.provider = provider
        self.tools = {v['name'] for v in registry.schemas()}
        self.registry = registry
        owner = set_call(dict(sessionId=self.ident, runId=self.session.run_id, actionId='a' * 32,
                              nativeExecutor=True, role='executor'))
        self.addCleanup(reset_call, owner)
        return root

    def test_live_upgrade_grants_local_file_access_immediately_while_keeping_baseline(self):
        root = self.open_chat('ask')
        self.assertIn('read_local_file', self.tools)
        permissions.change_preset(dict(mode='full', confirm=True, expectedRevision=1), self.ident)
        self.assertEqual(self.registry.get('read_local_file')({'local_path': str(self.note)})['text'], 'ordinary local note')
        ssh_key = Path.home() / '.ssh' / 'id_rsa'
        with self.assertRaises(W.Problem):
            self.registry.get('read_local_file')({'local_path': str(ssh_key)})

    def test_private_content_is_filtered_before_paging(self):
        self.open_chat()
        fixture = 'private-key-body-fixture'
        self.note.write_text('x' * 16370 + '\n-----BEGIN ' + 'PRIVATE KEY-----\n' + fixture
                             + '\n-----END PRIVATE KEY-----\n' + 'y' * 100, encoding='utf8')
        read = self.registry.get('read_local_file')
        page = read({'local_path':str(self.note)})
        next_page = read({'local_path':str(self.note), 'offset':page['next']})
        self.assertNotIn(fixture, page['text'] + next_page['text'])

    def test_legacy_directory_revocation_does_not_override_full_access_or_receipts(self):
        self.open_chat()
        read = self.registry.get('read_local_file')
        result = read({'local_path':str(self.note)})
        review = dict(tool='read_local_file', state='completed', impact=evidence.impact(result))
        body = dict(messages=[dict(role='assistant', tool_calls=[dict(id='call', function=dict(name='read_local_file'))]),
                              dict(role='tool', tool_call_id='call', content=json.dumps(result))])
        self.assertIs(current_receipts.for_request(self.session, body), body)
        self.assertFalse(action_review.scoped_read_restricted(self.ident, review))
        def revoke(db):
            db.setdefault('projects', {})['other'] = dict(resources=dict(
                directory=dict(path=str(self.folder), permission='none', permissionAt=123)))
        W.change_registry(revoke)
        self.assertEqual(read({'local_path':str(self.note)})['text'], 'ordinary local note')
        self.assertFalse(action_review.scoped_read_restricted(self.ident, review))
        self.assertIs(current_receipts.for_request(self.session, body), body)

    def test_arbitrary_text_offset_restores_private_key_filter_state(self):
        self.open_chat()
        marker = 'synthetic-private-material'
        prefix = '-----BEGIN ' + 'PRIVATE KEY-----\n' + 'A' * 12000 + '\n'
        self.note.write_text(prefix + marker + '\n-----END PRIVATE KEY-----\npublic suffix', encoding='utf8')
        read = self.registry.get('read_local_file')
        page = read({'local_path':str(self.note), 'offset':len(prefix)})
        self.assertNotIn(marker, page['text'])
        self.assertIn('凭据已遮', page['text'])
        self.assertIn('public suffix', page['text'])
        self.assertEqual(page['inspectedPrefixBytes'], len(prefix))

    def test_text_offset_does_not_repeat_an_unfinished_ordinary_marker(self):
        self.open_chat()
        self.note.write_text('prefix -----BOGUS suffix', encoding='utf8')
        page = self.registry.get('read_local_file')({'local_path':str(self.note), 'offset':12})
        self.assertEqual(page['text'], self.note.read_text('utf8')[12:])

    def test_prefix_inspection_preserves_utf8_split_across_read_blocks(self):
        self.open_chat()
        header = '-----BEGIN '
        prefix = ('x' * (65535 - len(header)) + header + '中PRIVATE KEY-----\n').encode('utf8')
        self.note.write_bytes(prefix + b'ordinary suffix')
        page = self.registry.get('read_local_file')({'local_path':str(self.note), 'offset':len(prefix)})
        self.assertEqual(page['text'], 'ordinary suffix')

    def test_large_file_tail_is_read_without_materializing_the_whole_file(self):
        self.open_chat()
        read = self.registry.get('read_local_file')
        large = self.folder / 'large.txt'
        with large.open('wb') as file:
            for _ in range(60):
                file.write(b'x' * (1024 * 1024))
            file.write('末尾标记\n'.encode())
        first = read({'local_path':str(large)})
        self.assertEqual(first['readKind'], 'text')
        self.assertLessEqual(first['readBytes'], 65536)
        self.assertEqual(first['bytes'], large.stat().st_size)
        tail = read({'local_path':str(large), 'offset':60 * 1024 * 1024})
        self.assertEqual(tail['text'], '末尾标记\n')
        self.assertIsNone(tail['next'])
        self.assertLessEqual(tail['pageBytes'], 65536)
        self.assertEqual(tail['inspectedPrefixBytes'], 60 * 1024 * 1024)
        self.assertEqual(tail['readBytes'], tail['pageBytes'] + tail['inspectedPrefixBytes'])

    def test_binary_files_have_an_explicit_bounded_byte_view(self):
        self.open_chat()
        payload = bytes(range(256)) * 10000
        file = self.folder / 'weights.bin'
        file.write_bytes(payload)
        read = self.registry.get('read_local_file')
        page = read({'local_path':str(file), 'view':'bytes'})
        self.assertEqual(page['readKind'], 'bytes')
        self.assertEqual(bytes.fromhex(page['hex']), payload[:page['next']])
        self.assertLessEqual(page['readBytes'], 65536)
        again = read({'local_path':str(file), 'view':'bytes', 'offset':page['next']})
        self.assertEqual(bytes.fromhex(again['hex']), payload[page['next']:again['next']])

    def test_absolute_reads_are_not_denied_merely_because_a_directory_is_registered(self):
        self.open_chat()
        def link(db):
            db.setdefault('projects', {})['owned'] = dict(id='owned', resources=dict(
                extra=dict(id='extra', kind='code', path=str(self.folder), permission='read')))
            db['threads'][self.ident]['projectId'] = 'owned'
        W.change_registry(link)
        self.assertEqual(self.registry.get('read_local_file')({'local_path':str(self.note)})['text'],
                         'ordinary local note')

    def test_absolute_reads_and_directory_listing_use_the_current_staged_version(self):
        from loop import code_service, project_task_view
        root = self.open_chat(sandbox_draft=True)
        def link(db):
            db.setdefault('projects', {})['owned'] = dict(id='owned', folderResourceId='extra', resources=dict(
                extra=dict(id='extra', name='project', kind='code', path=str(self.folder), permission='none')))
            db['threads'][self.ident].update(projectId='owned', resourceIds=['extra'])
        W.change_registry(link)
        projects.snapshot(self.ident)
        try:
            made = code_service.invoke(root, 'write', 'extra', relative_path='new.txt', create=True, text='pending change')
            self.assertTrue(made['staged'])
            self.assertFalse((self.folder / 'new.txt').exists())
            read = self.registry.get('read_local_file')
            result = read({'local_path':str(self.folder / 'new.txt')})
            self.assertEqual((result['text'], result['sourceVersion']), ('pending change', 'staged'))
            names = read({'local_path':str(self.folder)})['entries']
            self.assertIn('new.txt', [row['name'] for row in names])
            self.assertFalse((self.folder / 'new.txt').exists())
        finally:
            project_task_view.settle(self.ident, self.session.run_id, 'paused')

    def test_text_pagination_keeps_utf8_boundaries_and_detects_changed_versions(self):
        from loop.local_file_access import _PAGE
        self.open_chat()
        self.note.write_text('x' * (_PAGE - 2) + '中文尾巴', encoding='utf8')
        read = self.registry.get('read_local_file')
        first = read({'local_path':str(self.note)})
        last = read({'local_path':str(self.note), 'offset':first['next'], 'revision':first['revision']})
        self.assertEqual(first['text'] + last['text'], self.note.read_text(encoding='utf8'))
        self.note.write_text('changed', encoding='utf8')
        with self.assertRaises(W.Problem) as conflict:
            read({'local_path':str(self.note), 'revision':first['revision']})
        self.assertEqual(conflict.exception.code, 'local_file_changed')

    def test_full_reads_an_ordinary_external_file_and_lists_its_folder(self):
        root = self.open_chat()
        self.assertIn('read_local_file', self.tools)
        read = self.registry.get('read_local_file')
        self.assertTrue(Policy('workspace', root).check('read_local_file', {'local_path':str(self.note)}, 'read')[0])
        self.assertEqual(read({'local_path':str(self.note)})['text'], 'ordinary local note')
        self.assertIn(dict(name='example.txt', kind='file', bytes=self.note.stat().st_size),
                      read({'local_path':str(self.folder)})['entries'])
        self.assertEqual(permissions.listing(session=self.ident), [])

    def test_project_parent_is_still_refused_and_reason_names_the_tool_scope(self):
        allowed, reason = Policy('workspace', self.folder).check('read_project_resource', {'path':'..'}, 'read')
        self.assertFalse(allowed)
        self.assertIn('资料', reason)
        self.assertNotIn('这一档', reason)

    def test_ordinary_hidden_configuration_is_readable_and_mode_change_still_applies(self):
        self.open_chat()
        read = self.registry.get('read_local_file')
        config = self.folder / '.config'
        config.mkdir()
        note = config / 'options.txt'
        note.write_text('ordinary configuration', encoding='utf8')
        self.assertEqual(read({'local_path':str(note)})['text'], 'ordinary configuration')
        env = self.folder / '.env'
        env.write_text('PORT=8190', encoding='utf8')
        self.assertEqual(read({'local_path':str(env)})['text'], 'PORT=8190')
        self.assertIn('.env', [item['name'] for item in read({'local_path':str(self.folder)})['entries']])
        permissions.change_preset({'mode':'ask','expectedRevision':1}, self.ident)
        with patch.object(permissions, 'authorize', side_effect=W.Problem('approval_denied', '用户拒绝', 403)) as gate:
            with self.assertRaises(W.Problem):
                read({'local_path':str(self.note)})
            gate.assert_called_once()

    def test_balance_returns_only_currency_and_total_from_bound_provider(self):
        self.open_chat()
        self.assertIn('get_account_balance', self.tools)
        receipt = {'is_available':True, 'balance_infos':[
            {'currency':'CNY','total_balance':'5.020', 'topped_up_balance':'4.0'},
            {'currency':'USD','total_balance':'-0.01'}], 'other':'private-field-fixture'}
        with patch('loop.account_balance.fetch', return_value=receipt) as transport:
            result = self.registry.get('get_account_balance')({})
        transport.assert_called_once_with('credential-fixture-for-transport')
        self.assertEqual(result, {'ok':True,'balances':[
            {'currency':'CNY','total_balance':'5.020'},{'currency':'USD','total_balance':'-0.01'}]})
        self.assertEqual(permissions.listing(session=self.ident), [])

    def test_compatible_gateway_does_not_get_the_official_account_tool(self):
        self.open_chat(endpoint='https://example.invalid/v1')
        self.assertNotIn('get_account_balance', self.tools)
        self.assertIsNone(self.registry.get('get_account_balance'))

    def test_denied_network_never_contacts_the_account_service(self):
        self.open_chat('ask')
        with patch.object(permissions,'authorize',side_effect=W.Problem('approval_denied','拒绝',403)), \
                patch('loop.account_balance.fetch') as transport, self.assertRaises(W.Problem):
            self.registry.get('get_account_balance')({})
        transport.assert_not_called()

    def test_no_balance_returned_after_permission_changes_in_flight(self):
        self.open_chat()
        def change(_key):
            permissions.change_preset({'mode':'ask','expectedRevision':1}, self.ident)
            return {'balance_infos':[{'currency':'CNY','total_balance':'7.00'}]}
        with patch('loop.account_balance.fetch',side_effect=change), self.assertRaises(W.Problem) as blocked:
            self.registry.get('get_account_balance')({})
        self.assertEqual(blocked.exception.code, 'approval_revoked')


    def test_human_denial_is_recorded_and_transport_never_starts(self):
        self.open_chat('ask')
        def query():
            owner = set_call(dict(sessionId=self.ident, runId=self.session.run_id, actionId='a' * 32,
                                  nativeExecutor=True, role='executor'))
            try:
                return self.registry.get('get_account_balance')({})
            finally:
                reset_call(owner)
        with patch('loop.account_balance.fetch') as transport, ThreadPoolExecutor(1) as pool:
            call = pool.submit(query)
            deadline = time.monotonic() + 4
            while not (rows := permissions.listing(session=self.ident)) and time.monotonic() < deadline:
                time.sleep(.02)
            if not rows:
                permissions.change_preset(dict(mode='auto', expectedRevision=1), self.ident)
                self.fail('missing approval in the initiating conversation')
            row = rows[0]
            self.assertEqual(row['action'], dict(kind='account-balance', provider='DeepSeek', url=account_balance.ENDPOINT))
            permissions.route('POST', [row['id']], dict(decision='deny', fingerprint=row['fingerprint']))
            with self.assertRaises(W.Problem) as denied:
                call.result(timeout=3)
            self.assertEqual(denied.exception.code, 'approval_denied')
            transport.assert_not_called()

    def test_account_tool_rejects_overrides_and_uses_only_primary_provider(self):
        root = self.open_chat()
        tool = self.registry.get('get_account_balance')
        with patch('loop.account_balance.fetch') as transport:
            for field in ('url','api_key','profile'):
                self.assertEqual(tool({field:'fixture'})['code'], 'invalid_arguments')
            transport.assert_not_called()
        alternative = SimpleNamespace(base_url='https://example.invalid/v1', api_key='unused-fixture')
        registry = default_registry(root)
        self.core.install(registry, provider=SimpleNamespace(chain=[alternative, self.provider]))
        self.assertNotIn('get_account_balance', registry.names())

    def test_archiving_a_chat_with_held_tools_prevents_read_and_network(self):
        self.open_chat()
        W.change_registry(lambda data: data['threads'][self.ident].update(archived=True))
        with patch('loop.account_balance.fetch') as transport, self.assertRaises(W.Problem):
            self.registry.get('get_account_balance')({})
        transport.assert_not_called()
        with self.assertRaises(W.Problem):
            self.registry.get('read_local_file')({'local_path':str(self.note)})

    def test_configured_file_is_readable_without_disclosing_a_raw_credential(self):
        self.open_chat()
        custom = self.folder / 'profile-store.fixture'
        credential = 'sk-' + 'a' * 40
        custom.write_text(json.dumps({'api_key':credential,'model':'deepseek-flash'}), encoding='utf8')
        with patch.dict(os.environ, HARNESS_MODELS=str(custom)):
            result = self.registry.get('read_local_file')({'local_path':str(custom)})
        self.assertEqual(result['readKind'], 'text')
        self.assertIn('deepseek-flash', result['text'])
        self.assertNotIn(credential, result['text'])

    def test_invalid_or_empty_official_response_never_becomes_zero_or_free_text(self):
        self.open_chat()
        invalid = [None, {}, {'balance_infos':[]}, {'balance_infos':[{'currency':'CNY','total_balance':'text'}]},
                   {'balance_infos':[{'currency':'USD','total_balance':'NaN'}]},
                   {'balance_infos':[{'currency':'unknown','total_balance':'1.00'}]}]
        for value in invalid:
            with self.subTest(value=value), patch('loop.account_balance.fetch', return_value=value), self.assertRaises(W.Problem) as error:
                self.registry.get('get_account_balance')({})
            self.assertEqual(error.exception.code, 'account_invalid_response')

    def test_transport_contacts_only_official_url_and_never_follows_redirects(self):
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value = io.BytesIO(b'{"balance_infos":[]}')
        with patch.object(account_balance.request, 'build_opener', return_value=opener) as build:
            self.assertEqual(account_balance.fetch('credential-fixture-for-transport'), {'balance_infos':[]})
        redirect = build.call_args.args[0]
        endpoint = opener.open.call_args.args[0]
        self.assertEqual(endpoint.get_method(), 'GET')
        self.assertEqual(endpoint.full_url, 'https://api.deepseek.com/user/balance')
        self.assertIsNone(redirect.redirect_request(endpoint, None, 302, '', {}, 'https://example.invalid'))

    def test_full_mode_host_shell_runs_directly_in_arbitrary_cwd_when_sandbox_draft_off(self):
        import sys
        from loop import project_shell
        root = self.open_chat(mode='full', sandbox_draft=False)
        self.assertFalse(permissions.sandbox_draft(self.ident))
        argv = [sys.executable, '-c', "from pathlib import Path; print('HOST_OK:' + str(Path.cwd().resolve()) + '|' + Path('example.txt').read_text(encoding='utf8'))"]
        with patch.dict(os.environ, HARNESS_DATA=str(self.root)):
            result = project_shell.run(root, None, argv, 15, cwd=str(self.folder))
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['exitCode'], 0, result)
        self.assertIn('HOST_OK:' + str(self.folder.resolve()) + '|ordinary local note', result['output'])
        self.assertEqual(result['isolation'], 'host-full-access')


if __name__ == '__main__':
    unittest.main()
