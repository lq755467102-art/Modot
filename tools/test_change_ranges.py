import unittest
import uuid
from tools.test_conversations import ConversationFixture
from tools import test_agent_code as A
from loop import change_history as H,change_ranges as R,workbench as W


class RangeTests(ConversationFixture,unittest.TestCase):
    setup_code=A.AgentCodeTests.setup_code
    grant=A.AgentCodeTests.grant

    def test_history_receipt_rechecks_source_permission(self):
        import json
        from types import SimpleNamespace
        from pathlib import Path
        from loop import corrections, evidence, evidence_questions, projects

        self.setup_source()
        row = self.write("retained_fixture = 9\n")
        ident = self.t["id"]
        aid = "e" * 32
        directory = self.root / ident
        target = dict(sourceKind="operation", id=row["id"], revision=row["revision"],
                      fileIndex=0, side="after", line=1)
        meta = evidence.capture(SimpleNamespace(dir=directory), aid, H.file_page(
            ident, row["id"], 0, row["revision"], "after"))
        event = dict(seq=1, act="action", action_id=aid, run_id="run-a", tool="read_code_history",
                     state="completed", args={"target": target}, outputEvidence=meta)
        receipt = dict(event, seq=2, act="tool", out="retained_fixture = 9", ok=True)
        (directory / "events.jsonl").write_text(
            "".join(json.dumps(value) + "\n" for value in (event, receipt)), encoding="utf8")
        suffix = f"/{ident}/evidence/{aid}"
        self.assertIn("retained_fixture", self.call("GET", suffix + "/output")[1]["text"])
        status, child = self.call("POST", f"/{ident}/questions", {"actionId": aid})
        self.assertEqual(status, 200, child)
        question = projects.conversation(child["id"])
        question_root = Path(W.workspace(question["workspaceId"])["path"])
        self.assertIn("retained_fixture", evidence_questions.read(question_root)["text"])
        action = evidence.detail(ident, aid, self.sv)
        correction = dict(kind="action", id=aid, revision=action["evidenceRevision"])
        self.grant(permission="none")
        self.assertEqual(self.call("GET", suffix + "/output")[0], 403)
        self.assertTrue(self.call("GET", suffix)[1]["review"]["restricted"])
        self.assertEqual(self.call("POST", f"/{ident}/questions", {"actionId": aid})[0], 403)
        self.assertNotIn("retained_fixture", json.dumps(self.call("GET", f"/{ident}/events")[1]))
        for read in (
            lambda: evidence_questions.read(question_root),
            lambda: corrections.action_context(ident, correction, self.sv),
            lambda: corrections.target(ident, correction, self.sv),
        ):
            with self.assertRaises(W.Problem) as denied:
                read()
            self.assertEqual(denied.exception.status, 403)

    def test_project_directory_watch_includes_nested_resource(self):
        import os
        import sqlite3
        from loop import project_activity as activity

        with sqlite3.connect(":memory:") as db:
            activity.ensure_tables(db)
            root = activity.root_key(self.root / "repo")
            nested = os.path.join(root, "src")
            sibling = root + "-other"
            db.execute("INSERT INTO activity_watches VALUES(?,?,?,?,?,?)",
                       ("project", "reader", "resource", root, "", 0))
            for folder in (nested, sibling):
                db.execute("""INSERT INTO activity_files(project,thread,root,file,path,kind,evidence,at)
                              VALUES(?,?,?,?,?,?,?,?)""",
                           ("project", "writer", folder, os.path.join(folder, "x.py"),
                            "x.py", "modified", folder, 1))
            pending = activity._pending(db, "project", "reader", {"resource": root}, 20)
            self.assertEqual([row["path"] for row in pending], ["src/x.py"])

    def setup_source(self):
        self.path=self.setup_code()
        W.safe_git(self.ws,['switch','-c','agent/ranges'])
        self.initial=''.join('original '+str(i)+'\n' for i in range(40))
        (self.path/'calc.py').write_bytes(self.initial.encode())

    def operation(self,run='run-a',kind='write'):
        oid=uuid.uuid4().hex
        op=dict(id=oid,operation=kind,source=dict(actionId=oid,runId=run),target=dict(relative_path='calc.py') if kind=='write' else {})
        H.prepare(self.t['id'],self.r,self.ws,op)
        return oid

    def write(self,text,run='run-a'):
        before=W.file_read(self.ws,'calc.py')['revision']
        oid=self.operation(run)
        (self.path/'calc.py').write_bytes(text.encode())
        return H.finish(self.t['id'],oid,self.ws,verified=[dict(path='calc.py',before=before,after=W.digest(text.encode()))])

    def task(self):return R.materialize(self.t['id'],self.r['id'],'task')

    def text(self,frame,view='after'):
        return R.file_page(self.t['id'],frame['id'],0,frame['revision'],view)['text']

    def test_initial_dirty_bytes_are_baseline_and_commits_do_not_erase_history(self):
        self.setup_source();changed=self.initial.replace('original 1\n','agent 1\n')
        self.write(changed)
        frame=self.task()
        self.assertFalse(frame['incomplete'])
        self.assertEqual(self.text(frame,'before'),self.initial)
        self.assertEqual(self.text(frame),changed)

        W.safe_git(self.ws,['add','.']);W.safe_git(self.ws,['commit','-m','completed work'])
        (self.path/'calc.py').write_text('later user file')
        self.assertEqual(self.task()['id'],frame['id'])
        self.assertEqual(self.text(frame),changed)

    def test_staged_only_writeback_uses_exact_file_history_without_a_project_baseline(self):
        self.setup_source()
        first = self.initial.replace('original 1\n', 'first writeback\n')
        last = first.replace('original 2\n', 'second writeback\n')
        for run, previous, updated in (('run-a', self.initial, first), ('run-b', first, last)):
            oid = uuid.uuid4().hex
            op = dict(id=oid, operation='write', source=dict(actionId=oid, runId=run),
                      target=dict(relative_paths=['calc.py']))
            H.prepare(self.t['id'], self.r, self.ws, op, targets_only=True)
            (self.path / 'calc.py').write_bytes(updated.encode())
            H.finish(self.t['id'], oid, self.ws, verified=[
                dict(path='calc.py', before=W.digest(previous.encode()), after=W.digest(updated.encode())),
            ])
        (self.path / 'calc.py').write_text('later external edit', encoding='utf-8')
        task = self.task()
        run = R.materialize(self.t['id'], self.r['id'], 'run', 'run-b')
        for frame in (task, run):
            self.assertEqual(frame['coverage'], 'explicit-targets')
            self.assertTrue(frame['incomplete'])
            self.assertEqual([file['path'] for file in frame['files']], ['calc.py'])
            self.assertEqual(self.text(frame), last)
        self.assertEqual(self.text(task, 'before'), self.initial)
        self.assertEqual(self.text(run, 'before'), first)
        with self.assertRaises(W.Problem) as missing:
            R.materialize(self.t['id'], self.r['id'], 'run', 'run-with-no-write')
        self.assertEqual(missing.exception.code, 'baseline_missing')
        self.grant(permission='none')
        with self.assertRaises(W.Problem) as denied:
            self.text(task)
        self.assertEqual(denied.exception.status, 403)

    def test_hunk_navigation_and_action_filter_use_retained_records(self):
        self.setup_source()
        changed=self.initial.replace('original 1\n','agent one\n').replace('original 30\n','agent thirty\n')
        row=self.write(changed);frame=self.task()
        page=R.file_page(self.t['id'],frame['id'],0,frame['revision'])
        self.assertEqual(page['totalHunks'],2)
        later=R.file_page(self.t['id'],frame['id'],0,frame['revision'],hunk=1)
        self.assertEqual(later['currentHunk'],1);self.assertIn('agent thirty',later['text']);self.assertNotIn('agent one',later['text'])
        self.assertEqual(R.file_page(self.t['id'],frame['id'],0,frame['revision'],context=100000)['totalHunks'],1)
        self.assertEqual(H.listing(self.t['id'],action_id='not-present')['changes'],[])
        self.assertEqual(H.listing(self.t['id'],action_id=row['source']['actionId'])['changes'][0]['id'],row['id'])

    def test_revert_is_zero_net_change_and_each_run_keeps_its_own_baseline(self):
        self.setup_source()
        changed=self.initial.replace('original 1\n','agent 1\n')
        self.write(changed,'run-a');self.write(self.initial,'run-b')
        self.assertEqual(self.task()['files'],[])
        run=R.materialize(self.t['id'],self.r['id'],'run','run-b')
        self.assertEqual(self.text(run,'before'),changed)
        self.assertEqual(self.text(run),self.initial)

    def test_run_summary_uses_frozen_net_counts_and_current_permissions(self):
        self.setup_source()
        self.write(self.initial.replace('original 1\n','first edit\n'))
        self.write(self.initial)
        empty = R.run_summary(self.t['id'], 'run-a', 0)
        self.assertEqual(empty['fileCount'], 0)
        self.assertEqual(len(empty['frames']), 1)
        self.assertEqual(empty['changedFileFrames'], [])
        final=self.initial.replace('original 1\n','final edit\nextra line\n')
        self.write(final)
        summary=R.run_summary(self.t['id'],'run-a',0)
        self.assertEqual(summary['totals'],dict(additions=2,deletions=1,uncounted=0))
        self.assertEqual(summary['fileCount'],1)
        file=summary['files'][0]
        self.assertEqual(summary['changedFileFrames'], [file['changeId']])
        self.write(self.initial,'run-b')
        self.assertEqual(R.run_summary(self.t['id'],'run-a',0),summary)
        self.assertEqual(R.file_page(self.t['id'],file['changeId'],file['fileIndex'],file['revision'],'after')['text'],final)
        off_page = R.run_summary(self.t['id'], 'run-a', 100)
        self.assertEqual(off_page['files'], [])
        self.assertEqual(off_page['changedFileFrames'], [file['changeId']])
        self.write(final+"follow-up edit\n",'run-a')
        self.assertEqual(R.run_summary(self.t['id'],'run-a',0,summary['frames']),summary)
        self.grant(permission='none',confirm=True)
        self.assertEqual(R.run_summary(self.t['id'],'run-a',0)['files'],[])
        self.assertEqual(R.run_summary(self.t['id'],'run-a',0,summary['frames'])['files'],[])

    def test_unavailable_line_counts_are_explicit(self):
        file=dict(path='icon.bin',status='added',before=R.ABSENT,after=dict(kind='binary',hash='opaque'))
        rows,totals=H.summarize_files([file])
        self.assertNotIn('additions',rows[0])
        self.assertEqual(totals,dict(additions=0,deletions=0,uncounted=1))

    def test_disjoint_external_edit_is_excluded_from_derived_net_changes(self):
        self.setup_source();first=self.initial.replace('original 1\n','agent 1\n');self.write(first)
        external=first.replace('original 30\n','USER EXTERNAL\n')
        (self.path/'calc.py').write_bytes(external.encode())
        last=external.replace('original 10\n','agent 10\n');self.write(last)
        frame=self.task()
        self.assertFalse(frame['incomplete'],frame['issues'])
        self.assertEqual(len(frame['externalEditsSeparated']),1)
        self.assertNotIn('USER EXTERNAL',self.text(frame))
        self.assertIn('agent 10',self.text(frame))
        self.assertEqual((self.path/'calc.py').read_bytes().decode(),last)

    def test_overlapping_external_edit_is_unresolved_without_fabricating_net_text(self):
        self.setup_source();first=self.initial.replace('original 1\n','agent 1\n');self.write(first)
        external=first.replace('agent 1\n','USER OVERLAP\n');(self.path/'calc.py').write_bytes(external.encode())
        self.write(external.replace('USER OVERLAP\n','agent 2\n'))
        frame=self.task()
        self.assertTrue(frame['incomplete'])
        self.assertEqual(frame['files'][0]['status'],'unknown')
        with self.assertRaises(W.Problem):self.text(frame)

    def test_lifecycle_and_nested_actions_are_ordered_by_observation_not_start(self):
        self.setup_source();lifecycle=self.operation(kind='debug')
        first=self.initial.replace('original 1\n','first agent\n');self.write(first)
        last=first.replace('first agent\n','last agent\n');self.write(last)
        H.finish(self.t['id'],lifecycle,self.ws)
        frame=self.task()
        self.assertFalse(frame['incomplete'],frame['issues'])
        self.assertEqual(self.text(frame),last)

    def test_workspace_keeps_staged_and_worktree_versions_separate_and_frozen(self):
        self.setup_source();staged=self.initial
        W.safe_git(self.ws,['add','calc.py'])
        current=staged.replace('original 1\n','UNSTAGED USER\n')
        (self.path/'calc.py').write_bytes(current.encode())
        frame=R.workspace(self.t['id'],self.r['id'])
        self.assertFalse(frame['derived'])
        self.assertEqual(self.text(frame,'staged'),staged)
        self.assertEqual(self.text(frame),current)
        (self.path/'calc.py').write_bytes(b'later bytes')
        self.assertEqual(self.text(frame),current)
        self.assertNotEqual(R.workspace(self.t['id'],self.r['id'])['id'],frame['id'])

    def test_full_context_search_and_line_jump_bind_to_frozen_versions(self):
        self.setup_source();changed=self.initial.replace('original 1\n','agent 1\n');self.write(changed)
        frame=self.task()
        compact=R.file_page(self.t['id'],frame['id'],0,frame['revision'])
        expanded=R.file_page(self.t['id'],frame['id'],0,frame['revision'],context=100000)
        self.assertGreater(expanded['totalLines'],compact['totalLines'])
        with H.database() as db:row=R.load(db,self.t['id'],frame['id'])
        found=H.search_file(row,0,frame['revision'],'after','ORIGINAL 30')
        self.assertEqual(found['matches'][0]['line'],31)
        page=R.file_page(self.t['id'],frame['id'],0,frame['revision'],'after',line=31)
        self.assertEqual(page['lineStart'],31)
        self.assertTrue(page['text'].startswith('original 30\n'))
        with self.assertRaises(W.Problem):H.search_file(row,0,'wrong','after','original')


if __name__=='__main__':unittest.main()
