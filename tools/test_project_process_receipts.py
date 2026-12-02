"""Background shell completion and recovery keep the original operation."""

import json
import os
import unittest
from unittest.mock import patch

from loop import check_sessions, code_service, project_processes, project_task_view
from loop import project_transaction, workbench
from tools.test_conversations import ConversationFixture


@unittest.skipUnless(os.name == "nt", "Windows checkout and process identities")
class ProjectProcessReceiptTests(ConversationFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.session = "shell-receipt-test"
        self.directory = self.root / "runs" / self.session
        self.directory.mkdir(parents=True)
        self.project = self.root / "project"
        self.project.mkdir()
        self.source = dict(sessionId=self.session, runId="fixture-run", actionId="a" * 32)
        self.resource = "fixture-resource"
        self.operation = check_sessions.operation_identity(self.source)
        self.owner = dict(pid=os.getpid(), identity=workbench.RT.identity(os.getpid()))
        self.store = project_task_view.store()
        self.view = project_transaction.View.create(self.store, self.project,
            [self.session, self.source["runId"], self.resource])
        self.view.replace("result.txt", b"staged")
        self.view.record["backgroundShells"] = {self.operation: self.owner, "other-job": self.owner}
        self.view.save()
        code_service.record(self.session, dict(id=self.operation, operation="shell",
            source=self.source, owner=self.owner, state="running", backgroundYielded=True,
            draftId=self.view.marker.stem))
        self.job = project_processes.Command(self.root, self.source, self.resource,
            self.view, {}, self.directory, self.operation, True)
        self.job.yielded = True

    def op(self):
        return code_service.operation(self.session, self.operation)

    def busy(self):
        return workbench.Problem("code_busy", "write temporarily unavailable", 409)

    def assert_completed_once(self):
        op = self.op()
        self.assertEqual(op["state"], "completed")
        self.assertEqual(op["result"]["output"], "shell output")
        self.assertTrue(op["backgroundPublished"])
        self.assertIsNone(project_processes.unconfirmed_receipt(self.session, self.operation))
        retained = project_transaction.View.load(self.store, self.view.marker.stem)
        self.assertEqual(retained.record["backgroundShells"], {"other-job": self.owner})
        self.assertEqual(retained.read("result.txt", 0, 6), b"staged")
        self.assertFalse((self.project / "result.txt").exists())
        events = [json.loads(line) for line in (self.directory / "events.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual(sum(event.get("operationId") == self.operation for event in events), 1)

    def test_one_busy_write_retries_receipt_and_preserves_the_other_job(self):
        original = code_service.finish

        def write(*args, **kwargs):
            if finish.call_count == 1:
                raise self.busy()
            return original(*args, **kwargs)

        with patch.object(code_service, "finish", side_effect=write) as finish:
            self.job.finish(dict(ok=True, exitCode=0, output="shell output"))
            self.assertEqual(finish.call_count, 2)
        self.assert_completed_once()

    def test_persistent_busy_returns_unknown_then_recovers_without_restarting(self):
        with patch.object(code_service, "finish", side_effect=self.busy()), self.assertWarnsRegex(
                RuntimeWarning, "code_busy"):
            self.job.finish(dict(ok=True, exitCode=0, output="shell output"))
        self.assertTrue(self.job.done.is_set())
        self.assertEqual(self.op()["state"], "running")
        receipt = project_processes.value(self.session, self.op())
        self.assertEqual(receipt["operationId"], self.operation)
        self.assertEqual(receipt["code"], "shell_receipt_unconfirmed")
        self.assertEqual(receipt["execution"], {"state": "unknown", "exitCode": 0})
        self.assertIn(self.operation, self.view.record["backgroundShells"])

        with patch.object(project_processes.project_shell, "_run") as launch:
            project_processes.recover()
            project_processes.recover()
        launch.assert_not_called()
        self.assert_completed_once()

    def test_terminal_result_is_visible_after_publication_and_cannot_be_overwritten(self):
        publish = check_sessions.publish_result

        def publish_after_draft_release(*args):
            draft = project_transaction.View.load(self.store, self.view.marker.stem)
            self.assertNotIn(self.operation, draft.record["backgroundShells"])
            self.assertIsNone(project_processes.awaited_receipt(self.session, self.op()))
            return publish(*args)

        with patch.object(check_sessions, "publish_result", side_effect=publish_after_draft_release):
            self.job.finish(dict(ok=True, exitCode=0, output="shell output"))
        original = self.op()
        self.assertEqual(project_processes.awaited_receipt(self.session, original), original["result"])
        code_service.finish(self.session, self.operation, "unknown", {"ok": False}, only_running=True)
        self.assertEqual(self.op(), original)
        self.assert_completed_once()

    def test_abandoned_owner_without_terminal_checkpoint_keeps_draft(self):
        with patch.object(workbench.RT, "identity", return_value=None), patch.object(
                workbench, "shell_process_for_action", return_value={"id": "original-process", "exitCode": 0}):
            project_processes.recover()
        receipt = self.op()["result"]
        self.assertEqual(receipt["operationId"], self.operation)
        self.assertEqual(receipt["execution"], {"state": "unknown", "exitCode": 0})
        still_held = project_transaction.View.load(self.store, self.view.marker.stem)
        self.assertIn(self.operation, still_held.record["backgroundShells"])
        self.assertFalse((self.project / "result.txt").exists())
