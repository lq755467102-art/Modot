"""Main-model task binding on the first real response, independent of tool use."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from loop.executor_core import ExecutorCore
from loop.provider import Msg, Reply
from loop.task_selection import HeaderStream, TaskSelection


def paused():
    return dict(run_id='last', status='paused',
                taskInput=dict(id='code', revision=3, readBindings={'repo': 'one'}),
                effectiveRequirements=dict(taskId='code', revision=3,
                                           entries=[dict(kind='goal', text='fix math')]),
                executorWork=dict(taskId='code', checks={'sum': 'failed'}))


class TaskSelectionTests(unittest.TestCase):
    def test_stream_split_at_every_character_preserves_indentation_and_hides_header(self):
        for answer in ('    pass\n', '[[action:7]]\n    pass', '答复中提到 [[task:new]]'):
            out = []
            stream = HeaderStream(lambda k, s: out.append(s))
            for char in '[[task:aside]]\r\n' + answer:
                stream.add('text', char)
            stream.flush()
            self.assertEqual(''.join(out), answer)

    def test_stream_retry_discards_only_the_interrupted_fragment(self):
        out = []
        stream = HeaderStream(lambda k, s: out.append((k, s)))
        stream.add('text', '[[tas')
        stream.add('interrupted', '')
        stream.add('text', '[[task:resume:1]]')
        stream.add('text', '\n正文')
        stream.flush()
        self.assertEqual(out, [('interrupted', ''), ('text', '正文')])

    def test_tool_choice_never_changes_registered_signature_or_actual_tool_input(self):
        pick = TaskSelection(paused())
        schemas = [dict(name='read', parameters=dict(type='object', properties={'path': {'type': 'string'}},
                                                      required=['path']))]
        original = deepcopy(schemas)
        wire, = pick.tool_schemas(schemas)
        self.assertEqual(wire['parameters']['required'], ['_modot_task', 'path'])
        self.assertEqual(schemas, original)
        for control in ('aside', 'new', 'resume:1'):
            reply = Reply(tool_calls=[dict(name='read', args=dict(path=p, _modot_task=control))
                                      for p in ('first', 'second')])
            self.assertEqual(pick.take_choice(reply), control)
            self.assertEqual([c['args'] for c in reply.tool_calls], [{'path': 'first'}, {'path': 'second'}])
            self.assertEqual(pick.take_choice(Reply('[[task:' + control + ']]\nOK')), control)

    def test_foreign_parameter_is_not_transport_metadata(self):
        pick = TaskSelection(paused())
        schemas = [dict(name='third_party', parameters=dict(type='object', properties={'_modot_task': {}}))]
        self.assertEqual(pick.tool_schemas(schemas), schemas)
        reply = Reply(tool_calls=[dict(name='third_party', args={'_modot_task': 'new'})])
        self.assertEqual(pick.take_choice(reply), '')
        self.assertEqual(reply.tool_calls[0]['args'], {'_modot_task': 'new'})

    def test_no_selection_or_unknown_number_never_guesses_from_user_words_or_tools(self):
        for calls in ([], [dict(name='read', args={})]):
            for output in ('正文', '[[task:resume:9]]\n正文'):
                pick = TaskSelection(paused())
                reply = Reply(output, tool_calls=calls)
                binding, _ = pick.resolve(pick.take_choice(reply), 'other', '继续，写第二章')
                self.assertEqual(reply.text, '正文')
                self.assertEqual((binding['id'], binding['selection']), ('other', 'unresolved'))
                self.assertEqual(pick.directory['active'], 'code')

    def test_prompt_only_projects_this_submission_not_saved_messages(self):
        pick = TaskSelection(paused())
        original = [Msg('system', 'sys'), Msg('user', 'prior'), Msg('user', '继续')]
        pick.submission = original[-1]
        origins = {}
        sent = pick.project(original, origins)
        self.assertEqual([m.content for m in original], ['sys', 'prior', '继续'])
        self.assertIs(origins[id(sent[-1])], original[-1])
        self.assertIn('fix math', sent[0].content)
        self.assertIn('[[task:resume:1]]', sent[-1].content)
        self.assertEqual(sent[1].content, 'prior')

    @patch('loop.delivery_review.bind_pending_requirements')
    def test_actual_executor_reads_selected_work_before_its_first_tool(self, bind):
        pick = TaskSelection(paused(), reads={'repo': 'one'})
        pick.text = '回到前面的计算问题'
        pick.tool_schemas([dict(name='read_task_requirements', parameters={'type': 'object'})])
        reply = Reply(tool_calls=[dict(name='read_task_requirements', args={'_modot_task': 'resume:1'})])
        session = SimpleNamespace(dir=Path('chat'), run_id='now', task_input=dict(id='now', messageStart=8),
                                  save=Mock(), emit=Mock(), task_selection=pick)
        core = ExecutorCore.__new__(ExecutorCore)
        core.session = session
        pick.accept(session, reply, core)
        self.assertEqual(core.requirements()['text'], '[goal]\nfix math')
        self.assertEqual(core.state['checks'], {'sum': 'failed'})
        self.assertEqual((core.task['id'], core.task['messageStart']), ('code', 8))
        self.assertEqual(session.save.call_args.kwargs['dialogueTasks']['active'], 'code')
        self.assertEqual(reply.tool_calls[0]['args'], {})
        bind.assert_called_once_with('chat', 'code')

    def test_interrupted_progress_and_wait_question_are_scoped_to_their_original_run(self):
        checkpoint = dict(paused(), waitQuestion='private question')
        pick = TaskSelection(checkpoint, reads={'repo': 'one'})
        pick.interrupted(dict(runId='unrelated', said_tail=['other answer']))
        self.assertNotIn('other answer', pick.instructions())
        pick.interrupted(dict(runId='last', said_tail=['working note'], tools_tail=['read(ok)']))
        self.assertIn('working note', pick.instructions())
        reopened = dict(run_id='ping', taskInput={'selection': 'aside'}, dialogueTasks=pick.directory)
        limited = TaskSelection(reopened, reads={'repo': 'different'})
        note = limited.instructions()
        self.assertIn('fix math', note)
        for fragment in ('working note', 'read(ok)', 'private question'):
            self.assertNotIn(fragment, note)


if __name__ == '__main__':
    unittest.main()
