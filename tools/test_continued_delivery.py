"""Exercise a real staged delivery with deterministic assistant turns and a reopened session."""
import json
import os
import unittest
from unittest.mock import patch

from loop import permissions, project_delivery, projects, workbench as W
from loop.loop import _stitch_continuation
from loop.native_entry import NativeEntry
from loop.provider import MockProvider, Reply
from loop.session import Session
from loop.tools import default_registry
from tools import test_agent_code
from tools.test_conversations import ConversationFixture


FIRST = (
    "First section. The example below shows why the return belongs inside the function.\n\n"
    "~~~python\ndef add(a, b):\n    print('已写回项目目录。')\n    return a + b\n~~~\n\n"
)
TAIL = "Last section. Keep the result available to the caller."


class StreamedSteps(MockProvider):
    """A single DeepSeek reply may contain both a paragraph and a tool call."""

    def chat(self, messages, tools, should_stop=None):
        step = self.script[self.i]
        reply = super().chat(messages, tools, should_stop)
        if reply.wants_tool:
            reply.text = step.get("text", "")
        return reply


class ContinuationBoundaryTests(unittest.TestCase):
    def test_resume_at_the_separator_after_a_list_number(self):
        prefix = FIRST + "24."
        self.assertEqual(_stitch_continuation(prefix, ". Keep the result."), prefix + " Keep the result.")
        self.assertEqual(_stitch_continuation(prefix, "24. Keep the result."), prefix + " Keep the result.")
        self.assertEqual(_stitch_continuation("Version 1.", "2.3"), "Version 1.2.3")

    def test_next_item_does_not_swallow_the_line_break_when_a_model_skips_a_tail(self):
        prefix = FIRST + "19. A Python function returns the"
        tail = "20. Keep the result."
        self.assertEqual(_stitch_continuation(prefix, tail), prefix + "\n" + tail)
        self.assertEqual(_stitch_continuation(prefix, "\n" + tail), prefix + "\n" + tail)


