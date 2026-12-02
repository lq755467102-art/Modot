import copy
import json
import os
import time
import unittest
import urllib.error
import uuid
from unittest.mock import patch

from loop import agent_gateway, check_sessions, code_service as code, workbench
from loop.native_entry import NativeEntry
from loop.provider import Interrupted, MockProvider, Msg, OpenAICompatProvider
from loop.session import Session
from loop.task_input import bind
from loop.tools import current_call, current_stop, default_registry
from tools.test_l0_core_slimming import NativeToolsFixture


def failed_check():
    return dict(status='incomplete', resources=[
        dict(resourceId='code', revision='current', status='incomplete',
             checks=[dict(operationId='check-red', actionId='action-red', status='failed',
                          purpose='acceptance', replaced=False, environmentBlocker=None)],
             pending=[dict(operationId='check-red', revision='current', status='failed',
                           diagnostics=dict(firstFailure=dict(text='AssertionError: stalled at 100')))])])


class CompletionReviewTests(NativeToolsFixture):
    def setUp(self):
        super().setUp()
        self.session.task_input['kind'] = 'new'
        self.entry = NativeEntry(self.session, self.root, lambda: False)
        self.addCleanup(self.entry.close)
        self.registry = default_registry(self.root)
        self.entry.prepare(self.registry, 'BASE', 'BASE', self.session.task_input,
                           None, 'Repair the checkout', [('task', 'Repair the checkout')], None)
        self.review = patch.dict('os.environ', HARNESS_L0_COMPLETION_REVIEW='1')
        self.review.start()
        self.addCleanup(self.review.stop)

    def run_task(self, script, provider=None, **options):
        provider = provider or MockProvider(script)
        result = self.entry.run('Repair the checkout', provider, self.registry,
                                lambda: dict(ok=True), session=self.session, **options)
        return result, provider.i

    def resume_attempt(self, run_id, kind='resume'):
        saved = self.session.load()
        resumed = bind(self.session.task_input, kind, run_id, saved)
        self.session = Session(self.session.dir)
        self.session.task_input = resumed
        self.session.save(taskInput=resumed, run_id=run_id, status='running')
        self.entry = NativeEntry(self.session, self.root, lambda: False)
        self.addCleanup(self.entry.close)
        self.registry = default_registry(self.root)
        messages = [Msg.load(msg) for msg in saved['msgs']]
        self.entry.prepare(self.registry, 'BASE', 'BASE', resumed, messages,
                           'Repair the checkout', [('task', 'Repair the checkout')], None)
        return messages

    def test_current_failure_gets_one_review_before_final_answer(self):
        provider = MockProvider([dict(text='First draft'), dict(text='Known failure remains')])
        with patch('loop.code_service.executor_verification', return_value=failed_check()):
            result, calls = self.run_task([], provider=provider)
        self.assertEqual(calls, 2)
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['final'], 'Known failure remains')
        self.assertEqual([e['text'] for e in result['actions'] if e['act'] == 'say'],
                         ['Known failure remains'])
        review = [e for e in result['actions'] if e['act'] == 'completion_review']
        self.assertEqual([e['status'] for e in review], ['started', 'finished'])
        self.assertEqual(review[-1]['modelRequests'], 1)
        self.assertEqual(review[0]['failures'][0]['operationId'], 'check-red')
        self.assertIn('AssertionError: stalled at 100', '\n'.join(provider.seen[1]['texts']))

    def test_unmet_required_evidence_cannot_be_published_as_a_pass(self):
        from loop import delivery_review

        self.session.save(taskInput=self.session.task_input)
        requirement = '保留公共入口的兼容输出'
        revision = delivery_review.load(delivery_review.storage(self.session.dir.name)[0])['revision']
        status, registered = self.fixture.call('POST', '/' + self.session.dir.name + '/delivery', dict(
            id=uuid.uuid4().hex, operation='requirement', expectedRevision=revision,
            text=requirement, required=True, target=dict(kind='code', id=self.fixture.r['id'])))
        self.assertEqual(status, 200, registered)
        false_claim = '所有必验项已通过'
        with patch('loop.code_service.executor_verification', return_value=failed_check()):
            result, calls = self.run_task([dict(text=false_claim), dict(text=false_claim)])
        self.assertEqual(calls, 2)
        self.assertFalse(result['verify']['acceptance']['ok'])
        public, = [event['text'] for event in self.session.events() if event.get('roleSummary')]
        self.assertIn(requirement, public)
        self.assertNotIn(false_claim, public)
        self.assertEqual(result['final'], public)

    def test_required_evidence_also_gates_the_reply_when_review_is_skipped(self):
        acceptance = dict(ok=False, requirements=[
            dict(id='compatibility', text='保留兼容入口', status='failed', target=None)])
        with (patch.object(code, 'executor_verification', return_value=None),
              patch('loop.delivery_review.executor_gate', return_value=acceptance)):
            result, calls = self.run_task([dict(text='所有必验项已通过')])
        self.assertEqual(calls, 1)
        self.assertFalse(result['verify']['acceptance']['ok'])
        public, = [event['text'] for event in self.session.events() if event.get('roleSummary')]
        self.assertIn('保留兼容入口', public)
        self.assertNotIn('所有必验项已通过', public)

    def test_budget_is_charged_before_each_check_and_publish_only_once(self):
        check = self.registry.get('run_project_check')
        scripts = []

        def execute(**args):
            scripts.append(args['script'])
            return dict(ok=True, verification=dict(status='passed'))

        check.fn = execute
        first = dict(tool='run_project_check', args=dict(resource_id=self.fixture.r['id'], script='print(1)'))
        second = dict(tool='run_project_check', args=dict(resource_id=self.fixture.r['id'], script='print(2)'))
        with patch('loop.code_service.executor_verification', return_value=failed_check()):
            result, calls = self.run_task([dict(text='First draft'), first, second])
        self.assertEqual(calls, 3)
        self.assertEqual(scripts, ['print(1)'])
        self.assertEqual(result['status'], 'success')
        self.assertIn('First draft', result['final'])
        self.assertEqual(len([e for e in result['actions'] if e['act'] == 'say' and e.get('roleSummary')]), 1)
        review = next(e for e in result['actions'] if e['act'] == 'completion_review' and e['status'] == 'finished')
        self.assertEqual((review['modelRequests'], review['checkRequests']), (2, 1))
        self.assertEqual(review['verification']['codeChecks']['status'], 'incomplete')

    def seed_passed_command(self, *, environment_id=None, background=False):
        argv = ['python', '-m', 'unittest', 'test_calc']
        workspace = self.fixture.ws
        workbench.safe_git(workspace, ['switch', '-c', 'agent/review-reuse'])
        revision = workbench.current_revision(workspace)
        task = self.session.task_input
        run_id = 'a' * 32
        op = dict(
            id='existing-pass', operation='check', state='completed', resourceId=self.fixture.r['id'],
            workspaceId=workspace['id'], beforeRevision=revision, backgroundCheck=background, source=dict(
                sessionId=self.session.dir.name,
                actionId='existing-action', runId=run_id, role='executor', nativeExecutor=True,
                logicalTaskId=task['id'], demandRevision=task['revision']),
            target=dict(argv=argv, environment='test-environment', purpose='acceptance',
                        environment_id=environment_id),
            result=dict(verification=dict(status='passed', revision=revision), execution=dict(
                executed=True, state='completed', exitCode=0, sourceRevision=revision, sourceRevisionAfter=revision),
                diagnostics=dict(testReport=dict(state='passed', counts=dict(passed=1))),
                assessment=dict(testCounts=dict(passed=1))))
        code.record(self.session.dir.name, op)
        return op

    def test_same_check_returns_current_receipt_without_starting_a_check(self):
        op = self.seed_passed_command()
        argv, run_id = op['target']['argv'], op['source']['runId']
        check = dict(tool='run_project_check', args=dict(resource_id=self.fixture.r['id'], argv=argv))
        provider = MockProvider([dict(text='Deliverable and independent result'), check, dict(text='Checked draft')])
        with (patch.object(self.session, 'owned_run_id', return_value=run_id),
              patch('loop.code_service.executor_verification', return_value=failed_check()),
              patch('loop.code_service.check_environment', return_value='test-environment'),
              patch.object(self.registry.get('run_project_check'), 'fn', return_value=dict(ok=True)) as execute):
            result, calls = self.run_task([], provider=provider)
        execute.assert_not_called()
        self.assertEqual(calls, 3)
        self.assertIn('existing-pass', '\n'.join(provider.seen[-1]['texts']))
        review = next(e for e in result['actions'] if e['act'] == 'completion_review' and e['status'] == 'finished')
        self.assertEqual(review['checkRequests'], 0)
        reuse = next(e for e in result['actions'] if (e.get('impact') or {}).get('reused'))
        self.assertEqual(reuse['impact'], dict(reused=True, operationId='existing-pass', evidenceActionId='existing-action'))

    def test_same_environment_id_does_not_prove_prepared_inputs_unchanged(self):
        env_id = 'e' * 32
        op = self.seed_passed_command(environment_id=env_id)
        argv, run_id = op['target']['argv'], op['source']['runId']
        check = dict(tool='run_project_check', args=dict(
            resource_id=self.fixture.r['id'], argv=argv, environment_id=env_id))
        provider = MockProvider([dict(text='First draft'), check, dict(text='Rechecked prepared input')])
        with (patch.object(self.session, 'owned_run_id', return_value=run_id),
              patch.object(code, 'executor_verification', return_value=failed_check()),
              patch.object(code, 'check_environment', return_value='test-environment'),
              patch.object(self.registry.get('run_project_check'), 'fn', return_value=dict(
                  ok=False, verification=dict(status='failed'), text='Prepared input was replaced')) as execute):
            result, _ = self.run_task([], provider=provider)
        execute.assert_called_once_with(resource_id=self.fixture.r['id'], argv=argv, environment_id=env_id, timeout=30)
        self.assertIn('Prepared input was replaced', '\n'.join(provider.seen[-1]['texts']))
        self.assertFalse(any((event.get('impact') or {}).get('reused') for event in result['actions']))

    def test_newer_same_command_assertion_failure_is_not_hidden_by_previous_pass(self):
        op = self.seed_passed_command()
        op['id'] = 'later-failure'
        op['source']['actionId'] = 'later-action'
        op['result']['verification'].update(status='failed', reason='assertion_failed')
        op['result']['diagnostics']['testReport'] = dict(state='failed', counts=dict(failed=1))
        code.record(self.session.dir.name, op)
        argv, run_id = op['target']['argv'], op['source']['runId']
        check = dict(tool='run_project_check', args=dict(resource_id=self.fixture.r['id'], argv=argv))
        with (patch.object(self.session, 'owned_run_id', return_value=run_id),
              patch('loop.code_service.check_environment', return_value='test-environment'),
              patch.object(self.registry.get('run_project_check'), 'fn', return_value=dict(ok=True)) as execute):
            result, _ = self.run_task([dict(text='Deliverable'), check, dict(text='Assertion still needs evidence')])
        execute.assert_called_once()
        cases = result['verify']['codeChecks']['resources'][0]['checks']
        self.assertEqual([(item['operationId'], item['exitCode'], item['status']) for item in cases],
                         [('later-failure', 0, 'failed')])
        self.assertFalse(result['verify']['ok'])

    def test_fresh_check_uses_ordinary_execution_even_with_matching_pass(self):
        op = self.seed_passed_command()
        argv, run_id = op['target']['argv'], op['source']['runId']
        check = dict(tool='run_project_check', args=dict(resource_id=self.fixture.r['id'], argv=argv, fresh=True))
        with (patch.object(self.session, 'owned_run_id', return_value=run_id),
              patch.object(code, 'executor_verification', return_value=failed_check()),
              patch.object(code, 'check_environment', return_value='test-environment'),
              patch.object(self.registry.get('run_project_check'), 'fn', return_value=dict(ok=True)) as execute):
            result, _ = self.run_task([dict(text='Original'), check, dict(text='Reviewed')])
        execute.assert_called_once_with(resource_id=self.fixture.r['id'], argv=argv, timeout=30)
        review = next(e for e in result['actions'] if e['act'] == 'completion_review' and e['status'] == 'finished')
        self.assertEqual(review['checkRequests'], 1)

    def test_model_budget_waits_for_an_accepted_check_before_publishing(self):
        observations = []
        resource_id = self.fixture.r['id']

        def start(**args):
            operation_id = check_sessions.operation_identity(current_call())
            observations.append(('start', operation_id))
            return dict(ok=True, background=True, operationId=operation_id,
                        execution=dict(state='starting', exitCode=None))

        def host(operation, **args):
            self.assertEqual(operation, 'check-settle')
            reference, = args['checks']
            self.assertEqual(reference['resourceId'], resource_id)
            self.assertEqual(observations, [('start', reference['operationId'])])
            self.assertFalse(any(e.get('roleSummary') for e in self.session.events()))
            self.assertGreater(current_call()['completionReviewDeadline'], time.monotonic())
            observations.append(('settled', reference['operationId']))
            return dict(reason='settled', checks=[dict(**reference, status='passed')])

        def summary(*args, **kwargs):
            value = failed_check()
            if observations and observations[-1][0] == 'settled':
                value['resources'][0]['checks'].append(dict(
                    operationId=observations[-1][1], status='passed', purpose='acceptance'))
            return value

        self.registry.get('run_project_check').fn = start
        steps = [dict(text='Candidate summary with coverage'),
                 dict(tool='run_project_check', args=dict(resource_id=resource_id, script='print(1)')),
                 dict(tool='inspect_code', args=dict(resource_id=resource_id, relative_path='calc.py'))]
        with (patch.dict('os.environ', HARNESS_AGENT_URL='http://fixture.invalid'),
              patch.object(agent_gateway, '_request', side_effect=host),
              patch.object(code, 'executor_verification', side_effect=summary)):
            result, calls = self.run_task(steps)
        self.assertEqual(calls, 3)
        self.assertEqual([event for event, _ in observations], ['start', 'settled'])
        self.assertEqual(observations[0][1], observations[1][1])
        self.assertIn('Candidate summary with coverage', result['final'])
        self.assertEqual(sum(bool(e.get('roleSummary')) for e in result['actions']), 1)
        self.assertEqual(result['verify']['codeChecks']['resources'][0]['checks'][-1]['status'], 'passed')

    def test_definitive_rejection_does_not_become_an_unknown_operation(self):
        self.registry.get('run_project_check').fn = (
            lambda **kwargs: dict(ok=False, code='invalid_arguments', error='Invalid fixture'))
        step = dict(tool='run_project_check', args=dict(resource_id=self.fixture.r['id'], script='print(1)'))
        with (patch.dict('os.environ', HARNESS_AGENT_URL='http://fixture.invalid'),
              patch.object(agent_gateway, '_request') as host,
              patch.object(code, 'executor_verification', return_value=failed_check())):
            result, calls = self.run_task([dict(text='Draft'), step, dict(text='Original failure remains')])
        host.assert_not_called()
        self.assertEqual(calls, 3)
        self.assertEqual(result['final'], 'Original failure remains')
        self.assertFalse(any(e['act'] == 'completion_review_wait' for e in result['actions']))

    def test_correction_arriving_during_check_wait_prevents_the_stale_reply(self):
        accepted = dict()

        def start(**kwargs):
            accepted['id'] = check_sessions.operation_identity(current_call())
            return dict(ok=True, background=True, operationId=accepted['id'],
                        execution=dict(state='starting', exitCode=None))

        def settle(operation, **args):
            accepted['correction'] = True
            return dict(reason='settled', checks=[dict(args['checks'][0], status='passed')])

        def deliver(session, msgs, run_id, turn):
            if accepted.pop('correction', False):
                msgs.append(Msg('user', 'New correction that needs to be addressed'))
                return 1
            return 0

        self.registry.get('run_project_check').fn = start
        step = dict(tool='run_project_check', args=dict(resource_id=self.fixture.r['id'], script='print(1)'))
        with (patch.dict('os.environ', HARNESS_AGENT_URL='http://fixture.invalid'),
              patch.object(agent_gateway, '_request', side_effect=settle),
              patch('loop.corrections.deliver', side_effect=deliver),
              patch.object(code, 'executor_verification', return_value=failed_check())):
            result, calls = self.run_task([dict(text='Draft'), step, dict(text='Reply before correction')])
        self.assertEqual(calls, 3)
        self.assertEqual(result['status'], 'paused')
        self.assertFalse(any(e.get('roleSummary') for e in self.session.events()))
        self.assertTrue(any(row.get('content') == 'New correction that needs to be addressed'
                            for row in self.session.load()['msgs']))

    def test_only_actionable_current_delivery_failures_trigger(self):
        for change in (None, dict(status='passed'), dict(status='stale'), dict(status='running'),
                       dict(purpose='exploration'), dict(replaced=True), dict(environmentBlocker='permission')):
            with self.subTest(change=change):
                checks = copy.deepcopy(failed_check()) if change else None
                if checks:
                    checks['resources'][0]['checks'][0].update(change)
                with patch('loop.code_service.executor_verification', return_value=checks):
                    result, calls = self.run_task([dict(text='Summary')])
                self.assertEqual(calls, 1)
                self.assertEqual(result['final'], 'Summary')
                self.assertEqual([e['status'] for e in result['actions'] if e['act'] == 'completion_review'],
                                 ['skipped'])

    def test_disabled_preserves_single_original_answer(self):
        with (patch.dict('os.environ', HARNESS_L0_COMPLETION_REVIEW='0'),
              patch('loop.code_service.executor_verification', return_value=failed_check())):
            result, calls = self.run_task([dict(text='Original summary')])
        self.assertEqual(calls, 1)
        self.assertEqual(result['final'], 'Original summary')
        self.assertFalse(any(e['act'] == 'completion_review' for e in result['actions']))

    def test_original_turn_limit_is_respected(self):
        with patch('loop.code_service.executor_verification', return_value=failed_check()):
            result, calls = self.run_task([dict(text='Summary')], max_turns=1)
        self.assertEqual(calls, 1)
        self.assertEqual(result['status'], 'success')
        self.assertTrue(any(e.get('reason') == 'run_budget' and e['act'] == 'completion_review'
                            for e in result['actions']))

    def test_review_deadline_interrupts_an_in_flight_check(self):
        started = []

        def execute(**args):
            started.append(True)
            while not current_stop()():
                time.sleep(.01)
            return dict(ok=False, verification=dict(status='failed'))

        self.registry.get('run_project_check').fn = execute
        step = dict(tool='run_project_check', args=dict(resource_id=self.fixture.r['id'], script='print(1)'))
        with (patch('loop.completion_review.MAX_SECONDS', .5),
              patch('loop.code_service.executor_verification', return_value=failed_check())):
            result, calls = self.run_task([dict(text='First draft'), step])
        self.assertEqual(calls, 2)
        self.assertEqual(started, [True])
        self.assertEqual(result['status'], 'success')
        receipt = next(e for e in result['actions'] if e['act'] == 'completion_review' and e['status'] == 'finished')
        self.assertEqual(receipt['reason'], 'deadline')
        self.assertEqual(receipt['checkRequests'], 1)

    def test_review_deadline_also_bounds_ordinary_child_join(self):
        provider = MockProvider([dict(text='First draft'), dict(text='Proposed final')])
        waits = []

        def join(session, should_stop=None, cancel_pending=False, timeout=None, **options):
            if provider.i < 2:
                return None
            self.assertIsNotNone(timeout, 'Waiting for a child must use the active review deadline')
            waits.append((timeout, cancel_pending))
            time.sleep(timeout + .001)
            return dict(unknown=True, tasks=[], notice='Child is still running')

        with (patch('loop.subtasks.join', side_effect=join),
              patch('loop.completion_review.MAX_SECONDS', .25),
              patch('loop.code_service.executor_verification', return_value=failed_check())):
            result, calls = self.run_task([], provider=provider)
        self.assertEqual(calls, 2)
        self.assertEqual(result['status'], 'needs_human')
        self.assertGreater(waits[0][0], 0)
        self.assertLessEqual(waits[0][0], .25)
        self.assertEqual(waits[-1], (0, True))
        receipt = next(e for e in result['actions'] if e['act'] == 'completion_review' and e['status'] == 'finished')
        self.assertEqual(receipt['reason'], 'deadline')
        self.assertEqual(receipt['modelRequests'], 1)

    def test_user_stop_overrides_review_exit(self):
        stopped = False

        class StopDuringReview(MockProvider):
            def chat(self, messages, tools, should_stop=None):
                nonlocal stopped
                if self.i:
                    stopped = True
                    raise Interrupted()
                return super().chat(messages, tools, should_stop=should_stop)

        with patch('loop.code_service.executor_verification', return_value=failed_check()):
            result, _ = self.run_task([], provider=StopDuringReview([dict(text='First draft')]),
                                      should_stop=lambda: stopped)
        self.assertEqual(result['status'], 'paused')
        self.assertFalse(any(e['act'] == 'say' for e in result['actions']))
        receipt = next(e for e in result['actions'] if e['act'] == 'completion_review' and e['status'] == 'finished')
        self.assertEqual(receipt['reason'], 'paused')

    def test_recovery_uses_the_same_review_budget_after_the_run_identity_changes(self):
        class SimulatedExit(BaseException):
            pass

        class ExitDuringReview(MockProvider):
            def chat(self, messages, tools, should_stop=None):
                if self.i:
                    raise SimulatedExit()
                return super().chat(messages, tools, should_stop=should_stop)

        with patch('loop.code_service.executor_verification', return_value=failed_check()):
            with patch.object(self.session, 'owned_run_id', return_value='a' * 32):
                with self.assertRaises(SimulatedExit):
                    self.run_task([], provider=ExitDuringReview([dict(text='First draft')]))
            self.session.save(completionReviewId='c' * 32)
            messages = self.resume_attempt('b' * 32)
            with patch.object(self.session, 'owned_run_id', return_value='b' * 32):
                result, calls = self.run_task([dict(text='Recovered final')], resume_msgs=messages)
                replay, replay_calls = self.run_task([], resume_msgs=messages)
        self.assertEqual(calls, 1)
        self.assertEqual(replay_calls, 0)
        self.assertEqual(replay['final'], result['final'])
        self.assertEqual(result['final'], 'Recovered final')
        events = [json.loads(line) for line in self.session.events_path.read_text('utf8').splitlines()]
        review = [e for e in events if e['act'] == 'completion_review']
        self.assertEqual([e['status'] for e in review], ['started', 'resumed', 'finished'])
        self.assertEqual(review[-1]['modelRequests'], 2)
        self.assertEqual(review[0]['expiresAt'], review[1]['expiresAt'])

    def test_recovery_after_final_event_keeps_one_published_reply(self):
        class SimulatedExit(BaseException):
            pass

        original_emit = self.session.emit

        def emit_then_exit(kind, **fields):
            event = original_emit(kind, **fields)
            if event.get('roleSummary'):
                raise SimulatedExit()
            return event

        with patch.object(code, 'executor_verification', return_value=failed_check()):
            with (patch.object(self.session, 'owned_run_id', return_value='a' * 32),
                  patch.object(self.session, 'emit', side_effect=emit_then_exit)):
                with self.assertRaises(SimulatedExit):
                    self.run_task([dict(text='Original draft'), dict(text='Reviewed delivery')])
            messages = self.resume_attempt('b' * 32)
            with patch.object(self.session, 'owned_run_id', return_value='b' * 32):
                result, calls = self.run_task([], resume_msgs=messages)
        self.assertEqual(calls, 0)
        self.assertEqual(result['final'], 'Reviewed delivery')
        self.assertEqual([e['text'] for e in self.session.events() if e.get('roleSummary')], ['Reviewed delivery'])

    def test_recovery_checks_current_requirements_before_sending_an_unpublished_intent(self):
        class SimulatedExit(BaseException):
            pass

        original_emit = self.session.emit

        def exit_before_emit(kind, **fields):
            if fields.get('roleSummary'):
                raise SimulatedExit()
            return original_emit(kind, **fields)

        with (patch.object(code, 'executor_verification', return_value=failed_check()),
              patch('loop.delivery_review.executor_gate') as gate):
            gate.return_value = dict(ok=True, requirements=[])
            with (patch.object(self.session, 'owned_run_id', return_value='a' * 32),
                  patch.object(self.session, 'emit', side_effect=exit_before_emit)):
                with self.assertRaises(SimulatedExit):
                    self.run_task([dict(text='Draft'), dict(text='旧验收全部通过')])
            messages = self.resume_attempt('b' * 32)
            gate.return_value = dict(ok=False, requirements=[
                dict(id='r', text='新增验收依据未通过', status='failed', target=None)])
            with patch.object(self.session, 'owned_run_id', return_value='b' * 32):
                result, calls = self.run_task([], resume_msgs=messages)
        self.assertEqual(calls, 0)
        self.assertIn('新增验收依据未通过', result['final'])
        self.assertNotIn('旧验收全部通过', result['final'])
        self.assertEqual([e['text'] for e in self.session.events() if e.get('roleSummary')], [result['final']])

    def test_resumed_owner_settles_and_summarizes_same_check_with_no_extra_model_call(self):
        from loop.completion_review import CompletionReview
        from loop.filelock import atomic_json

        op = self.seed_passed_command(background=True)
        origin = op['source']['runId']
        task = self.session.task_input
        review = CompletionReview(self.session, origin)
        checks = failed_check()
        checks['resources'][0].update(resourceId=op['resourceId'], revision=op['beforeRevision'])
        self.assertEqual(review.start([dict(operationId='check-red')], 2, draft='Original draft',
            checks=checks, acceptance={}, task=task), 'started')
        review.reserve('modelRequests', 2)
        review.reserve('modelRequests', 2)
        reference = dict(operationId=op['id'], resourceId=op['resourceId'])
        review.start_check({}, reference)
        self.session.save(run_id=origin, status='running', msgs=[Msg('user', 'Continue the work').dump()],
                          completionReviewId=origin)

        messages = self.resume_attempt('b' * 32)
        atomic_json(self.session.dir / 'runtime.json', dict(run_id='b' * 32, pid=os.getpid()))
        def settle(operation, **args):
            self.assertEqual(operation, 'check-settle')
            self.assertEqual(args, dict(checks=[reference]))
            caller = current_call()
            for override in (dict(runId=origin), dict(completionReviewId='../runtime')):
                with self.subTest(override=override), self.assertRaises(workbench.Problem) as error:
                    check_sessions.settle_review(self.root, dict(caller, **override), args, self.session.dir)
                self.assertEqual(error.exception.code, 'wrong_source')
            return check_sessions.settle_review(self.root, caller, args, self.session.dir)
        with (patch.object(agent_gateway, '_request', side_effect=settle) as gateway,
              patch.object(self.session, 'owned_run_id', return_value='b' * 32),
              patch.object(code, 'check_environment', return_value='test-environment')):
            result, calls = self.run_task([], resume_msgs=messages)
        gateway.assert_called_once()
        self.assertEqual(calls, 0)
        settled = next(e for e in result['actions'] if e['act'] == 'completion_review_wait')
        self.assertEqual(settled['reason'], 'settled')
        self.assertEqual(settled['checks'][0]['operationId'], op['id'])
        final_checks = result['verify']['codeChecks']['resources'][0]['checks']
        self.assertEqual([(item['operationId'], item['status']) for item in final_checks], [(op['id'], 'passed')])

    def test_transport_retries_use_the_same_two_request_slots(self):
        provider = OpenAICompatProvider(base_url='https://fixture.invalid', api_key='fixture', model='fixture')
        outage = urllib.error.URLError('simulated connection loss')
        draft = dict(choices=[dict(message=dict(content='First draft'), finish_reason='stop')])
        with (patch('loop.code_service.executor_verification', return_value=failed_check()),
              patch('loop.provider.backoff', return_value=0),
              patch.object(provider, '_once', side_effect=[draft, outage, outage]) as transport):
            result = self.entry.run('Repair the checkout', provider, self.registry,
                                    lambda: dict(ok=True), session=self.session)
        self.assertEqual(transport.call_count, 3)
        self.assertEqual(result['status'], 'success')
        receipt = next(e for e in result['actions'] if e['act'] == 'completion_review' and e['status'] == 'finished')
        self.assertEqual(receipt['modelRequests'], 2)

    def test_final_receipt_uses_rechecked_version_and_keeps_original_failure(self):
        initial = failed_check()
        latest = dict(status='checked', resources=[
            dict(resourceId='code', revision='repaired', status='checked', pending=[],
                 checks=[dict(operationId='check-green', status='passed', purpose='acceptance')])])
        target = dict(kind='code', id='code', revision='current')
        acceptance = dict(ok=False, requirements=[
            dict(id='required', text='Watermark must advance', status='failed', target=target)])
        provider = MockProvider([dict(text='First draft'), dict(text='Verified repaired checkout')])
        with (patch('loop.code_service.executor_verification', side_effect=[initial, latest]),
              patch('loop.delivery_review.executor_gate', side_effect=[acceptance, dict(ok=True, requirements=[])])):
            result, calls = self.run_task([], provider=provider)
        self.assertEqual(calls, 2)
        self.assertIn('Watermark must advance', '\n'.join(provider.seen[1]['texts']))
        receipt = next(e for e in result['actions'] if e['act'] == 'completion_review' and e['status'] == 'finished')
        self.assertEqual(receipt['failures'][0]['revision'], 'current')
        self.assertEqual(receipt['verification']['codeChecks']['resources'][0]['revision'], 'repaired')

    def test_changed_candidate_with_no_current_check_cannot_publish_reviewed_pass(self):
        changed = failed_check()
        resource = changed['resources'][0]
        resource.update(revision='changed', checks=[], status='unverified')
        resource['pending'][0].update(status='stale', text='需要当前版本复验')
        with patch.object(code, 'executor_verification', side_effect=[failed_check(), changed]):
            result, calls = self.run_task([dict(text='初稿'), dict(text='旧版本已经完全通过')])
        self.assertEqual(calls, 2)
        self.assertIn('需要当前版本复验', result['final'])
        self.assertNotIn('旧版本已经完全通过', result['final'])


if __name__ == '__main__':
    unittest.main()
