"""Use the native Atlas registry and its shared annotation file."""

import unittest
from unittest.mock import patch

from atlas_preview_core.annotations import AnnotationStore
from loop import atlas_annotations as annotations, atlas_sidecar, native_atlas, native_atlas_preview, projects
from loop import workbench as W
from loop.tools import Registry, reset_call, set_call
from tools import test_agent_code as fixtures
from tools.test_conversations import ConversationFixture


class NativeAtlasAnnotationTests(ConversationFixture, unittest.TestCase):
    setup_code = fixtures.AgentCodeTests.setup_code
    grant = fixtures.AgentCodeTests.grant

    def setUp(self):
        super().setUp()
        self.code = self.setup_code()
        cache = self.root / "shared-atlas"
        self.enterContext(patch.dict("os.environ", {"MODOT_ATLAS_SHARED_CACHE": str(cache)}))
        self.store = AnnotationStore(self.code, cache)
        self.session.run_id = "e" * 32
        self.session.task_input = {"id": "atlas-test-task", "revision": 2}
        self.resource = self.r["id"]
        self.auth = native_atlas.authority(self.t["id"], self.resource, projects.scope(self.t["id"])["revision"])
        self.owner = {"sessionId": self.t["id"], "runId": self.session.run_id, "actionId": "a" * 32,
                      "role": "executor", "nativeExecutor": True, "logicalTaskId": "atlas-test-task",
                      "demandRevision": 2}
        self.note = {"targetType": "file", "target": "calc.py", "summary": "读取并计算两项输入的和"}

    def atlas_tool(self, name, **args):
        registry = Registry()
        annotations.install(self.session, self.execution_root, registry)
        token = set_call(self.owner)
        try:
            return registry.get(name)({"resource_id": self.resource, **args})
        finally:
            reset_call(token)

    def test_registry_plan_and_written_note_use_shared_store(self):
        self.assertTrue(self.atlas_tool("atlas_annotation_plan")["ok"])
        with patch.object(native_atlas_preview, "_queue_publication") as update:
            result = self.atlas_tool("atlas_annotate", annotations=[self.note])
        self.assertEqual(result["fileAnnotations"], 1)
        update.assert_called_once_with(self.auth)
        self.assertEqual(self.store.load()["files"]["calc.py"]["summary"], self.note["summary"])

    def test_sidecar_refuses_missing_read_and_changed_snapshot(self):
        _, current, _ = native_atlas_preview.workspace_snapshots(self.auth)
        with self.assertRaises(W.Problem):
            annotations.apply_sidecar_annotations(self.auth, current.revision, [self.note], read_fingerprints={})
        evidence = {"calc.py": current.files["calc.py"]}
        result = annotations.apply_sidecar_annotations(self.auth, current.revision, [self.note],
                                                       read_fingerprints=evidence)
        self.assertEqual(result["fileAnnotations"], 1)
        (self.code / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        with self.assertRaises(W.Problem) as raised:
            annotations.apply_sidecar_annotations(self.auth, current.revision, [self.note],
                                                   read_fingerprints=evidence)
        self.assertEqual(raised.exception.code, "atlas_changed")
        self.assertEqual(self.store.load()["files"]["calc.py"]["summary"], self.note["summary"])

    def test_revocation_immediately_before_replace_refuses_save(self):
        original_save = AnnotationStore._save

        def revoke_then_save(store, data, *, before_replace):
            self.grant(permission="none")
            return original_save(store, data, before_replace=before_replace)

        with patch.object(AnnotationStore, "_save", revoke_then_save):
            with self.assertRaises(W.Problem):
                self.atlas_tool("atlas_annotate", annotations=[self.note])
        self.assertFalse(self.store.path.exists(), "No Atlas store should be committed after revocation")

    def test_baseline_and_turn_retain_only_the_chat_and_checkout_history(self):
        original = (self.code / "calc.py").read_bytes()
        pinned = self.atlas_tool("atlas_pin_baseline", title="计算改动前")
        self.assertTrue(pinned["ok"])
        (self.code / "calc.py").write_text("def add(a, b):\n    return a * b\n", encoding="utf-8")
        turn = self.atlas_tool("atlas_record_turn", title="调整计算", kind="behavior")
        self.assertEqual((turn["seq"], turn["changedCount"]), (1, 1))
        ledger = annotations.turn_ledger(self.auth)
        baseline = ledger.get_baseline()
        self.assertEqual(baseline["id"], pinned["baselineId"])
        retained = ledger.get_turn(turn["turnId"])
        self.assertEqual(retained["baseRevision"], baseline["revision"])
        self.assertEqual(ledger.read_blob(retained["baseFiles"]["calc.py"]), original.replace(b"\r\n", b"\n"))
        self.assertEqual(ledger.read_blob(retained["headFiles"]["calc.py"]), b"def add(a, b):\n    return a * b\n")
        self.assertIsNone(annotations.turn_ledger(dict(self.auth, conversationId="other")).get_baseline())

    def test_normal_routes_pin_browse_and_dispatch_only_in_current_scope(self):
        path = f"/api/v2/conversations/threads/{self.t['id']}/atlas-preview"
        params = {"resourceId": self.resource, "scopeRevision": self.auth["scopeRevision"]}
        status, body = W.handle("POST", path + "/baseline", {},
                                {**params, "title": "工作区原版", "_request_id": "atlas-baseline-1"}, self.sv)
        self.assertEqual((status, body["title"]), (200, "工作区原版"))
        status, body = W.handle("GET", path + "/sidecar", {k: [v] for k, v in params.items()}, {}, self.sv)
        self.assertEqual((status, body["state"]), (200, "idle"))
        target = {"scope": "node", "layer": "2d", "targetId": "calc.py"}
        with patch.object(atlas_sidecar, "maybe_schedule", return_value={"state": "queued"}) as schedule:
            status, body = W.handle("POST", path + "/sidecar", {},
                                    {**params, "action": "annotate", "target": target,
                                     "_request_id": "atlas-sidecar-1"}, self.sv)
            self.assertEqual((status, body["state"]), (200, "queued"))
            schedule.assert_called_once_with(self.auth, mode="targeted", target=target, force=True)
        for action in ("baseline", "sidecar"):
            status, body = W.handle("POST", path + "/" + action, {}, {**params, "extra": True}, self.sv)
            self.assertEqual((status, body["code"]), (400, "atlas_arguments"))
        self.grant(permission="none")
        status, _ = W.handle("POST", path + "/sidecar", {}, {**params, "action": "cancel"}, self.sv)
        self.assertIn(status, (403, 409))
