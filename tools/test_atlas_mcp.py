"""Offline MCP checks including a real Atlas stdio subprocess."""

import json
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "atlas-core"), str(ROOT / "atlas-mcp")]

from atlas_mcp.protocol import Protocol


_TOOL_NAMES = {
    "atlas_scan_delta", "atlas_record_binding", "atlas_record_behavior",
    "atlas_attach_receipt", "atlas_check_consistency", "atlas_open_view",
}


class _Peer:
    def __init__(self, project, cache, receipts, stderr):
        self._replies = Queue()
        self._id = 0
        self._stderr = stderr
        self._process = subprocess.Popen(
            [
                sys.executable, "-X", "utf8", "-B", str(ROOT / "atlas-mcp" / "run_atlas.py"),
                "--project", str(project), "--cache", str(cache),
                "--max-files", "24", "--max-file-bytes", "2048",
                "--receipts", str(receipts),
            ],
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
        )
        self._reader = Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        with self._process.stdout as pipe:
            for line in pipe:
                self._replies.put(line)
        self._replies.put(None)

    def close(self):
        self._process.stdin.close()
        try:
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(timeout=10)
        self._reader.join(timeout=2)

    def notify(self, method, params):
        self._send(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}).encode("utf-8"))

    def _send(self, raw):
        self._process.stdin.write(raw + b"\n")
        self._process.stdin.flush()

    def raw(self, raw):
        try:
            self._send(raw)
            reply = self._replies.get(timeout=15)
        except (BrokenPipeError, Empty):
            reply = None
        if reply is None:
            self._stderr.seek(0)
            detail = self._stderr.read().decode("utf-8", errors="replace")
            raise AssertionError(f"Atlas did not reply on stdio: {detail}")
        try:
            return json.loads(reply)
        except ValueError as error:
            raise AssertionError("Atlas wrote a non-JSON MCP frame to stdout.") from error

    def request(self, method, params=None):
        self._id += 1
        return self.raw(json.dumps({
            "jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {},
        }).encode("utf-8"))


class ProtocolDispatchTests(unittest.TestCase):
    def test_invalid_inputs_and_notifications_cannot_dispatch_tools(self):
        class Service:
            calls = []

            def call(self, name, arguments):
                self.calls.append((name, arguments))
                return {"called": name}

        service = Service()
        protocol = Protocol(service)
        for parameters in (
            {"name": "unregistered", "arguments": {"runId": "run"}},
            {"name": "atlas_scan_delta", "arguments": {"runId": "run", "changedPaths": "main.py"}},
            {"name": "atlas_scan_delta", "arguments": {"runId": "run", "changedPaths": ["../outside.py"]}},
            {"name": "atlas_attach_receipt", "arguments": {
                "runId": "run", "evidenceRef": "actual", "stepId": "step", "outcome": "passed",
            }},
        ):
            with self.subTest(parameters=parameters):
                reply = protocol.dispatch({
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": parameters,
                })
                self.assertEqual(-32602, reply["error"]["code"])
        self.assertIsNone(protocol.dispatch({
            "jsonrpc": "2.0", "method": "tools/call",
            "params": {"name": "atlas_scan_delta", "arguments": {"runId": "run"}},
        }))
        self.assertEqual([], service.calls)
        ok = protocol.dispatch({
            "jsonrpc": "2.0", "id": "scan", "method": "tools/call",
            "params": {"name": "atlas_scan_delta", "arguments": {"runId": "run"}},
        })
        self.assertEqual("scan", ok["id"])
        self.assertEqual([("atlas_scan_delta", {"runId": "run"})], service.calls)
        self.assertEqual(ok["result"]["structuredContent"], json.loads(ok["result"]["content"][0]["text"]))


class AtlasStdioTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-stdio-")))
        self.root = temp / "project"
        self.root.mkdir()
        self.receipts = temp / "host-receipts"
        self.receipts.mkdir()
        (self.root / "app.py").write_text(
            "from helper import read_order\nLABEL = 'left\u2028right'\n"
            "def review():\n    return read_order()\n", encoding="utf-8",
        )
        self.helper = self.root / "helper.py"
        self.helper.write_text("def read_order():\n    return 7\n", encoding="utf-8")
        (self.root / ".env").write_text("UNSCANNED_FIXTURE=1\n", encoding="utf-8")
        stderr = self.enterContext(tempfile.TemporaryFile())
        self.peer = _Peer(self.root, temp / "cache", self.receipts, stderr)
        self.addCleanup(self.peer.close)

    def initialize(self, version):
        reply = self.peer.request("initialize", {
            "protocolVersion": version, "capabilities": {},
            "clientInfo": {"name": "atlas-stdio-probe", "version": "1"},
        })
        self.assertEqual(version, reply["result"]["protocolVersion"])
        self.assertIn("tools", reply["result"]["capabilities"])
        self.peer.notify("notifications/initialized", {})

    def call(self, name, **fields):
        reply = self.peer.request("tools/call", {
            "name": name, "arguments": {"runId": "offline-probe", **fields},
        })
        self.assertNotIn("error", reply)
        result = reply["result"]
        self.assertFalse(result.get("isError"), result["content"][0]["text"])
        payload = result["structuredContent"]
        self.assertEqual(payload, json.loads(result["content"][0]["text"]))
        return payload

    def record_step(self, snapshot, step_id="review-order", title="Read order"):
        graph = snapshot["document"]["codeGraph"]
        entry = next(node for node in graph["nodes"] if node["id"] == "app.py#review")
        fingerprint = next(row["fingerprint"] for row in graph["files"] if row["path"] == entry["path"])
        anchor = {
            "path": entry["path"], "symbolId": entry["id"], "startLine": entry["startLine"],
            "endLine": entry["endLine"], "sha256": fingerprint,
        }
        step = {
            "id": step_id, "title": title, "location": "/orders",
            "codeAnchors": [anchor], "riskTags": ["read_only"],
        }
        output = self.call("atlas_record_behavior", step=step)
        recorded = next(step for step in output["document"]["behaviorPlane"]["steps"] if step["id"] == step_id)
        self.assertEqual(("planned", "ai_report"), (recorded["status"], recorded["provenance"]))
        return anchor, output["revision"]

    def export_receipt(self, snapshot, anchor, step_revision, **overrides):
        evidence = {
            "id": "host-receipt", "evidenceRef": "trusted-check", "runId": "offline-probe",
            "headRevision": snapshot["headRevision"], "verifiedAnchors": [anchor],
            "outcome": "passed", "provenance": "run_receipt",
            "stepId": "review-order", "stepRevision": step_revision,
            "projectRoot": snapshot["document"]["scope"]["projectRoot"],
            **overrides,
        }
        (self.receipts / "trusted-check.json").write_text(json.dumps(evidence), encoding="utf-8")

    def test_discovers_all_tools_and_verifies_incremental_behavior_over_stdio(self):
        self.initialize("2025-06-18")
        listing = self.peer.request("tools/list")
        self.assertEqual(2, listing["id"])
        tools = listing["result"]["tools"]
        self.assertEqual(_TOOL_NAMES, {tool["name"] for tool in tools})
        self.assertEqual(6, len(tools))
        for tool in tools:
            self.assertFalse(tool["inputSchema"]["additionalProperties"])

        malformed = self.peer.raw(b"{invalid json")
        self.assertEqual(-32700, malformed["error"]["code"])
        duplicate = self.peer.raw(b'{"jsonrpc":"2.0","method":"ping","id":40,"id":41}')
        self.assertEqual(-32700, duplicate["error"]["code"])
        invalid = self.peer.request("tools/call", {
            "name": "atlas_scan_delta", "arguments": {"runId": "offline-probe", "changedPaths": "app.py"},
        })
        self.assertEqual(-32602, invalid["error"]["code"])
        baseline = self.call("atlas_scan_delta")
        self.assertEqual(["app.py", "helper.py"], baseline["filesRead"])
        self.assertNotIn(".env", {row["path"] for row in baseline["document"]["codeGraph"]["files"]})

        result = self.call("atlas_record_binding", binding={
            "id": "bind-1", "target": "#review", "meaning": "订单复核",
            "plannedLink": "Review the order", "evidenceRefs": ["fixture-observation"],
        })
        binding = result["document"]["behaviorPlane"]["bindings"][0]
        self.assertEqual(("订单复核", "ai_report"), (binding["meaning"], binding["provenance"]))
        anchor, revision = self.record_step(baseline)
        self.export_receipt(baseline, anchor, revision)
        verified = self.call("atlas_attach_receipt", evidenceRef="trusted-check", stepId="review-order")
        step = verified["document"]["behaviorPlane"]["steps"][0]
        self.assertEqual("verified", step["status"])
        self.assertEqual("run_receipt", step["receipt"]["provenance"])

        self.helper.write_text(
            "def read_order():\n    with open('fixture.txt', 'w') as stream:\n        stream.write('test')\n",
            encoding="utf-8",
        )
        delta = self.call("atlas_scan_delta", changedPaths=["helper.py"])
        self.assertTrue(delta["incremental"])
        self.assertEqual(["helper.py"], delta["filesRead"])
        self.assertIn("app.py#review", delta["impactedSymbols"])
        checked = self.call("atlas_check_consistency")
        alerts = {item["code"] for item in checked["alerts"]}
        self.assertTrue({"readonly_side_effect", "stale_verification"}.issubset(alerts))
        self.assertEqual("stale", checked["document"]["behaviorPlane"]["steps"][0]["status"])
        self.assertFalse((self.root / "fixture.txt").exists())

        view = urlsplit(self.call("atlas_open_view")["url"])
        self.assertEqual("http", view.scheme)
        self.assertIn(view.hostname, {"127.0.0.1", "localhost"})
        self.assertIsNotNone(view.port)
        query = urlencode({"runId": "offline-probe", "frame": checked["frameId"], "symbol": "app.py#review"})
        token = parse_qs(view.fragment)["token"][0]
        request = Request(f"http://{view.netloc}/api/source?{query}", headers={"Authorization": "Bearer " + token})
        with build_opener(ProxyHandler({})).open(request, timeout=5) as response:
            source = json.load(response)
        self.assertEqual("def review():\n    return read_order()", source["text"])

    def test_refuses_an_old_receipt_after_an_unscanned_edit(self):
        self.initialize("2024-11-05")
        baseline = self.call("atlas_scan_delta")
        anchor, revision = self.record_step(baseline)
        self.export_receipt(baseline, anchor, revision)
        self.call("atlas_attach_receipt", evidenceRef="trusted-check", stepId="review-order")
        self.helper.write_text("def read_order():\n    return 9\n", encoding="utf-8")
        old = self.peer.request("tools/call", {
            "name": "atlas_attach_receipt",
            "arguments": {"runId": "offline-probe", "evidenceRef": "trusted-check", "stepId": "review-order"},
        })
        self.assertTrue(old["result"]["isError"])
        reported = self.call("atlas_record_binding", binding={
            "id": "binding-after-edit", "target": "app.py#review", "meaning": "核对订单",
            "plannedLink": "Review the order", "evidenceRefs": [],
        })
        self.assertNotEqual(baseline["headRevision"], reported["headRevision"])
        step = reported["document"]["behaviorPlane"]["steps"][0]
        self.assertEqual("stale", step["status"])
        self.assertEqual("trusted-check", step["receipt"]["evidenceRef"])
        checked = self.call("atlas_check_consistency")
        self.assertEqual(reported["headRevision"], checked["headRevision"])
        step = checked["document"]["behaviorPlane"]["steps"][0]
        self.assertEqual("stale", step["status"])

    def test_receipt_cannot_verify_another_project_step_or_rewritten_plan_with_the_same_anchor(self):
        self.initialize("2025-06-18")
        baseline = self.call("atlas_scan_delta")
        anchor, revision = self.record_step(baseline)
        self.export_receipt(baseline, anchor, revision, projectRoot=str(self.root.parent / "different-project"))
        foreign = self.peer.request("tools/call", {
            "name": "atlas_attach_receipt",
            "arguments": {"runId": "offline-probe", "evidenceRef": "trusted-check", "stepId": "review-order"},
        })
        self.assertTrue(foreign["result"]["isError"])
        self.assertIn("this project", foreign["result"]["content"][0]["text"])
        self.export_receipt(baseline, anchor, revision)
        self.record_step(baseline, "other-step", "Read a different order")
        other = self.peer.request("tools/call", {
            "name": "atlas_attach_receipt",
            "arguments": {"runId": "offline-probe", "evidenceRef": "trusted-check", "stepId": "other-step"},
        })
        self.assertTrue(other["result"]["isError"])
        self.assertIn("step and plan", other["result"]["content"][0]["text"])
        self.record_step(baseline, title="Read only orders from yesterday")
        replaced = self.peer.request("tools/call", {
            "name": "atlas_attach_receipt",
            "arguments": {"runId": "offline-probe", "evidenceRef": "trusted-check", "stepId": "review-order"},
        })
        self.assertTrue(replaced["result"]["isError"])
        self.assertIn("current step plan", replaced["result"]["content"][0]["text"])
        steps = self.call("atlas_check_consistency")["document"]["behaviorPlane"]["steps"]
        self.assertEqual(["planned", "planned"], [step["status"] for step in steps])


if __name__ == "__main__":
    unittest.main()
