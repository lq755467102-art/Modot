"""Exercise Atlas paging and original project check evidence."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from loop import atlas_observations as observations, change_history, code_service as C, evidence
from loop import native_atlas, native_atlas_preview as preview, projects, workbench as W
from tools import test_agent_code as fixtures
from tools.test_conversations import ConversationFixture


class NativeAtlasPageTests(ConversationFixture, unittest.TestCase):
    setup_code = fixtures.AgentCodeTests.setup_code
    grant = fixtures.AgentCodeTests.grant

    def setUp(self):
        super().setUp()
        self.exclude = self.root / "global-ignore"
        self.config = self.root / "git-config"
        self.exclude.write_text("", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {
            "HARNESS_INDEX_DIR": str(self.root / "atlas-index"),
            "GIT_CONFIG_GLOBAL": str(self.config),
            "GIT_CONFIG_NOSYSTEM": "1",
        }))
        self.code = self.setup_code()
        W.git(self.ws, ["config", "--global", "core.excludesFile", str(self.exclude)])
        self.session.run_id = "e" * 32
        self.session.task_input = {"id": "atlas-test-task", "revision": 2}
        self.owner = {"sessionId": self.t["id"], "runId": self.session.run_id, "actionId": "a" * 32,
                      "role": "executor", "nativeExecutor": True,
                      "logicalTaskId": "atlas-test-task", "demandRevision": 2}
        self.plan = {"id": "calculate", "title": "Check addition", "location": "Calculation",
                     "symbols": ["calc.py#add"], "riskTags": ["read_only"],
                     "check": {"framework": "unittest", "selector": "test_calc.AddTests.test_add"}}
        self.resource = self.r["id"]
        self.scope = (self.t["id"], self.resource, projects.scope(self.t["id"])["revision"])
        self.enterContext(patch.object(W, "_ATLAS_PAGE_CHARS", 128))

    def fetch(self, previous=None, *, section="overview", **fields):
        conversation, resource, revision = self.scope
        query = {"section": [section], "resourceId": [resource], "scopeRevision": [revision],
                 **{name: [value] for name, value in fields.items()}}
        if previous is not None:
            query.update(offset=[str(previous["nextOffset"])], pageRevision=[previous["pageRevision"]])
        return W.handle("GET", f"/api/v2/conversations/threads/{conversation}/atlas-preview", query, {}, self.sv)

    def document(self, first, **fields):
        chunks = [first["chunk"]]
        page = first
        while page["nextOffset"] is not None:
            offset = page["nextOffset"]
            status, page = self.fetch(page, **fields)
            self.assertEqual(status, 200, page)
            self.assertEqual((page["offset"], page["pageRevision"]), (offset, first["pageRevision"]))
            chunks.append(page["chunk"])
        return json.loads("".join(chunks))

    def test_pages_reuse_one_build_and_source_requires_the_same_version(self):
        with patch.object(preview, "_make_view", wraps=preview._make_view) as build:
            status, first = self.fetch()
            self.assertEqual(status, 200, first)
            self.assertIsNotNone(first["nextOffset"])
            view = self.document(first)
            build.assert_called_once()

            args = dict(revision=view["revision"], symbolId="calc.py#add", section="source")
            status, source = self.fetch(**args)
            self.assertEqual(status, 200, source)
            self.assertIn("return a-b", source["text"])
            build.assert_called_once()

            self.exclude.write_text("/calc.py\n", encoding="utf-8")
            status, denied = self.fetch(**args)
            self.assertEqual((status, denied["code"]), (403, "resource_denied"))
            status, rebuilt = self.fetch()
            self.assertEqual(status, 200, rebuilt)
            self.assertEqual(build.call_count, 2)
            status, conflict = self.fetch(first)
            self.assertEqual((status, conflict["code"]), (409, "atlas_changed"))

    def test_foreign_index_lock_does_not_hide_current_checkout_changes(self):
        sibling = self.root / "sibling-checkout"
        W.git(self.ws, ["worktree", "add", "--detach", str(sibling), "HEAD"])
        marker = (sibling / ".git").read_text(encoding="utf-8").strip()
        self.assertTrue(marker.startswith("gitdir: "), marker)
        foreign_lock = Path(marker.removeprefix("gitdir: ")) / "index.lock"
        foreign_lock.touch(exist_ok=False)
        self.addCleanup(foreign_lock.unlink)
        status, first = self.fetch()
        self.assertEqual(status, 200, first)
        view = self.document(first)
        path = self.code / "calc.py"
        path.write_text(path.read_text(encoding="utf-8").replace("return a-b", "return a*b"), encoding="utf-8")
        args = dict(symbolId="calc.py#add", section="source")
        status, stale = self.fetch(**args, revision=view["revision"])
        self.assertEqual((status, stale["code"]), (409, "atlas_changed"))
        status, fresh = self.fetch()
        self.assertEqual(status, 200, fresh)
        status, actual = self.fetch(**args, revision=self.document(fresh)["revision"])
        self.assertEqual(status, 200, actual)
        self.assertIn("return a*b", actual["text"])

    def record_check(self, outcome, *, workspace=None, before="measured", witness=None, complete=True,
                     action_operation=None):
        action = uuid4().hex
        target = {"checkLabel": "Check addition", "purpose": "acceptance"}
        if witness:
            target["atlasWitnesses"] = [witness]
        operation = {
            "id": uuid4().hex, "operation": "check", "resourceId": self.resource,
            "workspaceId": (workspace or self.ws)["id"], "source": dict(self.owner, actionId=action),
            "beforeRevision": before, "state": "running", "target": target,
        }
        C.record(self.t["id"], operation)
        result = {
            "verification": {"status": outcome, "revision": "measured"},
            "execution": {"executed": True, "sourceRevision": "measured"},
            "diagnostics": {"testReport": {"cases": [{**self.plan["check"], "state": outcome}]}},
        }
        if complete:
            self.complete_check(operation, result, action_operation=action_operation)
        return operation, result

    def complete_check(self, operation, result, *, action_operation=None):
        action = operation["source"]["actionId"]
        directory = C.RuntimeView().RUNS / self.t["id"]
        directory.mkdir(parents=True, exist_ok=True)
        receipt = dict(result, operationId=action_operation or operation["id"])
        output = evidence.capture(SimpleNamespace(dir=directory), action, receipt, tool="run_project_check")
        state = "completed" if result["verification"]["status"] == "passed" else "failed"
        path = directory / "events.jsonl"
        records = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        event = dict(seq=len(records) + 1, act="action", action_id=action, role="executor",
                     run_id=self.session.run_id, tool="run_project_check", state=state,
                     args={"resource_id": self.resource}, impact=evidence.impact(receipt), outputEvidence=output)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")
        C.finish(self.t["id"], operation["id"], "completed", result, only_running=True)

    def receipt_query(self):
        status, first = self.fetch()
        self.assertEqual(status, 200, first)
        return dict(section="receipts", runId=self.session.run_id, revision=self.document(first)["revision"])

    def test_legacy_check_receipt_stays_readable_from_original_witness(self):
        run = self.session.run_id
        source = self.code / "calc.py"
        source.write_bytes(source.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8"))
        authority = native_atlas.authority(*self.scope)
        legacy = observations._path(authority)
        legacy.parent.mkdir(parents=True, exist_ok=True)
        anchor = {"path": "calc.py", "symbolId": "calc.py#add", "startLine": 1, "endLine": 2}
        witness = "original-atlas-witness"
        entry = dict(
            step={key: self.plan[key] for key in ("id", "title", "location", "riskTags")},
            check=self.plan["check"], fingerprints={"calc.py": W.digest(source.read_bytes())},
            task=self.owner["logicalTaskId"], demand=self.owner["demandRevision"],
            action=self.owner["actionId"], revision=witness,
        )
        entry["step"].update(codeAnchors=[anchor], status="planned", provenance="ai_report")
        legacy.write_text(json.dumps({"latest": run, "runs": {run: {"steps": {entry["step"]["id"]: entry}}}}),
                          encoding="utf-8")
        original = legacy.read_bytes()
        with change_history.database() as db:
            baseline, _ = change_history.snapshot(db, self.ws)
            db.execute("INSERT INTO run_baselines VALUES(?,?,?,?)", (self.t["id"], self.resource, run, baseline))
        operation, result = self.record_check("passed", witness=witness, complete=False)
        query = self.receipt_query()
        self.assertEqual(self.fetch(**query), (200, {"runId": run, "receipts": []}))

        self.complete_check(operation, result)
        expected = [dict(stepId=self.plan["id"], title=self.plan["title"], status="verified",
                         operationId=operation["id"], evidenceRef=operation["source"]["actionId"], outcome="passed")]
        self.assertEqual(self.fetch(**query), (200, {"runId": run, "receipts": expected}))
        self.assertEqual(legacy.read_bytes(), original)

    def test_new_check_receipts_join_only_the_original_run_and_checkout(self):
        run = self.session.run_id
        passed, result = self.record_check("passed", complete=False)
        query = self.receipt_query()
        self.assertEqual(self.fetch(**query), (200, {"runId": run, "receipts": []}))

        directory = C.RuntimeView().RUNS / self.t["id"]
        directory.mkdir(parents=True, exist_ok=True)
        pending = dict(seq=1, act="action", action_id=passed["source"]["actionId"], role="executor",
                       run_id=run, tool="run_project_check", state="running", args={"resource_id": self.resource})
        (directory / "events.jsonl").write_text(json.dumps(pending) + "\n", encoding="utf-8")
        C.finish(self.t["id"], passed["id"], "completed", result, only_running=True)
        self.assertEqual(self.fetch(**query), (200, {"runId": run, "receipts": []}))
        self.complete_check(passed, result)
        failed, _ = self.record_check("failed")
        self.record_check("passed", before="other-tested-version")
        sibling = self.root / "other-checkout"
        sibling.mkdir()
        self.record_check("passed", workspace=W.register(str(sibling)))
        expected = [
            dict(stepId=op["id"], title=op["target"]["checkLabel"], status=status, operationId=op["id"],
                 evidenceRef=op["source"]["actionId"], outcome=outcome)
            for op, status, outcome in ((failed, "failed", "failed"), (passed, "verified", "passed"))
        ]
        self.assertEqual(self.fetch(**query), (200, {"runId": run, "receipts": expected}))
        self.assertEqual(self.fetch(**{**query, "runId": "unrelated"}), (200, {"runId": "unrelated", "receipts": []}))
        self.assertFalse(observations._path(native_atlas.authority(*self.scope)).exists())
        self.grant(permission="none")
        status, denied = self.fetch(**query)
        self.assertEqual((status, denied["code"]), (403, "resource_denied"))

    def test_new_check_rejects_an_action_link_to_a_different_operation(self):
        self.record_check("passed", action_operation=uuid4().hex)
        status, denied = self.fetch(**self.receipt_query())
        self.assertEqual((status, denied["code"]), (409, "atlas_evidence_scope"))

    def test_revoked_resource_cannot_read_an_old_page(self):
        status, first = self.fetch()
        self.assertEqual(status, 200, first)
        self.assertIsNotNone(first["nextOffset"])
        self.grant(permission="none")
        status, denied = self.fetch(first)
        self.assertEqual((status, denied["code"]), (403, "resource_denied"))
        self.assertNotIn("chunk", denied)


if __name__ == "__main__":
    unittest.main()
