"""Background Grok video acceptance, ownership, and recovery with a provider fixture."""

import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from loop import grok_imagine, imagine_jobs as J, permissions, workbench as W
from loop.filelock import atomic_json
from tools.test_conversations import ConversationFixture


class ImagineJobTests(ConversationFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        code, thread = self.call("POST")
        self.assertEqual(code, 200)
        self.ident = thread["id"]
        self.directory = self.root / self.ident
        self.directory.mkdir(exist_ok=True)
        self.source = dict(sessionId=self.ident, runId="run-1", actionId="action-1",
                           role="executor", nativeExecutor=True, tool="generate_video")
        self.connection = grok_imagine.Connection("https://api.x.ai/v1", "fixture")
        self.track = threading.Event()
        self.release = threading.Event()
        self._patch(W.RT, "read", return_value={"run_id": "run-1"})
        self.approve = self._patch(permissions, "authorize")
        self._patch(grok_imagine, "connection", return_value=self.connection)
        self.submit = self._patch(grok_imagine, "submit_video", return_value="provider-grok-1")
        self.poll = self._patch(
            grok_imagine, "poll_video",
            return_value={"status": "done", "url": "https://vidgen.x.ai/fixture.mp4"},
        )
        self.video = (Path(__file__).with_name("fixtures") / "video-attachments" / "blue-red.mp4").read_bytes()
        self._patch(grok_imagine, "download_video", side_effect=self._download)
        self.workers = []
        self._patch(J, "_start_worker", side_effect=self._start)
        self.addCleanup(self._join_workers)

    def _patch(self, target, prop, **kwargs):
        mock = patch.object(target, prop, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def _start(self, path, ident):
        worker = threading.Thread(target=J._work, args=(path, ident), daemon=True)
        self.workers.append(worker)
        worker.start()

    def _join_workers(self):
        self.release.set()
        for worker in self.workers:
            worker.join(8)
            self.assertFalse(worker.is_alive(), "video fixture worker did not finish")

    def _download(self, url, handle, *, cancelled, max_bytes):
        self.assertEqual(url, "https://vidgen.x.ai/fixture.mp4")
        self.assertLess(len(self.video), max_bytes)
        self.assertFalse(cancelled())
        handle.write(self.video)
        return len(self.video)

    def _enqueue(self):
        return J.enqueue(self.ident, self.directory, self.source, prompt="a blue square",
                         title="生成视频", connection_id=self.connection.identity,
                         duration=1, validate_live=lambda: None)

    def _events(self):
        events = self.directory / "events.jsonl"
        return [row for line in events.read_text(encoding="utf8").splitlines()
                if (row := json.loads(line))["act"] == J.RESULT_EVENT]

    def _restore(self, state, **fields):
        operation = J.operation_identity(self.source)
        path = J._path(self.directory, operation)
        row = dict(source=self.source, operationId=operation, title="生成视频",
                   connection=self.connection.identity, state=state, prompt="a blue square",
                   params={}, **fields)
        atomic_json(path, row)
        J.recover(self.sv._resolve_sid)
        self._join_workers()
        return path

    def test_enqueue_returns_while_submit_is_busy_and_result_arrives_in_original_chat(self):
        def blocked_submit(*args, **kwargs):
            self.track.set()
            self.release.wait(8)
            return "provider-grok-1"

        self.submit.side_effect = blocked_submit
        queued = self._enqueue()
        self.assertEqual(queued["state"], "queued")
        self.assertTrue(queued["background"])
        self.assertTrue(self.track.wait(5), "provider submission did not start")
        self.assertEqual(self.approve.call_args.args[0]["kind"], "generate-video")
        self.assertEqual(self.approve.call_args.args[0]["prompt"], "a blue square")
        self.assertEqual(self._enqueue()["operationId"], queued["operationId"])
        self.approve.assert_called_once()
        self._join_workers()
        self.submit.assert_called_once()
        out = J.job_status(self.ident, self.directory, queued["operationId"])
        self.assertEqual(out["state"], "completed")
        self.assertEqual(out["artifact"]["bytes"], len(self.video))
        event, = self._events()
        self.assertEqual(event["run_id"], "run-1")
        self.assertEqual(event["operationId"], queued["operationId"])
        self.assertIn(out["artifact"]["ref"], event["text"])
        self.assertEqual(event["state"], "completed")
        _, other = self.call("POST")
        with self.assertRaises(W.Problem) as denied:
            J.job_status(other["id"], self.root / other["id"], queued["operationId"])
        self.assertEqual(denied.exception.status, 404)

    def test_recovery_polls_saved_provider_id_without_resubmitting(self):
        path = self._restore("polling", requestId="original-provider-id")
        self.submit.assert_not_called()
        self.poll.assert_called_once_with(self.connection, "original-provider-id")
        self.assertEqual(J.job_status(self.ident, self.directory, path.stem)["state"], "completed")

    def test_interrupted_submit_reports_unknown_exactly_once_without_replay(self):
        path = self._restore("submitting")
        self.submit.assert_not_called()
        self.poll.assert_not_called()
        self.assertEqual(J.job_status(self.ident, self.directory, path.stem)["state"], "unknown")
        # Crash boundary after the durable event append but before recording successful delivery.
        row = J._read(path, self.ident)
        atomic_json(path, dict(row, resultPublished=False))
        J.recover(self.sv._resolve_sid)
        self._join_workers()
        event, = self._events()
        self.assertEqual(event["state"], "unknown")
        self.assertTrue(J._read(path, self.ident)["resultPublished"])

    def test_approval_denial_does_not_enqueue_or_submit(self):
        self.approve.side_effect = W.Problem("approval_denied", "用户拒绝", 403)
        with self.assertRaises(W.Problem) as denied:
            self._enqueue()
        self.assertEqual(denied.exception.code, "approval_denied")
        self.submit.assert_not_called()
        self.assertEqual(self.workers, [])
        self.assertFalse(J._path(self.directory, J.operation_identity(self.source)).exists())


if __name__ == "__main__":
    unittest.main()
