"""A second output cutoff must still settle a draft whose edits cancel out."""

import os
import unittest
from unittest.mock import patch

from loop import permissions, workbench as W
from loop.native_entry import NativeEntry
from loop.provider import MockProvider
from loop.session import Session
from loop.tools import default_registry
from tools import test_agent_code
from tools.test_conversations import ConversationFixture


class ZeroDiffContinuationTests(ConversationFixture, unittest.TestCase):
    setup_code = test_agent_code.AgentCodeTests.setup_code
    grant = test_agent_code.AgentCodeTests.grant

    def test_cancelled_out_edits_report_unchanged_when_continuation_is_cut_off(self):
        target = self.setup_code() / "calc.py"
        sid = self.t["id"]
        permissions.change_preset(
            dict(sandboxDraft=True, expectedRevision=permissions.profile(sid)["revision"]), sid,
        )
        before = target.read_bytes()
        edited = before.replace(b"return a-b", b"return a+b")
        self.assertNotEqual(edited, before)
        self.session.task_input = dict(id="reverted-edits", revision=1, kind="new")
        entry = NativeEntry(self.session, self.execution_root, lambda: False)
        self.addCleanup(entry.close)
        registry = default_registry(self.execution_root)
        task = "Temporarily change calc.py, restore the original, and explain."
        entry.prepare(registry, "", "", self.session.task_input, None, task, [], None)
        edit = dict(resource_id=self.r["id"], relative_path=target.name)
        first = (
            "The edits cancel out. The first changed subtraction to addition. "
            "The second restored the original expression in the same draft.\n\n"
            "~~~python\ndef add(a, b):\n    return a + b\n~~~\n\n"
        )
        last = "Subtraction is still the original operation."
        provider = MockProvider([
            dict(tool="edit_project_file", args=dict(edit, expected_revision=W.digest(before),
                                                     old_text="return a-b", new_text="return a+b")),
            dict(tool="edit_project_file", args=dict(edit, expected_revision=W.digest(edited),
                                                     old_text="return a+b", new_text="return a-b")),
            dict(text=first, finish_reason="length"),
            dict(text=last, finish_reason="length"),
        ])
        with patch.dict(os.environ, HARNESS_L0_COMPLETION_REVIEW="0"):
            result = entry.run(task, provider, registry, lambda: dict(ok=True), session=self.session, max_turns=5)
            entry.settle(result)

        reopened = Session(self.session.dir)
        saved = reopened.load()
        events = list(reopened.events())
        self.assertEqual([e["ok"] for e in events if e["act"] == "tool"], [True, True])
        self.assertEqual(sum(e["act"] == "model_output_continued" for e in events), 1)
        self.assertEqual((result["status"], saved["status"], provider.i), ("budget", "budget", 4))
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(saved["final"], result["final"])
        self.assertIn(first + last, result["final"])
        rows = saved.get("projectWriteback", [])
        self.assertEqual([(r["resourceId"], r["state"]) for r in rows], [(self.r["id"], "unchanged")])
        self.assertEqual([e["results"] for e in events if e["act"] == "project_writeback"], [rows])
        self.assertEqual(result["final"].count("无需写回"), 1)


if __name__ == "__main__":
    unittest.main()
