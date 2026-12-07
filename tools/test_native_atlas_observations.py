"""Verify the native Atlas report against recorded check/source authority."""

import json
from types import SimpleNamespace
import unittest
from uuid import uuid4

from loop import atlas_observations as observations, code_service as C, evidence, native_atlas, projects, workbench as W
from loop.tools import reset_call, set_call
from tools import test_agent_code as fixtures
from tools.test_conversations import ConversationFixture


class NativeAtlasObservationTests(ConversationFixture, unittest.TestCase):
    setup_code = fixtures.AgentCodeTests.setup_code
    grant = fixtures.AgentCodeTests.grant

    def setUp(self):
        super().setUp()
        self.code = self.setup_code()
        self.session.run_id = "e" * 32
        self.session.task_input = {"id": "atlas-test-task", "revision": 2}
        self.owner = {"sessionId": self.t["id"], "runId": self.session.run_id, "actionId": "a" * 32,
                      "role": "executor", "nativeExecutor": True,
                      "logicalTaskId": "atlas-test-task", "demandRevision": 2}
        self.plan = {"id": "calculate", "title": "Check addition", "location": "Calculation",
                     "symbols": ["calc.py#add"], "riskTags": ["read_only"],
                     "check": {"framework": "unittest", "selector": "test_calc.AddTests.test_add"}}
        self.resource = self.r["id"]
        self.authority = native_atlas.authority(self.t["id"], self.resource, projects.scope(self.t["id"])["revision"])

    def plan_step(self, owner=None):
        token = set_call(owner or self.owner)
        try:
            return observations.record(self.session, self.execution_root, self.resource, step=self.plan)
        finally:
            reset_call(token)

    def steps(self):
        response = native_atlas.view(self.t["id"], self.resource, self.authority["scopeRevision"])
        return response["frames"][-1]["document"]["behaviorPlane"]["steps"]

    def result(self, outcome, *, matches=True, include_case=True):
        operation = {"id": uuid4().hex, "operation": "check", "resourceId": self.resource, "workspaceId": self.ws["id"],
                     "source": dict(self.owner, actionId="c" * 32), "beforeRevision": "measured",
                     "state": "completed", "target": {"purpose": "acceptance"}}
        operation["target"]["atlasWitnesses"] = observations.check_witnesses(
            self.t["id"], self.code, operation, None,
        )
        operation["result"] = {
            "verification": {"status": outcome, "revision": "measured"},
            "execution": {"executed": True, "sourceRevision": "measured" if matches else "other"},
            "diagnostics": {"testReport": {"cases": [
                {**self.plan["check"], "state": outcome},
            ] if include_case else []}},
        }
        C.record(self.t["id"], operation)
        return operation

    def test_verified_witness_becomes_stale_after_downstream_edit(self):
        (self.code / "helper.py").write_text("def identity(value):\n    return value\n", encoding="utf-8")
        (self.code / "calc.py").write_text(
            "from helper import identity\ndef add(a,b):\n    return identity(a+b)\n", encoding="utf-8",
        )
        saved = self.plan_step()
        self.assertEqual(saved["demandRevision"], 2)
        self.assertEqual(self.steps()[0]["status"], "planned")
        trusted = self.result("passed")
        self.assertTrue(trusted["target"]["atlasWitnesses"])
        verified = self.steps()[0]
        self.assertEqual(verified["status"], "verified")
        self.assertEqual(verified["receipt"]["evidenceRef"], "c" * 32)
        (self.code / "helper.py").write_text("def identity(value):\n    return 0\n", encoding="utf-8")
        stale = self.steps()[0]
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["receipt"], verified["receipt"])

    def test_failure_needs_a_matching_report_and_a_source_witness(self):
        self.plan_step()
        self.result("passed", include_case=False)
        self.assertEqual(self.steps()[0]["status"], "planned")
        self.result("passed", matches=False)
        self.assertEqual(self.steps()[0]["status"], "planned")
        self.result("failed")
        self.assertEqual(self.steps()[0]["status"], "failed")
        (self.code / "calc.py").write_text("def add(a,b):\n    return a + b\n", encoding="utf-8")
        operation = self.result("passed")
        self.assertEqual(operation["target"]["atlasWitnesses"], [])
        self.assertEqual(self.steps()[0]["status"], "stale")

    def test_scope_and_replaced_plan_do_not_borrow_an_earlier_receipt(self):
        with self.assertRaisesRegex(W.Problem, "需求版本"):
            self.plan_step(dict(self.owner, demandRevision=1))
        self.plan_step()
        self.result("passed")
        self.plan = dict(self.plan, title="Check a different expectation")
        self.plan_step(dict(self.owner, actionId="d" * 32))
        self.assertEqual(self.steps()[0]["status"], "planned")
        self.grant(permission="none")
        with self.assertRaises(W.Problem):
            self.steps()

    def test_binding_requires_an_original_action_in_this_run(self):
        aid = "9" * 32
        directory = C.RuntimeView().RUNS / self.t["id"]
        directory.mkdir(parents=True, exist_ok=True)
        output = evidence.capture(SimpleNamespace(dir=directory), aid, {"ok": True, "resourceId": self.resource,
                                                       "path": "calc.py", "text": "def add(a,b):"}, tool="inspect_code")
        event = {"seq": 1, "act": "action", "action_id": aid, "role": "executor", "run_id": self.session.run_id,
                 "tool": "inspect_code", "state": "completed", "args": {"resource_id": self.resource},
                 "outputEvidence": output}
        (directory / "events.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
        binding = {"id": "addition", "target": "calc.py#add", "meaning": "Calculation entry",
                   "plannedLink": "Call add from the interface", "evidenceRefs": ["8" * 32]}
        token = set_call(self.owner)
        try:
            with self.assertRaises(W.Problem):
                observations.record(self.session, self.execution_root, self.resource, binding=binding)
            observations.record(self.session, self.execution_root, self.resource, binding=dict(binding, evidenceRefs=[aid]))
        finally:
            reset_call(token)
        response = native_atlas.view(self.t["id"], self.resource, self.authority["scopeRevision"])
        rows = response["frames"][-1]["document"]["behaviorPlane"]["bindings"]
        self.assertEqual([(aid, "ai_report")], [(row["evidenceRefs"][0], row["provenance"]) for row in rows])


if __name__ == "__main__":
    unittest.main()
