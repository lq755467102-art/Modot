"""Native L0 entry, compaction and budget coverage with fixed Provider responses."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import uuid

from loop import context_manager as C, delegations as D, execution_policy as E
from loop import history_compaction as H, runtime as RT, subtasks as S, workbench as W
from loop.native_entry import NativeEntry
from loop.provider import Msg, OpenAICompatProvider
from loop.session import Session
from loop.tools import Registry, Tool, reset_call, set_call
from tools.test_context_checkpoints import fixture_input_tokens
from tools.test_conversations import ConversationFixture


def _session_for(server, ident):
    directory = server._resolve_sid(ident)
    root = Path(W.workspace(W.registry()['threads'][ident]['workspaceId'])['path'])
    RT.register(directory, os.getpid())
    return root, Session(directory)


def _replay_provider(session):
    provider = OpenAICompatProvider(base_url='http://127.0.0.1:1/v1', api_key='local-only', model='replay')
    provider.max_tokens = 1024
    provider.count_input_tokens = fixture_input_tokens
    C.bind_capacity(session, provider, 50000)
    return provider


def _dialogue_response(step, tool_turns):
    message = dict(role='assistant', content=f'Local public action {step}')
    if step <= tool_turns:
        message['tool_calls'] = [dict(id=f'turn-{step}', type='function', function=dict(
            name='observe', arguments=json.dumps(dict(step=step, material='x' * 12000))))]
    return dict(choices=[dict(message=message, finish_reason='tool_calls' if step <= tool_turns else 'stop')],
                usage={})


class ContextModeTests(ConversationFixture, unittest.TestCase):
    def owner(self, crew, calls=40):
        # Other fixture classes bind this method directly.
        E.require_conversation_crew(crew)
        _, thread = self.call('POST')
        ident = thread['id']
        root, session = _session_for(self.sv, ident)
        E.begin(session, dict(E.defaults(), crew=crew, modelCalls=calls, maxTurns=40), root)
        return ident, root, session, _replay_provider(session), None

    def replay(self, count):
        seen = []

        def once(request, should_stop=None):
            body = json.loads(request.data)
            seen.append(body)
            C.validate_pairs(body['messages'])
            self.assertLess(fixture_input_tokens(body), 50000)
            return _dialogue_response(len(seen), count)

        return seen, once

    def registry(self, effects):
        def observe(step, material):
            effects.append(step)
            return dict(ok=True, text=f'Observed fact {step}\n' + 'r' * 9000)

        schema = {'type': 'object', 'properties': {
            'step': {'type': 'integer'}, 'material': {'type': 'string'},
        }}
        return Registry().add(Tool('observe', 'Read local fixture', schema, observe,
                                   zone='offflow', readonly=True, kind='read'))

    def begin(self, ident, config):
        root, session = _session_for(self.sv, ident)
        session.task_input = dict(id=ident, revision=1, kind='new')
        E.begin(session, config, root, entry='native_l0')
        return root, session

    def lock_agreement(self, ident, config, goal):
        E.configure(ident, dict(expectedRevision=1, modelCalls=config['modelCalls'], maxTurns=config['maxTurns']))
        job = D.create(ident, dict(goal=goal, boundaries='No additional grants',
            criteria=[dict(id='source', kind='agent_check', text='Verify the source for each fact')],
            maxRounds=3, modelCalls=100))
        return D.lock(ident, job['id'], dict(version=job['pendingVersion'], confirm=True,
                                            expectedRevision=job['revision']))

    def report_child(self, parent, goal, key):
        token = set_call(dict(sessionId=parent.dir.name, runId=parent.run_id, actionId=uuid.uuid4().hex,
                              tool='create_subtask', role='executor', nativeExecutor=True))
        try:
            child = S.create(parent.dir.name, dict(kind='report', goal=goal, resource_ids=[],
                request_key=key, model_calls=18), self.sv, schedule=False)
        finally:
            reset_call(token)
        # The report has no files to prepare; run the admitted child in-process.
        child['state'] = 'preparing'
        S.save(child)
        S._prepare(child, self.sv)
        return child

    def run_replay(self, root, session, goal, turns, *, contract_dir=None, delegated=False, resume=None):
        observed = []
        requests = []
        dialogue_count = 0

        def endpoint(request, should_stop=None):
            nonlocal dialogue_count
            body = json.loads(request.data)
            self.assertLess(fixture_input_tokens(body), 50000)
            C.validate_pairs(body['messages'])
            summary = body['messages'][-1]['content'] == H.SUMMARY_INSTRUCTION
            requests.append((summary, body))
            if summary:
                content = ('## Primary Request and Intent\n- ' + json.dumps(goal) +
                           '\n## Current Work\n- Retained evidence; requirement remains open.')
                return dict(choices=[dict(message=dict(role='assistant', content=content), finish_reason='stop')])
            dialogue_count += 1
            return _dialogue_response(dialogue_count, turns)

        registry = self.registry(observed)
        provider = _replay_provider(session)
        provider.supports_stream = False
        if resume is None:
            session.emit('user', text=goal)
        entry = NativeEntry(session, root, lambda: False, delegated=delegated)
        messages = [] if resume is None else [Msg.load(message) for message in resume]
        system = 'No extra authorization'
        try:
            system, fragments, task, parts = entry.prepare(
                registry, system, system, session.task_input, messages, goal, [('task', goal)],
                contract_dir, provider=provider)
            with patch.object(provider, '_once', side_effect=endpoint):
                result = entry.run(goal, E.provider(provider, session, 'executor'), registry, lambda: dict(ok=True),
                    max_turns=turns + 2, max_same=100, session=session, parallel_tools=False, system=system,
                    system_fragments=fragments, task_message=Msg('user', task, context_parts=parts),
                    resume_msgs=messages or None)
        finally:
            entry.close()
        self.assertEqual(result['status'], 'success', result.get('why'))
        self.assertEqual(observed, list(range(1, turns + 1)))
        self.assertEqual(dialogue_count, turns + 1)
        return requests

    def test_native_l0_and_delegation_retain_budget_and_goal_after_compactions(self):
        goal = 'Original goal: preserve files; unfinished requirement must stay visible.'
        for continuous in (False, True):
            with self.subTest(continuous=continuous):
                _, thread = self.call('POST')
                ident = thread['id']
                config = dict(E.defaults(), modelCalls=60, maxTurns=40)
                job = self.lock_agreement(ident, config, goal) if continuous else None
                contract_dir = D.directory(job['id']) / 'contract' if job else None
                if job:
                    config = D.locked_contract(ident, job['id'], job)['execution']
                root, session = self.begin(ident, config)
                requests = self.run_replay(root, session, goal, 26, contract_dir=contract_dir)
                checkpoints = C.checkpoint_page(session.dir)
                self.assertGreaterEqual(checkpoints['totalCheckpoints'], 3)
                self.assertTrue(all(row['role'] == 'executor' for row in checkpoints['checkpoints']))
                state = session.load()
                self.assertTrue(any(goal in str(m['content']) for m in state['msgs'] if m['role'] == 'user'))
                last_dialogue = requests[-1][1]['messages']
                self.assertTrue(any('<compacted-summary>' in str(m['content']) and goal in str(m['content'])
                                    for m in last_dialogue))
                budget = W.read(session.execution_budget)
                self.assertEqual(budget['usedCalls'], len(requests))
                self.assertEqual(budget['byRole'], {'executor': len(requests)})
                self.assertEqual(budget['config']['crew'], 'l0')
                self.assertEqual(W.registry()['threads'][ident].get('resourceIds', []), [])

                restarted = Session(session.dir)
                restarted.execution_budget = session.execution_budget
                restarted.task_input = session.task_input
                restarted.continuous_delegation = continuous
                resumed = self.run_replay(root, restarted, goal, 0, contract_dir=contract_dir, resume=state['msgs'])
                self.assertTrue(any(goal in str(m['content']) for m in resumed[-1][1]['messages']))
                self.assertEqual(W.read(session.execution_budget)['usedCalls'], len(requests) + len(resumed))
                if job:
                    fresh = D.load(ident, job['id'])
                    self.assertEqual(budget['delegationVersion'], job['activeVersion'])
                    self.assertEqual(fresh['activeVersion'], job['activeVersion'])
                    self.assertEqual(fresh['rounds'][0]['runId'], session.run_id)
                    self.assertIsNone(fresh.get('decision'))

    def test_report_subtasks_keep_separate_context_and_charge_parent_budget(self):
        _, thread = self.call('POST')
        _, parent = self.begin(thread['id'], dict(E.defaults(), modelCalls=40, maxTurns=40))
        goals = ('REPORT_ONE: summarize the first set of observations.',
                 'REPORT_TWO: verify the second set of observations.')
        expected_parent = {}
        for goal, other in (goals, goals[::-1]):
            with self.subTest(goal=goal):
                child = self.report_child(parent, goal, goal.split(':', 1)[0])
                root, session = self.begin(child['childId'], S.execution_config(child))
                requests = self.run_replay(root, session, goal, 9, delegated=True)
                count = len(requests)
                expected_parent[f"child:{child['id']}:executor"] = count
                checkpoints = C.checkpoint_page(session.dir)
                self.assertGreaterEqual(checkpoints['totalCheckpoints'], 2)
                self.assertTrue(all(row['role'] == 'executor' and row['runId'] == session.run_id
                                    for row in checkpoints['checkpoints']))
                last_dialogue = requests[-1][1]['messages']
                self.assertTrue(any('<compacted-summary>' in str(m['content']) and goal in str(m['content'])
                                    for m in last_dialogue))
                self.assertNotIn(other, json.dumps(requests))
                self.assertEqual(W.read(session.execution_budget)['byRole'], {'executor': count})
                S.finish_task(parent.dir.name, child['id'], 'completed', 'Fixture completed')
        budget = W.read(parent.execution_budget)
        self.assertEqual(budget['byRole'], expected_parent)
        self.assertEqual(budget['usedCalls'], sum(expected_parent.values()))
        self.assertEqual(C.checkpoint_page(parent.dir)['totalCheckpoints'], 0)


if __name__ == '__main__':
    unittest.main()
