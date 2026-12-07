"""Shutdown waits for publication independently of a readable check result."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
from queue import Queue
import sys
import threading
import time
import unittest
from unittest.mock import patch

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from loop import check_sessions, code_service, workbench
from loop.tools import reset_call, set_call
from tools import test_agent_code
from tools.test_conversations import ConversationFixture


class CheckShutdownReceiptTests(ConversationFixture, unittest.TestCase):
    setup_code = test_agent_code.AgentCodeTests.setup_code
    grant = test_agent_code.AgentCodeTests.grant

    def setUp(self):
        super().setUp(defer_temp_cleanup=True)
        self.worker = None
        self.launch_ready = threading.Event()
        self.finish_launch = threading.Event()
        self.addCleanup(self._join_worker_and_remove_temp)
        self.setup_code()
        workbench.safe_git(self.ws, ["switch", "-c", "agent/check-shutdown"])
        self.directory = self.root / "runs" / self.t["id"]
        self.directory.mkdir(parents=True)
        self.context = dict(
            sessionId=self.t["id"], runId="a" * 32, actionId="b" * 32,
            role="executor", tool="run_project_check", nativeExecutor=True,
        )
        self.addCleanup(reset_call, set_call(self.context))

    def _join_worker_and_remove_temp(self):
        self.finish_launch.set()
        if self.worker is not None:
            self.worker.join(10)
            self.assertFalse(self.worker.is_alive(), "check worker still owns the temporary database")
        self.temp.cleanup()

    def _fail_launch(self, *args, **kwargs):
        self.worker = threading.current_thread()
        self.launch_ready.set()
        if not self.finish_launch.wait(10):
            raise TimeoutError("test did not release check preparation")
        raise workbench.Problem("verification_retire_failed", "fixture preparation failed", 409)

    def _query_preparation_failure(self):
        started = check_sessions.start(
            self.execution_root, self.context,
            dict(resource_id=self.r["id"], script="assert True", yield_time_ms=0), self.directory,
        )
        self.assertTrue(self.launch_ready.wait(5), started)
        self.assertNotIn("processId", started)
        operation_id = started["operationId"]
        self.finish_launch.set()
        observed = check_sessions.query(
            self.execution_root, self.context,
            dict(resource_id=self.r["id"], operation_id=operation_id, wait_ms=5000),
        )
        self.assertEqual(observed["code"], "verification_retire_failed", observed)
        self.assertEqual(observed["execution"], dict(executed=False, state="failed", exitCode=None))
        return operation_id

    def _shutdown(self):
        return workbench.handle("POST", "/api/v2/lifecycle", {}, {"confirm": True}, self.sv)

    def test_shutdown_waits_until_publish_releases_sqlite(self):
        connection_open = threading.Event()
        release_connection = threading.Event()
        publishing = threading.Event()
        phases = Queue()
        publish = check_sessions.publish_result
        database = code_service.database

        def publish_with_gate(*args):
            publishing.set()
            publish(*args)

        @contextmanager
        def gate_publish_connection():
            with database() as connection:
                if (publishing.is_set() and threading.current_thread() is self.worker
                        and not connection_open.is_set()):
                    connection_open.set()
                    if not release_connection.wait(10):
                        raise TimeoutError("test did not release the publication connection")
                yield connection

        def observe_shutdown_wait(delay):
            if not release_connection.is_set():
                phases.put("waiting for publication")
                if not release_connection.wait(10):
                    raise TimeoutError("test did not release shutdown")
            time.sleep(delay)

        def shutdown():
            response = self._shutdown()
            phases.put("returned response")
            return response

        with (
            patch.object(workbench, "launch", side_effect=self._fail_launch),
            patch.object(check_sessions, "publish_result", side_effect=publish_with_gate),
            patch.object(code_service, "database", side_effect=gate_publish_connection),
            patch.object(workbench, "time", wraps=time) as shutdown_clock,
            ThreadPoolExecutor(max_workers=1) as requests,
        ):
            shutdown_clock.sleep.side_effect = observe_shutdown_wait
            try:
                operation_id = self._query_preparation_failure()
                self.assertTrue(connection_open.wait(5))
                self.assertFalse(code_service.operation(self.t["id"], operation_id).get("backgroundPublished"))
                request = requests.submit(shutdown)
                self.assertEqual(phases.get(timeout=5), "waiting for publication")
            finally:
                release_connection.set()
            status, receipt = request.result(timeout=10)
        self.assertEqual(status, 200)
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["pendingCheckReceipts"], [])
        self.assertTrue(code_service.operation(self.t["id"], operation_id)["backgroundPublished"])

    def test_shutdown_reports_failed_publication_and_recovery_reuses_original_operation(self):
        with patch.object(workbench, "launch", side_effect=self._fail_launch) as launch:
            with (
                patch.object(check_sessions, "publish_result", side_effect=OSError("fixture publication failed")),
                patch.object(threading, "excepthook") as thread_error,
            ):
                operation_id = self._query_preparation_failure()
                self.worker.join(10)
                self.assertFalse(self.worker.is_alive())
            for call in thread_error.call_args_list:
                self.assertEqual(str(call.args[0].exc_value), "fixture publication failed")

            status, receipt = self._shutdown()
            self.assertEqual(status, 200)
            self.assertFalse(receipt["ok"], receipt)
            self.assertEqual(receipt["pendingCheckReceipts"], [operation_id])
            self.assertFalse(code_service.operation(self.t["id"], operation_id).get("backgroundPublished"))

            check_sessions.recover()
            check_sessions.recover()
            launch.assert_called_once()

        self.assertTrue(code_service.operation(self.t["id"], operation_id)["backgroundPublished"])
        lines = (self.directory / "events.jsonl").read_text(encoding="utf-8").splitlines()
        events = [json.loads(line) for line in lines]
        terminal = [event for event in events if event.get("backgroundCheck")]
        self.assertEqual([event["operationId"] for event in terminal], [operation_id])

    def test_shutdown_does_not_report_all_clear_if_receipt_enumeration_fails(self):
        with patch.object(check_sessions, "unpublished_receipt_ids", side_effect=OSError()):
            status, receipt = self._shutdown()
        self.assertEqual(status, 200)
        self.assertFalse(receipt["ok"], receipt)
        self.assertIn("checkReceiptReadError", receipt)


if __name__ == "__main__":
    unittest.main()
