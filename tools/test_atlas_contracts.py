"""Offline checks for the shared Atlas and boundary data contracts."""

from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "atlas-core"))

from atlas_core import ATLAS_SCHEMA_VERSION, ContractError, validate_atlas, validate_boundary_config


_DIGEST = "1" * 64


def _snapshot():
    anchor = {
        "path": "app/cart.py",
        "symbolId": "app/cart.py#checkout",
        "startLine": 3,
        "endLine": 5,
        "sha256": _DIGEST,
    }
    receipt = {
        "id": "receipt-1",
        "evidenceRef": "action-1",
        "outcome": "passed",
        "verifiedAnchors": [dict(anchor)],
        "provenance": "run_receipt",
    }
    step = {
        "id": "submit",
        "title": "Submit cart",
        "location": "/cart",
        "codeAnchors": [dict(anchor)],
        "riskTags": [],
        "provenance": "ai_report",
        "status": "verified",
        "receipt": receipt,
    }
    return {
        "schema": ATLAS_SCHEMA_VERSION,
        "scope": {
            "projectRoot": "C:/projects/shop",
            "baseRevision": "base",
            "headRevision": "head",
            "runId": None,
        },
        "modules": [{"id": "app", "paths": ["app"], "change": "modified"}],
        "codeGraph": {
            "files": [{"path": "notes.txt", "fingerprint": _DIGEST, "change": "added"}],
            "nodes": [{
                "id": anchor["symbolId"],
                "path": anchor["path"],
                "name": "checkout",
                "qualifiedName": "checkout",
                "kind": "function",
                "language": "python",
                "startLine": anchor["startLine"],
                "endLine": anchor["endLine"],
                "fingerprint": _DIGEST,
                "exported": True,
                "effects": [],
                "change": "added",
                "signature": "checkout()",
                "entrypoint": {"kind": "http", "name": "/cart", "signature": "checkout()"},
            }],
            "edges": [{
                "source": anchor["symbolId"],
                "target": anchor["symbolId"],
                "kind": "call",
                "path": anchor["path"],
                "line": 4,
                "change": "added",
            }],
            "blastRadius": [{"symbolId": anchor["symbolId"], "distance": 1}],
            "orphanSymbols": [],
            "unresolved": [{
                "source": anchor["symbolId"], "name": "external_op", "kind": "call",
                "path": anchor["path"], "line": 4, "reason": "external",
            }],
        },
        "behaviorPlane": {
            "bindings": [{
                "id": "cart", "target": "#cart", "meaning": "Cart", "plannedLink": "Submit",
                "evidenceRefs": ["observation-1"], "provenance": "ai_report",
            }],
            "steps": [step],
            "entrypoints": [{
                "id": "entry-1", "kind": "http", "name": "/cart", "signature": "checkout()",
                "anchor": dict(anchor), "provenance": "structure",
            }],
            "deliverables": [{
                "id": "receipt-file", "kind": "report", "path": "reports/cart.txt",
                "evidenceRef": "action-1", "provenance": "run_receipt",
            }],
        },
        "consistencyAlerts": [{
            "code": "orphan_export", "message": "Review exported call sites", "anchors": [dict(anchor)],
        }],
    }


