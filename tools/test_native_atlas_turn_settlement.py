"""Record a native Atlas turn only after its exact staged source is published."""

import os
import unittest
from unittest.mock import patch

from loop import atlas_annotations, native_atlas, permissions, projects, workbench as W
from loop.native_entry import NativeEntry
from loop.provider import MockProvider, Reply
from loop.tools import default_registry
from tools import test_agent_code as fixtures
from tools.test_conversations import ConversationFixture


class NativeAtlasTurnSettlementTests(ConversationFixture, unittest.TestCase):
    setup_code = fixtures.AgentCodeTests.setup_code
    grant = fixtures.AgentCodeTests.grant

    def setUp(self):
        super().setUp()
        self.code = self.setup_code()
        # 三个场景都需要先产生待写回的草稿，只为本次测试会话开启。
        session_id = self.t["id"]
        permissions.change_preset(
            dict(sandboxDraft=True, expectedRevision=permissions.profile(session_id)["revision"]),
            session_id,
        )
        self.resource_id = self.r["id"]
        self.target = self.code / "new_behavior.py"
        self.content = "def new_behavior():\n    return 1\n"
        self.run_id = "b" * 32
        self.session.run_id = self.run_id
        self.session.task_input = dict(id="atlas-writeback", revision=1, kind="new")
        self.authority = native_atlas.authority(
            self.t["id"], self.resource_id, projects.scope(self.t["id"])["revision"],
        )
        self.ledger = atlas_annotations.turn_ledger(self.authority)

    def execute(self, *steps):
        rid = self.resource_id
        entry = NativeEntry(self.session, self.execution_root, lambda: False)
        self.addCleanup(entry.close)
        registry = default_registry(self.execution_root)
        task = "Create the new behavior and record its Atlas step."
        provider = MockProvider([
            dict(tool="write_project_file", args=dict(resource_id=rid, relative_path=self.target.name,
                                                      create=True, text=self.content)),
            dict(tool="atlas_record_turn", args=dict(resource_id=rid, title="本轮新入口", kind="behavior", flows=[
                dict(title="调用新入口", steps=[dict(path=self.target.name, symbolId="new_behavior.py#new_behavior",
                                                       label="运行新增函数")]),
            ])),
            *steps,
        ])
        respond = provider.chat
        observed = []

        def inspect(messages, tools, **kwargs):
            if any("[project-writeback]" in str(message.content) for message in messages):
                self.assertEqual(tools, [])
                self.assertTrue(any("[atlas-turns]" in str(message.content) for message in messages))
                return Reply(text="已检查交付回执。")
            if provider.i == 2:
                status = self.session.load()["atlasTurnSettlement"]
                self.assertEqual(status["runId"], self.run_id)
                intent = next(iter(status["intents"].values()))
                observed.append(intent["revision"])
                self.assertEqual(intent["state"], "pending")
                self.assertIsNone(self.ledger.latest_turn())
                self.assertFalse(self.target.exists())
            return respond(messages, tools, **kwargs)

        provider.chat = inspect
        with (patch.object(self.session, "owned_run_id", return_value=self.run_id),
              patch.dict(os.environ, HARNESS_L0_COMPLETION_REVIEW="0")):
            entry.prepare(registry, "", "", self.session.task_input, None, task, [], None)
            run = entry.run(task, provider, registry, lambda: dict(ok=True), session=self.session, max_turns=12)
            entry.settle(run)
        result = self.session.load()
        status = next(iter(result["atlasTurnSettlement"]["intents"].values()))
        writeback = next(row for row in result["projectWriteback"] if row["resourceId"] == rid)
        self.assertEqual(observed, [status["revision"]])
        return run, status, writeback

    def test_same_stage_is_recorded_once_with_the_new_symbol(self):
        run, status, writeback = self.execute(dict(text="已提交本轮改动。"))
        self.assertEqual((run["status"], status["state"], writeback["state"]), ("success", "recorded", "published"))
        self.assertEqual(writeback["revision"], status["revision"])
        turn = self.ledger.latest_turn()
        self.assertEqual(turn["id"], status["receipt"]["turnId"])
        self.assertEqual(turn["changedPaths"], [self.target.name])
        self.assertEqual(self.ledger.read_blob(turn["headFiles"][self.target.name]), self.content.encode())
        self.assertEqual(turn["flows"][0]["steps"][0]["symbolId"], "new_behavior.py#new_behavior")
        self.assertIn("图谱已记录「本轮新入口」", run["final"])
        atlas_annotations.settle_run_turns(self.session, self.run_id, [writeback])
        self.assertEqual(len(self.ledger.load()["turns"]), 1)

    def test_later_staged_edit_is_written_but_does_not_relabel_the_round(self):
        run, status, writeback = self.execute(dict(tool="edit_project_file", args=dict(
            resource_id=self.resource_id, relative_path=self.target.name, expected_revision=W.digest(self.content.encode()),
            old_text="return 1", new_text="return 2",
        )), dict(text="已提交本轮改动。"))
        self.assertEqual((run["status"], status["state"], writeback["state"]), ("success", "skipped", "published"))
        self.assertNotEqual(writeback["revision"], status["revision"])
        self.assertIsNone(self.ledger.latest_turn())
        self.assertIn("return 2", self.target.read_text(encoding="utf-8"))
        self.assertIn("写回的是后来修改过的草稿版本", run["final"])

    def test_waiting_for_user_preserves_draft_without_creating_an_atlas_turn(self):
        run, status, writeback = self.execute(dict(tool="ask_human", args=dict(question="需要继续吗？")))
        self.assertEqual((run["status"], status["state"], writeback["state"]),
                         ("needs_human", "skipped", "retained"))
        self.assertIsNone(self.ledger.latest_turn())
        self.assertFalse(self.target.exists())
        self.assertIn("这版草稿没有写回项目", run["final"])


if __name__ == "__main__":
    unittest.main()