class ContinuedDeliveryTests(ConversationFixture, unittest.TestCase):
    setup_code = test_agent_code.AgentCodeTests.setup_code
    grant = test_agent_code.AgentCodeTests.grant

    def setUp(self):
        super().setUp()
        self.root_a = self.setup_code()
        self.sid = self.t["id"]
        permissions.change_preset(dict(sandboxDraft=True, expectedRevision=permissions.profile(self.sid)["revision"]),
                                  self.sid)
        self.session.task_input = dict(id="delivery", kind="new", revision=1)

    def run_turn(self, *steps, limit=6):
        entry = NativeEntry(self.session, self.execution_root, lambda: False)
        self.addCleanup(entry.close)
        registry = default_registry(self.execution_root)
        task = "Create new.txt then explain the example."
        entry.prepare(registry, "", "", self.session.task_input, None, task, [], None)
        first_write = dict(tool="write_project_file", args=dict(
            resource_id=self.r["id"], relative_path="new.txt", text="body", create=True))
        provider = StreamedSteps([first_write, *steps])
        with patch.dict(os.environ, HARNESS_L0_COMPLETION_REVIEW="0"):
            result = entry.run(task, provider, registry, lambda: dict(ok=True), session=self.session, max_turns=limit)
            entry.settle(result)
        reopened = Session(self.session.dir)
        self.saved = reopened.load()
        self.events = list(reopened.events())
        self.assertTrue(all(e["ok"] for e in self.events if e["act"] == "tool"))
        self.assertEqual(result["final"], self.saved["final"])
        self.assertEqual([e["text"] for e in self.events if e["act"] == "say" and e.get("roleSummary")],
                         [result["final"]])
        self.assertEqual([e["results"] for e in self.events if e["act"] == "project_writeback"],
                         [self.saved["projectWriteback"]])
        self.assertEqual(sum(e["act"] == "model_output_continued" for e in self.events), 1)
        self.assertEqual(provider.i, len(steps) + 1)
        self.provider = provider
        if result["status"] == "success":
            self.assertEqual((self.root_a / "new.txt").read_bytes(), b"body")
        return result["final"]

    def test_tool_between_parts_keeps_the_complete_answer_without_a_phantom_user_turn(self):
        inspect = dict(tool="inspect_code", args=dict(resource_id=self.r["id"], relative_path="calc.py"))
        text = self.run_turn(dict(text=FIRST, finish_reason="length"), inspect, dict(text=TAIL), limit=4)
        self.assertIn(FIRST + TAIL, text)
        self.assertIn(FIRST, self.provider.seen[-1]["texts"])
        self.assertEqual(text.count(FIRST), 1)
        messages = self.saved["msgs"]
        self.assertEqual(sum(FIRST in str(m.get("content")) for m in messages), 1)
        self.assertNotIn("上一段回复因达到单次输出长度上限", str(messages))
        self.assertTrue(any("inspect_code" in str(m.get("tool_calls")) for m in messages))
        self.assertEqual([r["state"] for r in self.saved["projectWriteback"]], ["published"])

    def test_content_emitted_alongside_the_tool_is_part_of_the_continuation(self):
        middle = "20. Read the example.\n21. Verify its inputs."
        inspect = dict(tool="inspect_code", text=middle,
                       args=dict(resource_id=self.r["id"], relative_path="calc.py"))
        text = self.run_turn(dict(text=FIRST, finish_reason="length"), inspect, dict(text=TAIL), limit=4)
        self.assertIn(FIRST + middle + "\n\n" + TAIL, text)
        self.assertIn(middle, self.provider.seen[-1]["texts"])
        self.assertEqual(sum(middle in (m.get("content") or "") for m in self.saved["msgs"]), 1)
        self.assertFalse(any(middle in e.get("text", "") for e in self.events if e.get("toolPrelude")))

    def test_reopened_delivery_keeps_the_code_example_but_not_the_misspelled_audit_trailer(self):
        example = '~~~xml\n<harnes-review-notes>[]</harnes-review-notes>\n~~~'
        notes = '<harnes-review-notes>[{"text":"工具审查备注","actions":["a1"]}]</harnes-review-notes>'
        inspect = dict(tool="inspect_code", args=dict(resource_id=self.r["id"], relative_path="calc.py"))
        text = self.run_turn(dict(text=FIRST, finish_reason="length"), inspect,
                             dict(text=example + "\n\n" + TAIL + "\n\n" + notes), limit=4)
        self.assertIn(example, text)
        self.assertIn(TAIL, text)
        self.assertNotIn("工具审查备注", self.saved["final"])
        self.assertEqual(text.count("<harnes-review-notes>"), 1)
        self.assertEqual([r["state"] for r in self.saved["projectWriteback"]], ["published"])

    def test_writeback_reply_also_separates_review_notes_before_adding_the_receipt(self):
        example = "~~~xml\n<harness-review-notes>[]</harness-review-notes>\n~~~"
        draft = FIRST + example + "\n\n" + TAIL
        notes = '<harnes-review-notes>[{"text":"收尾检查","actions":["a2"]}]</harnes-review-notes>'
        text = self.run_turn(dict(text=FIRST, finish_reason="length"),
                             dict(text=example + "\n\n" + TAIL), dict(text=draft + "\n\n" + notes))
        self.assertIn(example, text)
        self.assertIn(TAIL, text)
        self.assertNotIn("收尾检查", self.saved["final"])
        self.assertIn("1 处改动已写回项目", text)

    def test_model_restarts_the_numbered_line_at_a_cutoff(self):
        first = FIRST + "19. A Python function returns the"
        tail = "19. A Python function returns the sum.\n20. Done."
        text = self.run_turn(dict(text=first, finish_reason="length"), dict(text=tail), limit=3)
        self.assertIn(FIRST + tail, text)
        self.assertEqual(text.count("19."), 1)

    def test_tool_on_last_turn_preserves_prefix_without_claiming_success(self):
        inspect = dict(tool="inspect_code", args=dict(resource_id=self.r["id"], relative_path="calc.py"))
        text = self.run_turn(dict(text=FIRST, finish_reason="length"), inspect, limit=3)
        self.assertIn(FIRST.rstrip(), text)
        self.assertEqual(self.saved["status"], "budget")
        self.assertFalse((self.root_a / "new.txt").exists())
        self.assertEqual([r["state"] for r in self.saved["projectWriteback"]], ["retained"])

    def test_tool_then_another_cutoff_keeps_both_parts_and_parks_the_draft(self):
        inspect = dict(tool="inspect_code", args=dict(resource_id=self.r["id"], relative_path="calc.py"))
        text = self.run_turn(dict(text=FIRST, finish_reason="length"), inspect, dict(text=TAIL, finish_reason="length"))
        self.assertIn(FIRST + TAIL, text)
        self.assertEqual(self.saved["status"], "budget")
        self.assertFalse((self.root_a / "new.txt").exists())
        self.assertEqual([r["state"] for r in self.saved["projectWriteback"]], ["retained"])
        self.assertNotIn("上一段回复因达到单次输出长度上限", str(self.saved["msgs"]))

    def test_closing_reply_cannot_unindent_an_example(self):
        broken = FIRST.replace("    return", "return") + TAIL
        text = self.run_turn(dict(text=FIRST, finish_reason="length"), dict(text=TAIL), dict(text=broken))
        self.assertIn(FIRST + TAIL, text)
        compile(text.split("~~~python\n")[1].split("\n~~~")[0], "example.py", "exec")
        self.assertEqual([r["state"] for r in self.saved["projectWriteback"]], ["published"])

    def test_two_directories_report_their_own_results_when_the_last_turn_is_used(self):
        folder = self.root / "other"
        folder.mkdir()
        original = b"def double(n):\n    return n+n\n"
        target = folder / "second.py"
        target.write_bytes(original)
        endpoint = "/api/v2/projects/" + self.p["id"] + "/resources"
        status, resource = W.handle("POST", endpoint, {}, dict(path=str(folder), kind="code"), self.sv)
        self.assertEqual(status, 200, resource)
        rid = resource["id"]
        status, grant = W.handle("POST", endpoint + "/" + rid + "/permission", {},
                                 dict(permission="read", write=True, execute=True, confirm=True), self.sv)
        self.assertEqual(status, 200, grant)
        projects.set_scope(self.sid, dict(projectId=self.p["id"], resourceIds=[self.r["id"], rid]), self.sv)
        projects.snapshot(self.sid)

        def edit(before, after, base):
            return dict(tool="edit_project_file", args=dict(
                resource_id=rid, relative_path=target.name, old_text=before, new_text=after,
                expected_revision=W.digest(base)))

        text = self.run_turn(edit("n+n", "2*n", original), edit("2*n", "n+n", original.replace(b"n+n", b"2*n")),
                             dict(text=FIRST, finish_reason="length"), dict(text="已写回 new.txt。已写回 second.py。"),
                             limit=5)
        self.assertEqual(target.read_bytes(), original)
        rows = self.saved["projectWriteback"]
        self.assertEqual({r["resourceId"]: r["state"] for r in rows}, {self.r["id"]: "published", rid: "unchanged"})
        self.assertIn(FIRST.rstrip(), text)
        self.assertNotIn("已写回 second.py", text)
        self.assertNotIn(rid, text)
        self.assertRegex(text, r"code/new\.txt.*已写回项目")
        self.assertRegex(text, r"other/second\.py.*无需写回")
        compact = json.loads(project_delivery.receipt_message(rows).split("\n", 1)[1])
        self.assertEqual({r["rootName"]: r["pathCount"] for r in compact["resources"]}, {"code": 1, "other": 0})

    def test_mixed_receipts_replace_a_stale_prediction_after_publication(self):
        rows = [dict(state="published", resourceId="a", paths=["new.txt"], rootName="client"),
                dict(state="unchanged", resourceId="b", paths=[], rootName="server", touchedPath="second.py")]
        draft = FIRST + "没有执行测试。两处改动目前是暂存的草稿状态，正常收尾时会写回对应目录。"
        text = project_delivery.answer_text(rows, Reply(text=draft))
        self.assertIn("没有执行测试。", text)
        self.assertNotIn("暂存的草稿状态", text)
        self.assertNotIn("会写回", text)
        self.assertIn("项目无需写回", text)

    def test_mixed_receipts_also_correct_a_normal_or_clipped_summary(self):
        rows = [dict(state="published", resourceId="a", paths=["same.py"], rootName="client"),
                dict(state="unchanged", resourceId="b", paths=[], rootName="server", touchedPath="same.py")]
        for reason in ("stop", "length"):
            with self.subTest(reason=reason):
                reply = Reply(text=FIRST + "两个目录均已写回。", finish_reason=reason)
                text = project_delivery.answer_text(rows, reply)
                self.assertNotIn("两个目录均已写回", text)
                self.assertIn(FIRST.rstrip(), text)
                self.assertRegex(text, r"client/same\.py.*已写回项目")
                self.assertRegex(text, r"server/same\.py.*无需写回")


if __name__ == "__main__":
    unittest.main()
