"""Fixed regressions for actual check contracts; no model or network calls."""
import json
import os
import unittest
from unittest.mock import patch

from loop import check_material as M, code_service as C, projects, workbench as W
from loop import execution_completion as E
from loop.executor_core import ExecutorCore
from loop.tools import default_registry
from loop.windows_paths import io_path
from tools.test_conversations import ConversationFixture
from tools import test_l0_tool_slimming as slimming


@unittest.skipUnless(os.name == "nt", "Windows extended-path boundary")
class LongCheckMaterialTests(ConversationFixture, unittest.TestCase):
    def target(self, scratch_length):
        # The Windows directory boundary is reached by the isolated stage and
        # scratch names, even though the configured data root itself is short.
        padding = 150 - len(str(self.root).encode("utf-16-le")) // 2 - 1
        self.assertGreater(padding, 0)
        data_root = self.root / ("材" * padding)
        target = data_root / "runs" / "workbench" / "project-write-stages" / ("a" * 32) / ("检" * scratch_length)
        io_path(target).mkdir(parents=True)
        return target

    def test_writes_check_script_at_windows_directory_boundary(self):
        script = "# 中文检查\r\nassert 2 + 2 == 4\r\n".encode("utf-8")
        for scratch_length, expected_length in ((12, 247), (13, 248)):
            with self.subTest(directory_length=expected_length):
                target = self.target(scratch_length)
                folder = target / M.DIRECTORY
                self.assertEqual(len(str(folder).encode("utf-16-le")) // 2, expected_length)
                M.stage(target, script)
                self.assertEqual(io_path(folder / "input.py").read_bytes(), script)

    def test_preserves_existing_reserved_directory_at_windows_boundary(self):
        target = self.target(13)
        folder = target / M.DIRECTORY
        self.assertEqual(len(str(folder).encode("utf-16-le")) // 2, 248)
        io_path(folder).mkdir()
        original = io_path(folder / "input.py")
        original.write_bytes(b"pre-existing data")
        with self.assertRaises(W.Problem) as failure:
            M.stage(target, b"must not replace")
        self.assertEqual(failure.exception.code, "material_path_conflict")
        self.assertEqual(original.read_bytes(), b"pre-existing data")


class DirectCheckTests(slimming.ToolSlimmingTests):
    def test_retained_check_output_schema_has_explicit_string_type(self):
        schema = default_registry(self.execution_root).get('run_project_check').schema()['parameters']
        self.assertEqual(schema['properties']['retain_output'], {
            'type': 'string',
            'enum': ['result.txt', 'result.html', 'result.json', 'result.png', 'result.jpg'],
        })
        self.assertNotIn('retain_output', schema['required'])

    def test_inline_script_uses_existing_material_stage(self):
        script='print(False)\n'
        data, output=M.prepare(self.t['id'],dict(script=script))
        self.assertEqual(data,script.encode())
        target=self.root/'script-target';target.mkdir()
        M.stage(target,data)
        self.assertEqual((target/'.harness-check/input.py').read_text(),script)
        self.assertIsNone(output)

    def test_inline_script_cannot_mix_material_or_capture(self):
        for extras in [dict(material=dict(artifact_id='a'*32,version_id='b'*32)),dict(capture_changes=True)]:
            with self.assertRaises(W.Problem):M.prepare(self.t['id'],dict(script='print(1)',**extras))

    def test_other_command_is_not_blocked_by_a_passed_probe(self):
        state=W.revision_state(self.ws) if hasattr(W,'revision_state') else dict(revision=W.current_revision(self.ws),branch='agent/tool-contracts',head='head')
        source=dict(runId='a'*32,role='executor',actionId='b'*32)
        C.record(self.t['id'],dict(id='probe',operation='check',resourceId=self.r['id'],workspaceId=self.ws['id'],
            source=source,beforeRevision=state['revision'],branch=state['branch'],head=state['head'],state='completed',
            target=dict(argv=['python','-c','print(False)'],capture_changes=False,environment='env',purpose='exploration'),
            result=dict(verification=dict(status='passed'))))
        self.assertIsNone(C.check_boundary(self.t['id'],self.r['id'],self.ws['id'],source,state,
            ['python','-c','assert False'],30,environment='env',purpose='exploration',scope_reason=''))

    def test_same_command_different_scripts_do_not_reuse(self):
        state=dict(revision='v',branch='agent/tool-contracts',head='h');source=dict(runId='a'*32,role='executor')
        C.record(self.t['id'],dict(id='script',operation='check',resourceId=self.r['id'],workspaceId=self.ws['id'],
            source=source,beforeRevision='v',branch=state['branch'],head='h',state='completed',
            target=dict(argv=['python','.harness-check/input.py'],script='assert True',capture_changes=False,environment='env'),
            result=dict(verification=dict(status='passed'))))
        self.assertIsNone(C.check_boundary(self.t['id'],self.r['id'],self.ws['id'],source,state,
            ['python','.harness-check/input.py'],30,environment='env',script='assert False'))

    def test_successful_command_does_not_claim_requirement_acceptance(self):
        with patch.object(C,'_check_log_lines',return_value=iter([(1,0,'False')])):
            result=C.check_diagnostics(dict(process=dict(id='fake')))
        self.assertEqual(result['counts'],{})
        state=dict(runtimeCompletion=True,backgroundReviewer=False,state='success',executorChecks=dict(resources=[
            dict(resourceId='code',revision='v',status='checked',checks=[dict(status='passed',purpose='exploration')])]))
        view=E.overview(state)
        self.assertNotIn('验收条件',view['label'])

    def test_successful_unittest_report_has_test_count(self):
        with patch.object(C,'_check_log_lines',return_value=iter([(1,0,'Ran 74 tests in 0.025s'),(2,27,'OK')])):
            result=C.check_diagnostics(dict(process=dict(id='fake')))
        self.assertEqual(result['counts'].get('passed'),74)

    def test_generic_code_read_accepts_the_same_line_range(self):
        text=''.join(f'# line {i}: '+ 'x'*50+'\n' for i in range(180))
        (self.code/'large.py').write_bytes(text.encode())
        page=projects.tool_read(self.execution_root,self.r['id'],'large.py',line=1,line_count=180)
        self.assertEqual(page['text'],text)
        self.assertFalse(page['truncated'])

    def test_completion_names_the_command_and_old_version(self):
        state=dict(runtimeCompletion=True,backgroundReviewer=False,state='success',executorChecks=dict(resources=[
            dict(resourceId='code',revision='new',status='unverified',checks=[],pending=[
                dict(kind='recheck',status='stale',argv=['python','test_calc.py'],revision='old',text='test_calc.py：尚缺当前版本复验')])]))
        view=E.overview(state)
        self.assertTrue(any('test_calc.py' in x['text'] for x in view['pending']),view)

    def test_another_inline_script_does_not_close_the_original_issue(self):
        self.session.task_input=dict(id='direct-script-task',revision=1)
        core=ExecutorCore(self.session,self.execution_root)
        argv=['python','.harness-check/input.py']
        for action, status, key in [('fail','failed','first-script'),('print','passed','second-script')]:
            core.observe([dict(i=0,name='run_project_check',action_id=action,args=dict(resource_id=self.r['id'],script='probe'))],
                {0:(dict(ok=status=='passed',process=dict(argv=argv),checkKey=key,verification=dict(status=status,revision='v')),0)})
        key=core.troubleshoot(self.r['id'],'failure','original assertion','actual failure',
            'investigating',evidence_action_id='fail')['issue_id']
        issue=core.state['issues'][key]
        self.assertNotEqual(issue['state'],'closed')
        result=core.troubleshoot(self.r['id'],'failure','same command path','print exits zero','resolved',
            issue_id=issue['issueId'],evidence_action_id='print')
        self.assertEqual(result['issue']['state'],'awaiting_verification')

    def test_final_version_gap_disappears_only_after_matching_recheck(self):
        target=dict(argv=['python','check.py'],capture_changes=False,environment=None,purpose='acceptance')
        old=W.current_revision(self.ws)
        op=dict(id='old',operation='check',resourceId=self.r['id'],workspaceId=self.ws['id'],source=dict(runId='a'*32,role='executor'),
            beforeRevision=old,state='completed',target=target,result=dict(verification=dict(status='passed')))
        C.record(self.t['id'],op)
        (self.code/'calc.py').write_bytes(b'def add(a,b):\n    return a+b\n# user note\n')
        with patch.object(C,'check_environment',return_value=None):
            view=C.executor_verification(self.t['id'],'a'*32)
            self.assertIn('check.py',view['resources'][0]['pending'][0]['text'])
            C.record(self.t['id'],dict(op,id='new',beforeRevision=W.current_revision(self.ws)))
            self.assertEqual(C.executor_verification(self.t['id'],'a'*32)['resources'][0]['pending'],[])

    def test_historical_commands_do_not_become_additional_required_items(self):
        target=dict(argv=['python','previous_check.py'],purpose='acceptance')
        op=dict(id='old',operation='check',resourceId=self.r['id'],workspaceId=self.ws['id'],source=dict(runId='a'*32,role='executor'),
            beforeRevision='old',state='completed',target=target,result=dict(verification=dict(status='passed')))
        C.record(self.t['id'],op)
        C.record(self.t['id'],dict(op,id='new',beforeRevision=W.current_revision(self.ws),target=dict(argv=['python','focused_check.py'],purpose='acceptance')))
        with patch.object(C,'check_environment',return_value=None):
            self.assertEqual(C.executor_verification(self.t['id'],'a'*32)['resources'][0]['pending'],[])

    def test_search_can_return_small_context_without_changing_default_matches(self):
        plain=C.invoke(self.execution_root,'search',self.r['id'],query='return a-b',relative_path='calc.py')
        more=C.invoke(self.execution_root,'search',self.r['id'],query='return a-b',relative_path='calc.py',context_lines=1)
        self.assertNotIn('context',plain['matches'][0])
        self.assertIn('def add',more['matches'][0]['context']['text'])

    def test_inline_script_rejects_mismatched_argv_before_launch(self):
        with patch.object(W,'launch',side_effect=AssertionError('must not launch')):
            out=C.invoke(self.execution_root,'check',self.r['id'],script='print(1)',argv=['python','unrelated.py'])
        self.assertEqual(out['code'],'invalid_arguments')

    def test_unittest_failure_counts_do_not_turn_into_success(self):
        with patch.object(C,'_check_log_lines',return_value=iter([(1,0,'Ran 10 tests in 0.02s'),(2,26,'FAILED (failures=2, errors=1, skipped=1)')])):
            result=C.check_diagnostics(dict(process=dict(id='fake')))
        self.assertEqual(result['counts'],dict(failed=2,errors=1,skipped=1,passed=6))

    def test_blocked_inline_launch_keeps_its_script_identity(self):
        with patch.object(W,'launch',side_effect=W.Problem('sandbox_runtime','runtime unavailable',503)):
            out=C.invoke(self.execution_root,'check',self.r['id'],script='assert True')
        self.assertEqual(out['verification']['status'],'blocked',out)
        self.assertEqual(out['argv'],['python','.harness-check/input.py'])
        self.assertTrue(out['checkKey'])


if __name__=='__main__':unittest.main(verbosity=2)
