"""Exercise consistency alerts against measured Python fixtures."""

import json
from pathlib import Path
import sys
import tempfile
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "atlas-core"))

from atlas_core.consistency import consistency_alerts, reachable_symbols
from atlas_core.contracts import validate_atlas
from atlas_core.engine import AtlasEngine, ScanLimits, anchor_for, graph_delta


class ConsistencyTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-consistency-")))
        root = temp / "project"
        root.mkdir()
        self.engine = AtlasEngine(root, temp / "cache", ScanLimits(8192, 30))

    def snapshot(self, sources, config=None):
        files = {path: source.encode("utf-8") for path, source in sources.items()}
        if config is not None:
            files["atlas.boundaries.json"] = json.dumps(config).encode("utf-8")
        return self.engine.snapshot_sources(files)

    def alerts(self, before, after, steps=()):
        report = graph_delta(before, after)
        alerts = consistency_alerts(report, after, list(steps))
        report["behaviorPlane"]["steps"] = list(steps)
        report["consistencyAlerts"] = alerts
        validate_atlas(report)
        return alerts

    def anchor(self, snapshot, symbol):
        node = next(node for node in snapshot.nodes if node["id"] == symbol)
        return anchor_for(node, snapshot)

    def step(self, snapshot, symbols, *, risk_tags=(), **fields):
        return {
            "id": "business-step",
            "title": "Operate the order",
            "location": "/orders",
            "codeAnchors": [self.anchor(snapshot, symbol) for symbol in symbols],
            "riskTags": list(risk_tags),
            "provenance": "ai_report",
            "status": "planned",
            **fields,
        }

    def test_explicit_deny_wins_and_sensitive_call_has_call_site_anchor(self):
        config = {
            "modules": {"orders": ["orders"], "identity": ["identity"]},
            "allow": [{"from": "orders", "to": "identity"}],
            "deny": [{"from": "orders", "toPath": "identity/internal.py"}],
            "sensitive": [{"label": "session", "paths": ["identity/internal.py"]}],
        }
        sources = {"identity/internal.py": "def lookup():\n    return 'ticket'\n"}
        before = self.snapshot(sources, config)
        after = self.snapshot({**sources, "orders/flow.py": (
            "from identity.internal import lookup\n"
            "def submit():\n"
            "    return lookup()\n"
        )}, config)
        alerts = self.alerts(before, after)
        caller = "orders/flow.py#submit"
        boundary = next(alert for alert in alerts if alert["code"] == "boundary_violation"
                        and alert["anchors"][0]["symbolId"] == caller)
        self.assertIn("明确禁止", boundary["message"])
        self.assertEqual(3, boundary["anchors"][0]["startLine"])
        self.assertEqual("identity/internal.py#lookup", boundary["anchors"][1]["symbolId"])
        self.assertTrue(any(alert["code"] == "sensitive_direct_dependency" for alert in alerts))
        self.assertFalse(any(alert["code"] == "boundary_violation"
                             for alert in self.alerts(after, before)))

    def test_explicit_empty_allowlist_blocks_where_omission_does_not(self):
        sources = {"identity/api.py": "def lookup():\n    return 1\n"}
        modules = {"orders": ["orders"], "identity": ["identity"]}
        head = {
            **sources,
            "orders/flow.py": "from identity.api import lookup\n\ndef submit():\n    return lookup()\n",
        }
        for rules, allowed in (
            ({"modules": modules}, True),
            ({"modules": modules, "allow": []}, False),
            ({"modules": modules, "allow": [{"from": "orders", "to": "identity"}]}, True),
        ):
            with self.subTest(rules=rules):
                alerts = self.alerts(self.snapshot(sources, rules), self.snapshot(head, rules))
                violations = [alert for alert in alerts if alert["code"] == "boundary_violation"]
                self.assertEqual(allowed, not violations)

    def test_read_only_step_reports_transitive_write_through_a_cycle(self):
        empty = self.snapshot({})
        after = self.snapshot({"order.py": (
            "from pathlib import Path\n"
            "def submit():\n"
            "    return review()\n"
            "def review():\n"
            "    return persist()\n"
            "def persist():\n"
            "    Path('order.txt').write_text('accepted')\n"
            "    if False:\n"
            "        submit()\n"
        )})
        root = "order.py#submit"
        self.assertEqual({root, "order.py#review", "order.py#persist"},
                         reachable_symbols(after, [root]))
        step = self.step(after, [root], risk_tags=["read_only"])
        alerts = self.alerts(empty, after, [step])
        self.assertFalse(any(alert["code"] == "unwired_step" for alert in alerts))
        warning = next(alert for alert in alerts if alert["code"] == "readonly_side_effect")
        self.assertEqual(["order.py#persist"], [anchor["symbolId"] for anchor in warning["anchors"]])

    def test_disconnected_missing_rejoined_anchors_and_actual_entrypoint(self):
        empty = self.snapshot({})
        after = self.snapshot({"web.py": (
            "from fastapi import FastAPI\n"
            "app = FastAPI()\n"
            "@app.get('/orders')\n"
            "def public_route():\n"
            "    return status()\n"
            "def status():\n"
            "    return 'ready'\n"
            "def isolated():\n"
            "    return 'idle'\n"
        )})
        connected = self.step(after, ["web.py#status", "web.py#public_route"])
        with_disconnected = self.step(after, ["web.py#status", "web.py#isolated"])
        missing = self.step(after, ["web.py#public_route"])
        wrong = {**missing["codeAnchors"][0], "path": "different.py"}
        missing["codeAnchors"].append(wrong)
        original = self.alerts(empty, after, [connected])
        self.assertFalse(any(alert["code"] == "unwired_step" for alert in original))
        orphans = [alert["anchors"][0]["symbolId"] for alert in original
                   if alert["code"] == "orphan_export"]
        self.assertEqual(["web.py#isolated"], orphans)
        joined = self.alerts(empty, after, [with_disconnected, missing])
        self.assertEqual(joined, self.alerts(empty, after, [missing, with_disconnected]))
        self.assertTrue(any(alert["code"] == "unwired_step" and alert["anchors"] == [wrong] for alert in joined))
        self.assertTrue(any(alert["code"] == "unwired_step" and len(alert["anchors"]) == 2
                            for alert in joined))
        self.assertFalse(any(alert["code"] == "orphan_export" for alert in joined))

    def test_stale_alert_retains_historical_evidence_anchor(self):
        before = self.snapshot({"worker.py": "def submit():\n    return inspect()\n"
                                              "def inspect():\n    return 'before'\n"})
        after = self.snapshot({"worker.py": "def submit():\n    return inspect()\n"
                                             "def inspect():\n    return 'after'\n"})
        old_anchor = self.anchor(before, "worker.py#inspect")
        receipt = {
            "id": "check-1", "evidenceRef": "action-1", "provenance": "run_receipt",
            "outcome": "passed", "verifiedAnchors": [old_anchor],
        }
        step = self.step(after, ["worker.py#submit"], status="stale", receipt=receipt)
        alert = next(alert for alert in self.alerts(before, after, [step])
                     if alert["code"] == "stale_verification")
        self.assertEqual([old_anchor], alert["anchors"])
        self.assertNotEqual(old_anchor["sha256"], after.files["worker.py"])


if __name__ == "__main__":
    unittest.main()
