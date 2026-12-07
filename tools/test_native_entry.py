"""Native/legacy entry separation at real entry and tool seams; no model network."""
import builtins
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
import importlib.util
import io
import itertools
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from loop import execution_policy as E
from loop.native_entry import NativeEntry, draft_registry, selected
from loop.provider import Interrupted, MockProvider, Msg
from loop.session import Session
from loop.tools import default_registry
from tools.test_l0_core_slimming import NativeToolsFixture, CORE, exposed


FORBIDDEN = {'loop.legacy_entry', 'loop.scoped_roles', 'loop.role_coordination',
             'loop.background_planning', 'loop.assistant_patches', 'loop.executor_workflow',
             'loop.delegations'}


def guard_legacy_imports(name, globals=None, locals=None, fromlist=(), level=0, *, allow=()):
    module = importlib.util.resolve_name('.' * level + name, globals['__package__']) if level else name
    targets = {module, *(module + '.' + item for item in (fromlist or ()) if item != '*')}
    blocked = targets & (FORBIDDEN - set(allow))
    if blocked:
        raise AssertionError('native route imported a legacy role: ' + repr(blocked))
    return ORIGINAL_IMPORT(name, globals, locals, fromlist, level)


ORIGINAL_IMPORT = builtins.__import__


class NativeEntryTests(NativeToolsFixture):
    def setUp(self):
        super().setUp()
        self.session.task_input = dict(self.session.task_input, kind='new')
        self.entry = NativeEntry(self.session, self.root, lambda: False)
        self.addCleanup(self.entry.close)

    def prepare(self, messages=None, contract=None, *, registry=None):
        self.reg = registry if registry is not None else default_registry(self.root)
        return self.entry.prepare(self.reg, 'BASE', 'BASE', self.session.task_input,
                                  messages, 'Original requirement', [('task', 'Original requirement')], contract)

    def test_old_flags_and_recovery_never_select_legacy_for_native_l0(self):
        for parallel, planner in itertools.product((False, True), repeat=2):
            config = E.runner_config(dict(E.defaults(), contextLimit=131072,
                parallelRoles=parallel, backgroundPlanner=planner))
            self.assertTrue(selected(config))
            self.assertEqual(config['contextLimit'], 131072)
        self.assertTrue(selected(dict(E.defaults(), subtaskId='a'*32)))
        self.assertTrue(selected(dict(E.defaults(), purpose='delegation_draft')))
        for config in (None, dict(E.defaults(), crew='l1'),
                       dict(E.defaults(), crew='l4', delegationId='a' * 32),
                       dict(E.defaults(), crew='l4', purpose='delegation_draft')):
            self.assertFalse(selected(config))

    def test_actual_native_install_and_final_reply_without_legacy_imports(self):
        provider = MockProvider([dict(text='Result and unverified scope.', finish_reason='stop')])
        with patch('builtins.__import__', side_effect=guard_legacy_imports):
            system, fragments, task, parts = self.prepare()
            self.assertEqual(exposed(self.reg), CORE)
            self.assertIsNone(self.reg.get('propose_delegation'))
            result = self.entry.run('Original requirement', provider, self.reg,
                lambda: dict(ok=False, why='not verified'), session=self.session,
                system=system, system_fragments=fragments, max_turns=0,
                ctx_limit=131072, task_message=Msg('user', task, context_parts=parts),
                should_stop=lambda: False)
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['final'], 'Result and unverified scope.')
        self.assertEqual(provider.i, 1)
        self.assertFalse(result.get('verify', {}).get('ok'))

    def test_ordinary_l0_hides_predeclared_draft_proposal(self):
        registry = default_registry(self.root, delegation_tools=True)
        self.assertIn('propose_delegation', exposed(registry))
        self.prepare(registry=registry)
        self.assertNotIn('propose_delegation', exposed(registry))

    def test_confirmed_delegation_registers_progress_without_worker_dispatch(self):
        self.assertIsNotNone(default_registry(self.root).get('create_subtask'))
        self.session.continuous_delegation = True
        registry = default_registry(self.root, delegation_tools=True, single_executor=True)
        with patch('loop.worker_plugins.install') as install_workers:
            self.prepare(registry=registry)
        install_workers.assert_not_called()
        self.assertIn('record_delegation_progress', exposed(registry))
        self.assertNotIn('propose_delegation', exposed(registry))
        self.assertIsNone(registry.get('create_subtask'))
        self.assertIsNone(registry.get('delegate_plugin_worker'))
        groups = registry.get('use_tool_group').parameters['properties']['group']['enum']
        self.assertNotIn('subtasks', groups)

    def test_native_draft_keeps_its_scoped_tools_and_finishes_without_execution_core(self):
        entry = NativeEntry(self.session, self.root, lambda: False, drafting=True)
        self.addCleanup(entry.close)
        provider = MockProvider([dict(text='Draft scope clarified.', finish_reason='stop')])
        draft_imports = partial(guard_legacy_imports, allow={'loop.delegations'})
        with patch('builtins.__import__', side_effect=draft_imports):
            registry = draft_registry(self.root)
            system, fragments, task, parts = entry.prepare(
                registry, 'BASE', 'BASE', self.session.task_input, None, 'Draft a proposal',
                [('task', 'Draft a proposal')], self.fixture.root / 'not-a-draft-agreement',
            )
            self.assertEqual(exposed(registry), {
                'ask_human', 'read_project_resource', 'read_project_activity', 'inspect_code',
                'search_project_code', 'read_check_output', 'read_action_evidence',
                'read_context_history', 'read_conversation_dialogue', 'read_memory_tree',
                'read_code_history', 'run_project_check', 'propose_delegation',
            })
            self.assertIsNone(entry.core)
            self.assertIn('待用户确认', system)
            result = entry.run(task, provider, registry, lambda: dict(ok=True),
                               session=self.session, system=system, system_fragments=fragments,
                               task_message=Msg('user', task, context_parts=parts))
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['final'], 'Draft scope clarified.')
        self.assertEqual(provider.i, 1)
        entry.settle(dict(status='paused', turns=1, why='boundary stop'))
        self.assertEqual(self.session.load()['status'], 'paused')
        self.assertEqual(self.session.events()[-1]['act'], 'end')

    def test_native_draft_checkpoint_stays_resumable_and_keeps_send_purpose(self):
        import os
        from loop import runtime

        directory = self.fixture.root / 'runs' / self.session.dir.name
        directory.mkdir(parents=True, exist_ok=True)
        runtime.register(directory, os.getpid())
        session = Session(directory)
        draft = dict(E.defaults(), purpose='delegation_draft')
        E.begin(session, draft, self.root, entry='native_l0')
        messages = [Msg('user', 'Draft the scope').dump(), Msg('assistant', 'Scope recorded.').dump()]
        session.save(status='paused', msgs=messages)
        state = session.load()
        config = E.checkpoint_config(session.dir, state)
        self.assertEqual(config['entry'], 'native_l0')
        self.assertTrue(E.native_draft_checkpoint(config))
        self.assertTrue(E.draft_session(session.dir))
        self.assertFalse(E.legacy_checkpoint(config))
        self.assertTrue(E.legacy_checkpoint(draft))
        self.assertEqual(E.for_send(session.dir.name, {'text': '继续'})['purpose'], 'delegation_draft')
        self.assertEqual(E.for_send(session.dir.name,
                                    {'text': '继续', 'purpose': 'execute'})['purpose'], 'execute')
        self.assertEqual(E.for_send(session.dir.name, {'text': 'Explain a different module.'})['purpose'], 'execute')
        self.assertEqual(session.load()['msgs'], messages)

    def test_managed_main_does_not_import_legacy_or_restore_its_wait(self):
        # Exercise bin/run-task itself, not just an entry adapter selected by a test.
        spec = importlib.util.spec_from_file_location('native_entry_main',
            Path(__file__).resolve().parents[1]/'bin/run-task.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        task = self.fixture.root/'native-task.md'
        task.write_text('Only provide a factual reply.', encoding='utf8')
        config = self.fixture.root/'native-execution.json'
        config.write_text(json.dumps(dict(E.defaults(), contextLimit=131072,
            parallelRoles=True, backgroundPlanner=True)), encoding='utf8')
        provider = MockProvider([dict(text='Fixed native completion.', finish_reason='stop')])
        provider.base_url, provider.model, provider.api_key = '', 'fixture', ''
        private_session = Session(self.fixture.root/'runs'/self.fixture.t['id'])
        private_session.save(status='paused', task=task.read_text(encoding='utf8'),
            msgs=[Msg('user', 'Only provide a factual reply.').dump()],
            roleWait=dict(role='reviewer', executorRun='old-executor', receipts=[], agreementVersion=None))
        import os
        previous = os.getcwd()
        try:
            with (patch('builtins.__import__', side_effect=guard_legacy_imports),
                  patch.object(module.PR, 'chain_from_env', return_value=provider),
                  patch.dict(os.environ, HARNESS_MODELS=str(self.fixture.root/'no-models'),
                             HARNESS_CREDS=str(self.fixture.root/'no-credentials')),
                  redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
                args = ['--resume', str(private_session.dir),
                    '--cwd', str(self.root), '--out', str(self.fixture.root/'answer.md'),
                    '--execution-config', config.read_text(encoding='utf8'), '--no-stream']
                with self.assertRaises(SystemExit) as removed:
                    module.main([*args, '--resume-role-run', 'a'*32])
                self.assertEqual(removed.exception.code, 2)
                self.assertEqual(provider.i, 0)
                result = module.main(args)
            self.assertEqual(result, 0)
            self.assertEqual(provider.i, 1)
            self.assertIsNone(private_session.load().get('roleWait'))
            events = [json.loads(line) for line in private_session.events_path.read_text('utf8').splitlines()]
            self.assertFalse(any(event.get('act') in {'role_recovery_request', 'benni'} for event in events))
        finally:
            os.chdir(previous)

    def test_resume_keeps_required_evidence_notice_with_original_id(self):
        self.session.task_input['kind'] = 'resume'
        messages = [Msg('user', 'Original requirement')]
        requirement = dict(id='required-original', text='Public entry remains compatible',
                           status='pending', needsRebind=True)
        with patch('loop.delivery_review.executor_gate', return_value=dict(requirements=[requirement])):
            self.prepare(messages)
        self.assertEqual(len(messages), 2)
        self.assertIn('required-original', messages[-1].content)
        self.assertIn('needsRebind', messages[-1].content)

    def test_unreadable_required_ledger_keeps_existing_refresh_instruction(self):
        self.session.task_input['kind'] = 'resume'
        with patch('loop.delivery_review.executor_gate', side_effect=OSError('unreadable')):
            system, fragments, _, _ = self.prepare([])
        self.assertIn('续接前请用 inspect_delivery', system)
        self.assertIn('续接前请用 inspect_delivery', fragments.render())

    def test_explicit_contract_text_survives_new_and_resumed_entry(self):
        folder = self.fixture.root/'explicit-contract'
        folder.mkdir()
        (folder/'done.json').write_text(json.dumps(dict(intent='User locked intent',
            planner_note='Observed setup issue')), encoding='utf8')
        _, _, task, parts = self.prepare(contract=folder)
        self.assertIn('User locked intent', task)
        self.assertEqual(parts[-1][0], 'agreement')
        messages = [Msg('user', 'Original requirement')]
        self.prepare(messages, folder)
        self.assertIn('User locked intent', messages[-1].content)
        self.assertNotIn('Observed setup issue', messages[-1].content)

    def test_boundary_stop_publishes_corrected_status_once(self):
        self.prepare()
        result = dict(status='paused', turns=3, why='boundary stop', verify=dict(ok=False))
        self.session.save(status='success')
        with patch.object(self.entry.core, 'finish', wraps=self.entry.core.finish) as finish:
            self.entry.settle(result)
            self.entry.settle(result)
        self.assertEqual(finish.call_count, 1)
        self.assertEqual(self.session.load()['status'], 'paused')

    def test_startup_interruption_preserves_checkpoint_without_role_dispatch(self):
        messages = [Msg('user', 'Original requirement')]
        result = self.entry.interrupted(Interrupted('user stopped'), messages, 'Original requirement')
        state = self.session.load()
        self.assertEqual(result['status'], 'paused')
        self.assertIsNone(state['roleWait'])
        events = [json.loads(line) for line in self.session.events_path.read_text('utf8').splitlines()]
        self.assertEqual(events[-1]['role'], 'executor')
        self.assertEqual(state['msgs'], [m.dump() for m in messages])
        self.assertEqual(self.entry.interrupt_errors, (Interrupted,))


if __name__ == '__main__':
    unittest.main()
