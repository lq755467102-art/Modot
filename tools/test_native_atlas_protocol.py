"""Exercise the native Atlas Workbench routes and the generated transport schema."""

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import loop
from loop import workbench, workbench_protocol


_ROOT = Path(__file__).resolve().parents[1]
_CONVERSATION = "atlas-session"
_BASE_ROUTE = f"/api/v2/conversations/threads/{_CONVERSATION}"
_SCOPE = {"scopeRevision": ["Scope-1"], "resourceId": ["code-main"]}
_EXPECTED_AUTHORITY = (_CONVERSATION, "code-main", "Scope-1")


class NativeAtlasProtocolTests(unittest.TestCase):
    def setUp(self):
        self.atlas = SimpleNamespace(
            authority=Mock(),
            view=Mock(return_value={
                "revision": "graph-1", "frames": [], "activeId": "worktree",
                "coverage": "explicit-targets", "notice": "待复查 🔎" * 60,
            }),
            source=Mock(return_value={
                "path": "src/main.py", "startLine": 2, "endLine": 3,
                "text": "def serve():\n    return True",
            }),
        )
        self.enterContext(patch.object(loop, "native_atlas", self.atlas, create=True))
        self.enterContext(patch("loop.projects.conversation", return_value={"id": _CONVERSATION}))
        self.enterContext(patch.object(workbench, "_ATLAS_PAGE_CHARS", 128))

    def request(self, tail, query):
        return workbench.handle("GET", f"{_BASE_ROUTE}/{tail}", query, {}, None)

    def test_pages_reconstruct_the_exact_same_document_and_scope(self):
        query = {**_SCOPE, "scope": ["workspace"]}
        status, page = self.request("atlas", query)
        self.assertEqual(status, 200)
        self.assertEqual(page["offset"], 0)
        self.assertIsNotNone(page["nextOffset"])
        revision = page["pageRevision"]
        self.assertRegex(revision, r"^[0-9a-f]{64}$")
        chunks = [page["chunk"]]
        while page["nextOffset"] is not None:
            offset = page["nextOffset"]
            status, page = self.request("atlas", {**query, "offset": [str(offset)], "pageRevision": [revision]})
            self.assertEqual(status, 200)
            self.assertEqual(page["offset"], offset)
            self.assertEqual(page["pageRevision"], revision)
            self.assertLessEqual(len(page["chunk"]), 128)
            chunks.append(page["chunk"])
        self.assertEqual(json.loads("".join(chunks)), self.atlas.view.return_value)
        self.atlas.view.assert_called_with(*_EXPECTED_AUTHORITY, scope="workspace", run_id=None)
        self.assertEqual(self.atlas.authority.call_count, len(chunks))

    def test_continuation_rejects_changed_graph_and_revoked_resource(self):
        base = {**_SCOPE, "scope": ["run"], "runId": ["run-7"]}
        status, first = self.request("atlas", base)
        self.assertEqual(status, 200)
        self.atlas.view.assert_called_once_with(*_EXPECTED_AUTHORITY, scope="run", run_id="run-7")
        continuation = {**base, "offset": [str(first["nextOffset"])], "pageRevision": [first["pageRevision"]]}

        # The inner native revision is held fixed to ensure the transport guards all
        # other changed facts too, such as a binding or a late evidence receipt.
        self.atlas.view.return_value["notice"] = "新的实测回执"
        status, body = self.request("atlas", continuation)
        self.assertEqual((status, body["code"]), (409, "atlas_changed"))
        self.assertNotIn("chunk", body)

        self.atlas.authority.side_effect = workbench.Problem("resource_denied", "资料已撤权", 403)
        status, body = self.request("atlas", continuation)
        self.assertEqual((status, body["code"]), (403, "resource_denied"))
        self.assertNotIn("chunk", body)

    def test_invalid_requests_cannot_redirect_the_runtime_or_fetch_source(self):
        query = {**_SCOPE, "scope": ["workspace"]}
        for change in (
            {"scope": ["other"]}, {"scope": ["run"]}, {"runId": ["unrelated"]},
            {"scopeRevision": ["Scope-1", "Scope-2"]}, {"resourceId": [""]},
            {"offset": ["128"]}, {"offset": ["-128"], "pageRevision": ["0" * 64]},
            {"projectRoot": ["C:/private"]},
        ):
            with self.subTest(change=change):
                status, body = self.request("atlas", {**query, **change})
                self.assertEqual(status, 400, body)
        with self.assertRaises(workbench.Problem):
            workbench.route("POST", f"{_BASE_ROUTE}/atlas", {}, {"provenance": "run_receipt"}, None)
        self.atlas.view.assert_not_called()
        self.atlas.source.assert_not_called()

    def test_source_reads_bound_frame_and_symbol_only(self):
        query = {**_SCOPE, "revision": ["graph-1"], "frameId": ["retained:run"], "symbolId": ["src/main.py#serve"]}
        status, source = self.request("atlas-source", query)
        self.assertEqual((status, source), (200, self.atlas.source.return_value))
        self.atlas.source.assert_called_once_with(*_EXPECTED_AUTHORITY, "graph-1", "retained:run", "src/main.py#serve")

        status, body = self.request("atlas-source", {**query, "path": ["../secret.py"]})
        self.assertEqual((status, body["code"]), (400, "atlas_arguments"))
        self.atlas.source.assert_called_once()

        self.atlas.source.side_effect = workbench.Problem("atlas_changed", "文件版本已变化", 409)
        status, body = self.request("atlas-source", query)
        self.assertEqual((status, body["code"]), (409, "atlas_changed"))
        self.assertNotIn("text", body)

    def test_generated_types_use_the_canonical_graph_and_transport_shapes(self):
        subprocess.run(
            [sys.executable, "-B", str(_ROOT / "tools" / "generate_workbench_protocol.py"), "--check"],
            cwd=_ROOT, check=True, capture_output=True,
        )
        defs = workbench_protocol.SCHEMA["$defs"]
        self.assertEqual(defs["NativeAtlasFrame"]["properties"]["document"]["$ref"], "#/$defs/NativeAtlasDocument")
        self.assertEqual(defs["NativeAtlasSymbol"]["properties"]["startLine"]["type"], "integer")
        self.assertEqual(defs["NativeAtlasReceipt"]["properties"]["provenance"]["const"], "run_receipt")
        self.assertEqual(defs["NativeAtlasView"]["properties"]["frames"]["items"]["$ref"], "#/$defs/NativeAtlasFrame")

        generated = (_ROOT / "desktop/renderer-v2/src/generated.ts").read_text(encoding="utf-8")
        self.assertIn('export type NativeAtlasSha256 = string;', generated)
        self.assertIn('  startLine: number;', generated)
        self.assertIn('  provenance: "run_receipt";', generated)


if __name__ == "__main__":
    unittest.main()
