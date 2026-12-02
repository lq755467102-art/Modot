"""Owned preview process/port/readiness behavior through the capability service."""

import os
from pathlib import Path
import socket
import sys
import time
import unittest
from unittest.mock import patch
from tools.test_conversations import ConversationFixture
import tools.test_agent_code as code_fixtures
from loop import workbench as W, projects
from loop.tools import set_call, reset_call


class ApplicationPreviewTests(ConversationFixture, unittest.TestCase):
    setup_code = code_fixtures.AgentCodeTests.setup_code
    grant = code_fixtures.AgentCodeTests.grant

    def setUp(self):
        super().setUp()
        # The Windows process controller reads the data directory in a fresh
        # interpreter, where the parent fixture's data_root patch is absent.
        environment = patch.dict(os.environ, {"HARNESS_DATA": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)
        from loop import permissions

        status, _ = permissions.route("POST", [], {
            "mode": "full", "expectedRevision": 1, "confirm": True,
        })
        self.assertEqual(status, 200)

    def set_session_permission(self, mode):
        path = f"/{self.t['id']}/permissions"
        status, before = self.call("GET", path)
        self.assertEqual(status, 200, before)
        status, after = self.call("POST", path, {
            "mode": mode, "expectedRevision": before["revision"], "confirm": True,
        })
        self.assertEqual(status, 200, after)
        self.assertEqual(after["mode"], mode)

    def test_restricted_preview_rejected_before_creating_a_process(self):
        from loop import previews

        self.setup_code()
        token = set_call(dict(
            sessionId=self.t["id"], runId="restricted", actionId="start",
            tool="start_application",
        ))
        self.addCleanup(reset_call, token)
        def assert_rejected(code):
            with patch.object(W, "launch") as launch:
                result = previews.invoke(
                    self.execution_root, "preview-start", resource_id=self.r["id"],
                    expected_revision=W.current_revision(self.ws),
                    argv=[sys.executable, "-m", "http.server", "{port}"],
                )
            self.assertFalse(result["ok"], result)
            self.assertEqual(result["code"], code)
            launch.assert_not_called()

        self.set_session_permission("full")
        assert_rejected("protected_branch")
        for branch in ("master", "agent/preview-transport"):
            if branch != "master":
                W.safe_git(self.ws, ["switch", "-c", branch])
            for mode in ("ask", "auto"):
                with self.subTest(branch=branch, mode=mode):
                    self.set_session_permission(mode)
                    assert_rejected("sandbox_transport")
        self.assertEqual(previews.list_previews(self.t["id"])["previews"], [])

    def cleanup_owned_preview(self,app):
        import time
        from loop import previews
        previews.stop(self.t['id'],app['id'])
        deadline=time.monotonic()+10
        while app['processId'] in W._processes and time.monotonic()<deadline:time.sleep(.05)
        self.assertNotIn(app['processId'],W._processes,
            'source receipt collector must finish before fixture deletion')

    def test_shutdown_waits_for_real_owned_preview_after_version_receipt(self):
        from loop import previews,change_history
        self.setup_code();W.safe_git(self.ws,['switch','-c','agent/shutdown-preview'])
        token=set_call(dict(sessionId=self.t['id'],runId='shutdown',actionId='start',tool='start_application'))
        self.addCleanup(reset_call,token)
        value=previews.invoke(self.execution_root,'preview-start',resource_id=self.r['id'],
            expected_revision=W.current_revision(self.ws),argv=[sys.executable,'-m','http.server','{port}','--bind','127.0.0.1'])
        self.assertTrue(value['ok'],value)
        status,receipt=W.handle('POST','/api/v2/lifecycle',{},dict(confirm=True),self.sv)
        self.assertEqual(status,200);self.assertTrue(receipt['ok'],receipt)
        self.assertEqual(receipt['pendingProcessReceipts'],[])
        self.assertNotIn(value['preview']['processId'],W._processes)
        self.assertEqual(change_history.detail(self.t['id'],value['changeId'])['state'],'observed')

    def test_registration_failure_requests_owned_stop_and_retains_source_receipt(self):
        from unittest.mock import patch
        from loop import previews,change_history
        import time
        self.setup_code()
        W.safe_git(self.ws,['switch','-c','agent/preview-receipt'])
        token=set_call(dict(sessionId=self.t['id'],runId='fixture',actionId='start',tool='start_application'))
        self.addCleanup(reset_call,token)
        original=previews.atomic_json
        def fail_process_registration(path,value):
            if Path(path).parent==W.home()/'processes':raise OSError('fixture process registration failure')
            return original(path,value)
        with patch.object(previews,'atomic_json',side_effect=fail_process_registration):
            result=previews.invoke(self.execution_root,'preview-start',resource_id=self.r['id'],
                expected_revision=W.current_revision(self.ws),
                argv=[sys.executable,'-c','import time;time.sleep(60)','{port}'])
        self.assertFalse(result['ok'])
        pid=result['preview']['processId']
        deadline=time.monotonic()+10
        while pid in W._processes and time.monotonic()<deadline:time.sleep(.05)
        self.assertNotIn(pid,W._processes)
        self.assertEqual(change_history.detail(self.t['id'],result['preview']['changeId'])['state'],'observed')

    def test_non_object_readiness_observation_is_unknown_and_owned_stop_survives(self):
        import json
        from loop import previews

        self.setup_code()
        W.safe_git(self.ws, ["switch", "-c", "agent/corrupt-observation"])
        token = set_call(
            dict(
                sessionId=self.t["id"],
                runId="corrupt-preview",
                actionId="start",
                tool="start_application",
            )
        )
        try:
            result = previews.invoke(
                self.execution_root,
                "preview-start",
                resource_id=self.r["id"],
                expected_revision=W.current_revision(self.ws),
                argv=[
                    sys.executable,
                    "-m",
                    "http.server",
                    "{port}",
                    "--bind",
                    "127.0.0.1",
                ],
            )
            self.assertTrue(result["ok"], result)
            aid = result["preview"]["id"]

            def cleanup_owned():
                import time

                previews.stop(self.t["id"], aid)
                deadline = time.monotonic() + 8
                while (
                    result["preview"]["processId"] in W._processes
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.05)

            self.addCleanup(cleanup_owned)
            observation = previews.record_path(self.t["id"], aid).with_suffix(".ready")
            for value in ([], None, 0, "invalid observation"):
                observation.write_text(json.dumps(value), encoding="utf8")
                actual = previews.invoke(
                    self.execution_root,
                    "preview-status",
                    resource_id=self.r["id"],
                    preview_id=aid,
                )
                self.assertEqual(actual["preview"]["state"], "unknown")
                self.assertTrue(actual["preview"].get("canStop"))
                self.assertEqual(
                    previews.list_previews(self.t["id"])["previews"][0]["state"],
                    "unknown",
                )
            from loop import legacy_migration

            W.atomic_json(
                legacy_migration.format_path(), {"schemaVersion": 99, "minWriter": 99}
            )
            status, stopped = self.call(
                "POST", "/" + self.t["id"] + "/previews/" + aid + "/stop", {}
            )
            self.assertEqual(status, 200, stopped)
            self.assertTrue(stopped["stopRequested"])
            import time

            deadline = time.monotonic() + 8
            process_id = result["preview"]["processId"]
            while (
                W.process_record(process_id)["state"]
                in {"running", "starting", "stopping"}
                and time.monotonic() < deadline
            ):
                time.sleep(0.05)
            self.assertEqual(W.process_record(process_id)["state"], "interrupted")
            from loop import change_history
            self.assertEqual(change_history.detail(self.t['id'],result['changeId'])['state'],'observed')
        finally:
            reset_call(token)

    def test_real_preview_owns_port_version_and_expires_after_stop(self):
        from loop import previews

        self.setup_code()
        W.safe_git(self.ws, ["switch", "-c", "agent/preview"])
        project=Path(self.ws['path'])
        (project/'health').write_text('{"ready":true}',encoding='utf8')
        (project/'index.html').write_text('<h1>Actual application page</h1>',encoding='utf8')
        token = set_call(
            {
                "sessionId": self.t["id"],
                "runId": "preview-test",
                "actionId": "start-preview",
                "tool": "start_application",
            }
        )
        occupied = socket.socket()
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        self.addCleanup(occupied.close)
        try:
            value = previews.invoke(
                self.execution_root,
                "preview-start",
                resource_id=self.r["id"],
                argv=[
                    sys.executable,
                    "-m",
                    "http.server",
                    "{port}",
                    "--bind",
                    "127.0.0.1",
                ],
                expected_revision=W.current_revision(self.ws),
                requested_port=occupied.getsockname()[1],
                ready_path='/health',
                entry_path='/',
            )
            self.assertTrue(value["ok"], value)
            app = value["preview"]
            self.assertEqual(app["state"], "ready")
            self.assertNotEqual(app["port"], occupied.getsockname()[1])
            self.assertEqual(app["revision"], W.current_revision(self.ws))
            self.assertEqual(app["source"]["actionId"], "start-preview")
            self.assertTrue(app['url'].endswith('/'))
            self.assertTrue(app['readyUrl'].endswith('/health'))
            import urllib.request
            with urllib.request.urlopen(app['url']) as page:self.assertIn(b'Actual application page',page.read())
            with urllib.request.urlopen(app['readyUrl']) as page:self.assertIn(b'"ready":true',page.read())
            self.addCleanup(self.cleanup_owned_preview,app)
            process = W._processes.pop(app["processId"])
            try:
                recovered = previews.stop(self.t["id"], app["id"])
                self.assertEqual(recovered["state"], "unknown")
                self.assertIsNone(process.poll())
            finally:
                W._processes[app["processId"]] = process
            resource_id = self.r["id"]
            status, stored = self.grant(permission="none", confirm=True)
            self.assertEqual(status, 200, stored)
            self.assertEqual(stored["permission"], "none")
            self.assertEqual(
                [resource["id"] for resource in projects.snapshot(self.t["id"])["resources"]],
                [resource_id],
            )
            scope_path = f"/{self.t['id']}/scope"
            status, unselected = self.call("POST", scope_path, {
                "projectId": self.p["id"], "resourceIds": [],
            })
            self.assertEqual(status, 200, unselected)
            self.assertEqual(unselected["projectId"], self.p["id"])
            self.assertEqual(projects.snapshot(self.t["id"])["resources"], [])
            preview_path = f"/{self.t['id']}/previews"
            status, listed = self.call("GET", preview_path)
            self.assertEqual(status, 200, listed)
            self.assertEqual([item["id"] for item in listed["previews"]], [app["id"]])
            self.assertTrue(listed["previews"][0]["canStop"], listed)

            status, reselected = self.call("POST", scope_path, {
                "projectId": self.p["id"], "resourceIds": [resource_id],
            })
            self.assertEqual(status, 200, reselected)
            self.set_session_permission("ask")
            scope = projects.snapshot(self.t["id"])
            self.assertEqual(scope["resources"], [])
            self.assertEqual([resource["id"] for resource in scope["unavailable"]], [resource_id])
            from loop.policy import Policy

            self.assertTrue(
                Policy("readonly", root=self.execution_root).check(
                    "stop_application",
                    {"resource_id": self.r["id"], "preview_id": app["id"]},
                    kind="lifecycle",
                )[0]
            )
            cleaned = previews.invoke(
                self.execution_root,
                "preview-stop",
                resource_id=self.r["id"],
                preview_id=app["id"],
            )
            self.assertTrue(cleaned["ok"], cleaned)
            self.assertTrue(cleaned["preview"]["stopRequested"], cleaned)
            deadline = time.monotonic() + 5
            while (observed := previews.inspect(self.t["id"], app["id"]))["state"] != "expired":
                self.assertLess(time.monotonic(), deadline, observed)
                time.sleep(.05)
            after_stop = projects.snapshot(self.t["id"])
            for key in ("projectId", "resources", "unavailable"):
                self.assertEqual(after_stop[key], scope[key])
        finally:
            reset_call(token)

    def test_launch_failure_and_unready_http_cleanup(self):
        from loop import previews

        self.setup_code()
        W.safe_git(self.ws, ["switch", "-c", "agent/preview-failures"])
        token = set_call(
            {
                "sessionId": self.t["id"],
                "runId": "preview-failures",
                "actionId": "failure-start",
                "tool": "start_application",
            }
        )
        try:
            base = {
                "resource_id": self.r["id"],
                "expected_revision": W.current_revision(self.ws),
            }
            missing = previews.invoke(
                self.execution_root,
                "preview-start",
                **base,
                argv=["fixture-missing-executable", "{port}"],
            )
            self.assertFalse(missing["ok"])
            self.assertEqual(missing["preview"]["state"], "failed")
            import time

            with patch.object(previews, "STARTUP_TIMEOUT", 3):
                value = previews.invoke(
                    self.execution_root,
                    "preview-start",
                    **base,
                    argv=[
                        sys.executable,
                        "-m",
                        "http.server",
                        "{port}",
                        "--bind",
                        "127.0.0.1",
                    ],
                    ready_path="/not-found-fixture",
                )
            self.assertFalse(value["ok"], value)
            app = value["preview"]
            self.assertTrue(app["startupTimedOut"])
            deadline = time.monotonic() + 10
            while app["processId"] in W._processes and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertNotIn(app["processId"], W._processes)
            self.assertEqual(previews.inspect(self.t["id"], app["id"])["state"], "failed")
        finally:
            reset_call(token)

    def test_rpc_receipts_are_conversation_bound_and_pid_lineage_is_monotonic(self):
        from loop import agent_gateway, port_owner
        from unittest.mock import patch

        context = {
            "sessionId": "conversation-a",
            "runId": "run",
            "actionId": "action",
            "tool": "inspect_application",
        }
        body = {
            "context": context,
            "operation": "preview-status",
            "args": {"resource_id": "r", "preview_id": "a"},
        }
        receipt = agent_gateway.request_id(context)
        agent_gateway.validate_call("conversation-a", body, receipt)
        with self.assertRaises(W.Problem):
            agent_gateway.validate_call("conversation-b", body, receipt)
        with self.assertRaises(W.Problem):
            agent_gateway.validate_call("conversation-a", body, "other-receipt")
        with patch.object(
            port_owner.RT,
            "identity",
            side_effect=lambda pid: {1: "200", 2: "100", 3: "300"}.get(pid),
        ):
            self.assertFalse(port_owner.ancestry_owned({3}, {3: 2, 2: 1}, 1, "200"))
        with patch.object(
            port_owner.RT,
            "identity",
            side_effect=lambda pid: {1: "200", 2: "250", 3: "300"}.get(pid),
        ):
            self.assertTrue(port_owner.ancestry_owned({3}, {3: 2, 2: 1}, 1, "200"))

    def test_run_capability_rotates_and_does_not_survive_process_exit(self):
        import subprocess
        from types import SimpleNamespace
        from unittest.mock import patch
        from loop import agent_gateway

        _, thread = self.call("POST")
        process = subprocess.Popen(
            [sys.executable, "-c", "import time;time.sleep(10)"],
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        server = SimpleNamespace(PROCS={thread["id"]: process})
        with patch.object(agent_gateway, "origin", "http://127.0.0.1:1"):
            first = agent_gateway.environment(thread["id"])["HARNESS_AGENT_TOKEN"]
            agent_gateway.bind(thread["id"], process)
            self.assertEqual(agent_gateway.authorize(first, server), thread["id"])
            second = agent_gateway.environment(thread["id"])["HARNESS_AGENT_TOKEN"]
            self.assertIsNone(agent_gateway.authorize(first, server))
            agent_gateway.bind(thread["id"], process)
            self.assertEqual(agent_gateway.authorize(second, server), thread["id"])
            self.assertIsNone(agent_gateway.authorize("é", server))
            process.terminate()
            process.wait(timeout=3)
            self.assertIsNone(agent_gateway.authorize(second, server))

    def test_expired_run_waiting_for_writer_lock_cannot_start_application(self):
        import threading
        import time
        from concurrent.futures import ThreadPoolExecutor
        from loop import previews
        from loop.filelock import FileLock

        self.setup_code()
        W.safe_git(self.ws, ["switch", "-c", "agent/expired-preview"])
        expired = threading.Event()

        def validate():
            if expired.is_set():
                raise W.Problem("expired_run", "run ended", 403)

        def invoke():
            token = set_call(
                {
                    "sessionId": self.t["id"],
                    "runId": "expired",
                    "actionId": "queued",
                    "tool": "start_application",
                }
            )
            try:
                return previews.invoke(
                    self.execution_root,
                    "preview-start",
                    resource_id=self.r["id"],
                    argv=[sys.executable, "-m", "http.server", "{port}"],
                    expected_revision=W.current_revision(self.ws),
                    validate_live=validate,
                )
            finally:
                reset_call(token)

        with ThreadPoolExecutor(1) as pool:
            with FileLock(W.writer_lock_path(self.ws["path"])):
                result = pool.submit(invoke)
                time.sleep(1)
                expired.set()
            self.assertFalse(result.result(timeout=10)["ok"])
        self.assertEqual(previews.list_previews(self.t["id"])["previews"], [])

    def test_probe_has_total_header_deadline(self):
        import os
        import socketserver
        import threading
        import time
        from loop import previews, runtime

        class Slow(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.recv(2048)
                try:
                    for value in b"HTTP/1.1 200 OK\r\nX-Slow: never ends":
                        self.request.sendall(bytes([value]))
                        time.sleep(0.12)
                except OSError:
                    pass

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True

        with Server(("127.0.0.1", 0), Slow) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                port = server.server_address[1]
                before = __import__("time").monotonic()
                self.assertIsNone(
                    previews.probe(
                        {"port": port, "url": f"http://127.0.0.1:{port}/"},
                        {"pid": os.getpid(), "identity": runtime.identity(os.getpid())},
                    )
                )
                self.assertLess(time.monotonic() - before, 2)
            finally:
                server.shutdown()


if __name__ == "__main__":
    unittest.main()