class AtlasContractTests(unittest.TestCase):
    def test_complete_snapshot_with_explicit_provenance(self):
        graph = _snapshot()
        self.assertIs(validate_atlas(graph), graph)

    def test_missing_anchor_field_is_rejected(self):
        graph = _snapshot()
        del graph["behaviorPlane"]["steps"][0]["codeAnchors"][0]["symbolId"]
        with self.assertRaisesRegex(ContractError, r"steps\[0\]\.codeAnchors\[0\]\.symbolId"):
            validate_atlas(graph)

    def test_unknown_edge_kind_is_rejected(self):
        graph = _snapshot()
        graph["codeGraph"]["edges"][0]["kind"] = "guessed_call"
        with self.assertRaisesRegex(ContractError, r"edges\[0\]\.kind"):
            validate_atlas(graph)

    def test_anchor_requires_project_relative_path_and_ordered_lines(self):
        graph = _snapshot()
        anchor = graph["behaviorPlane"]["steps"][0]["codeAnchors"][0]
        for invalid in ("../app/cart.py", "app/../cart.py", "/app/cart.py", r"app\cart.py", "C:/app/cart.py"):
            with self.subTest(path=invalid):
                anchor["path"] = invalid
                with self.assertRaisesRegex(ContractError, r"codeAnchors\[0\]\.path"):
                    validate_atlas(graph)
        anchor["path"] = "app/cart.py"
        anchor["endLine"] = 2
        with self.assertRaisesRegex(ContractError, r"codeAnchors\[0\]\.endLine"):
            validate_atlas(graph)

    def test_structure_errors_precede_spans_and_spans_follow_document_order(self):
        graph = _snapshot()
        graph["codeGraph"]["nodes"][0]["endLine"] = 2
        graph["behaviorPlane"]["steps"][0]["codeAnchors"][0]["endLine"] = 2
        graph["consistencyAlerts"][0]["code"] = False
        with self.assertRaises(ContractError) as failed:
            validate_atlas(graph)
        self.assertEqual(str(failed.exception), "$.consistencyAlerts[0].code must be string")

        graph["consistencyAlerts"][0]["code"] = "orphan_export"
        with self.assertRaises(ContractError) as failed:
            validate_atlas(graph)
        self.assertEqual(str(failed.exception), "$.codeGraph.nodes[0].endLine must be at least startLine")

    def test_one_of_keeps_nested_error_path(self):
        graph = _snapshot()
        step = graph["behaviorPlane"]["steps"][0]
        step["status"] = "planned"
        with self.assertRaises(ContractError) as failed:
            validate_atlas(graph)
        self.assertEqual(str(failed.exception), "$.behaviorPlane.steps[0] does not match exactly one permitted shape")
        self.assertEqual(str(failed.exception.__cause__), "$.behaviorPlane.steps[0].receipt is not permitted")

    def test_planned_verified_failed_and_stale_receipt_invariants(self):
        graph = _snapshot()
        step = graph["behaviorPlane"]["steps"][0]
        receipt = step["receipt"]
        for status, outcome, valid in (
            ("planned", "passed", False),
            ("verified", None, False),
            ("verified", "failed", False),
            ("failed", "passed", False),
            ("failed", "failed", True),
            ("stale", None, False),
            ("stale", "passed", True),
            ("stale", "failed", True),
            ("planned", None, True),
        ):
            with self.subTest(status=status, outcome=outcome):
                step["status"] = status
                if outcome is None:
                    step.pop("receipt", None)
                else:
                    step["receipt"] = {**receipt, "outcome": outcome}
                if valid:
                    validate_atlas(graph)
                else:
                    with self.assertRaisesRegex(ContractError, r"behaviorPlane\.steps\[0\]"):
                        validate_atlas(graph)

    def test_ai_report_cannot_be_passed_as_a_run_receipt(self):
        graph = _snapshot()
        graph["behaviorPlane"]["steps"][0]["receipt"]["provenance"] = "ai_report"
        with self.assertRaisesRegex(ContractError, r"\.receipt\.provenance"):
            validate_atlas(graph)

    def test_boundary_configuration_requires_known_fields_and_one_deny_target(self):
        config = {
            "modules": {"app": ["app"], "auth": ["auth"]},
            "allow": [{"from": "app", "to": "auth"}],
            "deny": [{"from": "app", "toPath": "auth/raw"}],
            "sensitive": [{"label": "credential", "paths": ["auth/raw"]}],
        }
        self.assertIs(validate_boundary_config(config), config)
        with self.assertRaisesRegex(ContractError, r"\.extra"):
            validate_boundary_config({**config, "extra": []})
        config["deny"][0]["to"] = "auth"
        with self.assertRaisesRegex(ContractError, r"deny\[0\]"):
            validate_boundary_config(config)


if __name__ == "__main__":
    unittest.main()
