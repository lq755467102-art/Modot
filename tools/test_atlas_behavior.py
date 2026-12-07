import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "atlas-core"))

from atlas_core.behavior import BehaviorLedger
from atlas_core.contracts import ContractError
from atlas_core.engine import AtlasEngine, ScanLimits, anchor_for


class BehaviorTests(unittest.TestCase):
    def setUp(self):
        parent = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-behavior-")))
        self.root = parent / "project"
        self.root.mkdir()
        self.cache = parent / "cache"
        self.engine = AtlasEngine(self.root, self.cache, ScanLimits(8192, 30))
        self.receipts = {}
        self.ledger = BehaviorLedger(self.root, self.cache, "run-1", receipt_lookup=self.receipts.get)
        self.source = {
            "app.py": b"from worker import run\ndef execute():\n    return run()\n",
            "worker.py": b"from data import load\ndef run():\n    return load()\n",
            "data.py": b"def load():\n    return 1\n",
            "unrelated.py": b"def untouched():\n    return 4\n",
        }
        self.base = self.engine.snapshot_sources(self.source)

    def anchor(self, snapshot, symbol_id):
        found = next(node for node in snapshot.nodes if node["id"] == symbol_id)
        return anchor_for(found, snapshot)

    def step(self):
        return {"id": "submit", "title": "submit invoice", "location": "/invoice",
                "codeAnchors": [self.anchor(self.base, "app.py#execute")],
                "riskTags": ["read_only"], "status": "planned", "provenance": "ai_report"}

    def receipt(self, snapshot, *, outcome="passed"):
        return {
            "id": "check-1", "evidenceRef": "run-action-17", "outcome": outcome,
            "provenance": "run_receipt", "runId": "run-1", "headRevision": snapshot.revision,
            "verifiedAnchors": [self.anchor(snapshot, "app.py#execute")],
            "deliverables": [{"id": "log", "kind": "report", "path": "reports/smoke.txt"}],
        }

    def test_only_trusted_receipt_can_mark_step_verified(self):
        step = self.step()
        with self.assertRaises(ContractError):
            self.ledger.record_step(dict(step, status="verified"))
        self.ledger.record_step(step)
        with self.assertRaises(ContractError):
            self.ledger.attach_receipt("submit", "user-assertion", self.base)
        self.receipts["run-action-17"] = dict(self.receipt(self.base), provenance="ai_report")
        with self.assertRaises(ContractError):
            self.ledger.attach_receipt("submit", "run-action-17", self.base)
        self.receipts["run-action-17"] = self.receipt(self.base)
        self.ledger.attach_receipt("submit", "run-action-17", self.base)
        plane = self.ledger.project(self.base, self.base)["behaviorPlane"]
        self.assertEqual(plane["steps"][0]["status"], "verified")
        self.assertEqual(plane["steps"][0]["receipt"]["provenance"], "run_receipt")
        self.assertEqual(plane["deliverables"][0]["evidenceRef"], "run-action-17")

    def test_receipt_does_not_rebind_a_different_planned_path(self):
        step = self.step()
        step["codeAnchors"][0]["path"] = "wrong.py"
        self.ledger.record_step(step)
        self.receipts["run-action-17"] = self.receipt(self.base)
        with self.assertRaisesRegex(ContractError, "matching live paths"):
            self.ledger.attach_receipt("submit", "run-action-17", self.base)
        row = self.ledger.project(self.base, self.base)["behaviorPlane"]["steps"][0]
        self.assertEqual(row["status"], "planned")
        self.assertEqual(row["codeAnchors"][0]["path"], "wrong.py")

    def test_imported_value_change_invalidates_the_trusted_receipt(self):
        sources = {
            "app.py": b"from settings import POLICY\ndef execute():\n    return POLICY\n",
            "settings.py": b"POLICY = False\n",
        }
        first = self.engine.snapshot_sources(sources)
        self.ledger.record_step(dict(self.step(), codeAnchors=[self.anchor(first, "app.py#execute")]))
        self.receipts["run-action-17"] = self.receipt(first)
        self.ledger.attach_receipt("submit", "run-action-17", first)
        after = self.engine.snapshot_sources(sources | {"settings.py": b"POLICY = True\n"})
        self.assertEqual(self.ledger.project(first, after)["behaviorPlane"]["steps"][0]["status"], "stale")

    def test_typescript_imported_value_change_invalidates_the_trusted_receipt(self):
        node, compiler = os.environ.get("MODOT_ATLAS_NODE"), os.environ.get("MODOT_ATLAS_COMPILER")
        if not (node and compiler):
            self.skipTest("Configure trusted MODOT_ATLAS_NODE and MODOT_ATLAS_COMPILER.")
        from atlas_core.ts_extractor import TypeScriptExtractor

        typescript = self.enterContext(TypeScriptExtractor(node, compiler))
        engine = AtlasEngine(self.root, self.cache, ScanLimits(8192, 20), typescript=typescript)
        sources = {
            "app.ts": b"import {POLICY} from './settings'; export function execute() { return POLICY; }",
            "settings.ts": b"export const POLICY = false;",
        }
        first = engine.snapshot_sources(sources)
        anchor = self.anchor(first, "app.ts#execute")
        self.ledger.record_step(dict(self.step(), codeAnchors=[anchor]))
        self.receipts["run-action-17"] = {
            "id": "ts-check", "evidenceRef": "run-action-17", "outcome": "passed",
            "provenance": "run_receipt", "runId": "run-1", "headRevision": first.revision,
            "verifiedAnchors": [anchor],
        }
        self.ledger.attach_receipt("submit", "run-action-17", first)
        latest = engine.snapshot_sources(sources | {"settings.ts": b"export const POLICY = true;"})
        self.assertEqual(self.ledger.project(first, latest)["behaviorPlane"]["steps"][0]["status"], "stale")

    def test_transitive_change_marks_receipt_stale_and_keeps_original_evidence(self):
        self.ledger.record_step(self.step())
        self.receipts["run-action-17"] = self.receipt(self.base)
        self.ledger.attach_receipt("submit", "run-action-17", self.base)

        unaffected = self.engine.snapshot_sources(self.source | {"unrelated.py": b"def untouched(): return 18\n"})
        view = self.ledger.project(self.base, unaffected)
        self.assertEqual(view["behaviorPlane"]["steps"][0]["status"], "verified")
        changed = self.engine.snapshot_sources(self.source | {"data.py": b"def load():\n    return 2\n"})
        view = self.ledger.project(self.base, changed)
        stale = view["behaviorPlane"]["steps"][0]
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["receipt"]["verifiedAnchors"], self.receipts["run-action-17"]["verifiedAnchors"])
        self.assertTrue(any(alert["code"] == "stale_verification" for alert in view["consistencyAlerts"]))
        before = self.ledger.history()
        self.assertEqual(self.ledger.project(self.base, changed), view)
        self.assertEqual(self.ledger.history(), before)
        self.assertIn("verified", [event["record"].get("status") for event in before])

    def test_failed_and_outdated_receipts_and_run_isolation(self):
        self.ledger.record_step(self.step())
        self.receipts["run-action-17"] = self.receipt(self.base, outcome="failed")
        changed = self.engine.snapshot_sources(self.source | {"data.py": b"def load(): return 2\n"})
        with self.assertRaisesRegex(ContractError, "snapshot"):
            self.ledger.attach_receipt("submit", "run-action-17", changed)
        self.ledger.attach_receipt("submit", "run-action-17", self.base)
        same = BehaviorLedger(self.root, self.cache, "run-1")
        other = BehaviorLedger(self.root, self.cache, "run-2")
        self.assertEqual(same.project(self.base, self.base)["behaviorPlane"]["steps"][0]["status"], "failed")
        self.assertEqual(other.project(self.base, self.base)["behaviorPlane"]["steps"], [])
        self.assertEqual(same.project(self.base, changed)["behaviorPlane"]["steps"][0]["status"], "stale")

    def test_report_preserves_step_order_and_does_not_label_bound_exports_orphans(self):
        after = self.engine.snapshot_sources(self.source | {"new.py": b"def bound(): return 1\n"})
        self.ledger.record_step(dict(self.step(), id="z-first"))
        self.ledger.record_step(dict(
            self.step(), id="a-second", codeAnchors=[self.anchor(after, "new.py#bound")],
        ))
        report = self.ledger.project(self.base, after)
        self.assertEqual([step["id"] for step in report["behaviorPlane"]["steps"]],
                         ["z-first", "a-second"])
        self.assertNotIn("new.py#bound", report["codeGraph"]["orphanSymbols"])

    def test_semantic_binding_history_and_static_entrypoint_and_deliverable(self):
        binding = {
            "id": "invoice-button", "target": "#submit", "meaning": "Submit invoice",
            "plannedLink": "execute()", "evidenceRefs": ["inspection-4"], "provenance": "ai_report",
        }
        first_version = self.ledger.record_binding(binding)
        second_version = self.ledger.record_binding(dict(binding, meaning="Approve invoice"))
        self.assertGreater(second_version, first_version)
        after = self.engine.snapshot_sources(self.source | {
            "routes.py": b"from flask import Flask\napp = Flask(__name__)\n@app.get('/invoice')\ndef invoice(): return 1\n",
            "reports/spec.md": b"fixture deliverable",
        })
        plane = self.ledger.project(self.base, after)["behaviorPlane"]
        self.assertEqual(plane["bindings"][0]["meaning"], "Approve invoice")
        self.assertEqual(self.ledger.history()[0]["record"]["meaning"], "Submit invoice")
        self.assertTrue(any(entry["kind"] == "http" for entry in plane["entrypoints"]))
        self.assertIn(
            {"id": "file:reports/spec.md", "path": "reports/spec.md", "kind": "md", "provenance": "structure"},
            plane["deliverables"],
        )
