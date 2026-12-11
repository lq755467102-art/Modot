"""Project-shell dispatch preserves both its synchronous and hosted contracts."""

import os
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from loop import check_sessions, project_processes


class ProjectProcessLaunchTests(unittest.TestCase):
    root = Path("fixture-session")
    resource = "fixture-resource"
    argv = ["python", "probe.py"]
    source = {
        "sessionId": "fixture-thread",
        "runId": "run",
        "actionId": "action",
        "nativeExecutor": True,
    }
    host = {
        "HARNESS_AGENT_URL": "http://127.0.0.1:1/api/agent-tools",
        "HARNESS_AGENT_TOKEN": "fixture-token",
    }

    def setUp(self):
        context = patch.object(project_processes, "current_call", return_value=self.source)
        context.start()
        self.addCleanup(context.stop)
        sync_run = patch.object(project_processes.project_shell, "run", return_value={"ok": True})
        self.sync_run = sync_run.start()
        self.addCleanup(sync_run.stop)

    def launch(self, **options):
        return project_processes.launch(self.root, self.resource, self.argv, **options)

    def test_sync_compatibility_without_background_options(self):
        with patch.dict(os.environ, {}, clear=True):
            receipt = self.launch(timeout=17, outside_reason="compatibility test")
        self.assertEqual(receipt, {"ok": True})
        self.sync_run.assert_called_once_with(
            self.root, self.resource, self.argv, 17, "compatibility test"
        )

    def test_background_options_require_host_before_command_start(self):
        option_cases = ({"yield_time_ms": 0}, {"yield_time_ms": 250}, {"await_result": True})
        host_cases = (
            (self.source, {}),
            (self.source, {"HARNESS_AGENT_URL": self.host["HARNESS_AGENT_URL"]}),
            (dict(self.source, nativeExecutor=False), self.host),
        )
        with patch.object(project_processes.agent_gateway, "call") as host_call:
            for source, host in host_cases:
                with patch.dict(os.environ, host, clear=True), patch.object(
                    project_processes, "current_call", return_value=source
                ):
                    for options in option_cases:
                        with self.subTest(native=source["nativeExecutor"], host_set=len(host), options=options):
                            receipt = self.launch(**options)
                            self.assertFalse(receipt["ok"])
                            self.assertEqual(receipt["code"], "host_required")
        host_call.assert_not_called()
        self.sync_run.assert_not_called()

    def host_view(self, *, staged=True, bound=True):
        context = SimpleNamespace(marker=Path("fixture-draft.json")) if staged else None
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(
            patch.object(project_processes.project_shell, "_resolve_shell_target", return_value=(
                None, {"id": self.resource} if bound else None, None, None, "."
            ))
        )
        stack.enter_context(patch.object(project_processes.project_task_view, "for_action", return_value=context))

    def test_forwards_background_options_to_host(self):
        self.host_view()
        reply = {"ok": True, "operationId": "original-operation", "awaitResult": True}
        with patch.dict(os.environ, self.host, clear=True), patch.object(
            project_processes.agent_gateway, "call", return_value=reply
        ) as host_call:
            self.assertEqual(self.launch(yield_time_ms=0, await_result=True), reply)
        host_call.assert_called_once_with(
            "shell-start", resource_id=self.resource, argv=self.argv, timeout=None,
            outside_reason=None, yield_time_ms=0, await_result=True, draft_id="fixture-draft",
        )
        self.sync_run.assert_not_called()

    def test_host_command_without_a_draft_still_uses_background_service(self):
        self.host_view(staged=False, bound=False)
        cwd = str(self.root.resolve())
        reply = {"ok": True, "operationId": "original-operation", "background": True}
        with patch.dict(os.environ, self.host, clear=True), patch.object(
            project_processes.agent_gateway, "call", return_value=reply
        ) as host_call:
            result = project_processes.launch(self.root, argv=self.argv, cwd=cwd, yield_time_ms=0,
                                             await_result=True)
        self.assertEqual(result, reply)
        host_call.assert_called_once_with(
            "shell-start", resource_id=None, argv=self.argv, cwd=cwd, timeout=None, outside_reason=None,
            yield_time_ms=0, await_result=True, draft_id=None,
        )
        self.sync_run.assert_not_called()

    def test_unconfirmed_host_keeps_original_operation_without_sync_replay(self):
        self.host_view()
        # Model what the RPC layer returns if the host accepted the command
        # but the launch response was lost.
        with patch.dict(os.environ, self.host, clear=True), patch(
            "loop.tools.current_call", return_value=self.source
        ), patch.object(project_processes.agent_gateway, "_request", return_value={
            "ok": False, "code": "unknown",
        }) as request:
            receipt = self.launch(yield_time_ms=0, await_result=True)
        original = check_sessions.operation_identity(self.source)
        self.assertEqual(receipt["operationId"], original)
        self.assertEqual(receipt["execution"]["state"], "unknown")
        self.assertEqual(receipt["readOutput"]["operation_id"], original)
        request.assert_called_once()
        self.sync_run.assert_not_called()
