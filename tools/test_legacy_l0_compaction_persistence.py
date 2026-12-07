"""A legacy L0 run persists adopted history across a session reload."""

import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from loop import context_manager, execution_policy, runtime, video_inputs, workbench
from loop.loop import run
from loop.provider import Msg, OpenAICompatProvider
from loop.session import Session
from loop.tools import Registry
from tools.test_context_checkpoints import fixture_input_tokens
from tools.test_conversations import ConversationFixture


class LegacyL0CompactionPersistenceTests(ConversationFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        status, thread = self.call("POST")
        self.assertEqual(status, 200, thread)
        self.directory = self.root / thread["id"]
        registered = workbench.registry()["threads"][thread["id"]]
        workspace = workbench.workspace(registered["workspaceId"])
        self.workspace = Path(workspace["path"])
        self.capacity = 20000
        self.provider = OpenAICompatProvider(
            base_url="http://127.0.0.1:1/v1", api_key="local-only", model="replay",
        )
        self.provider.count_input_tokens = fixture_input_tokens
        self.provider.max_tokens = 1024
        self.requests = []
        self.old_reply = "保留原始记录\n" + "a" * 24000 + "归档原文中的标记" + "b" * 24000

    def open_run(self):
        runtime.register(self.directory, os.getpid())
        session = Session(self.directory)
        execution_policy.begin(session, execution_policy.defaults(), self.workspace)
        context_manager.bind_capacity(session, self.provider, self.capacity)
        return session

    def reopen(self, session):
        restarted = Session(session.dir)
        restarted.execution_budget = session.execution_budget
        context_manager.bind_capacity(restarted, self.provider, self.capacity)
        return restarted

    def replay(self, *replies):
        remaining = iter(replies)

        def receive(request, should_stop=None):
            body = json.loads(request.data)
            context_manager.validate_pairs(body["messages"])
            self.assertLess(fixture_input_tokens(body), self.capacity)
            self.requests.append(body["messages"])
            return {"choices": [{"message": {"content": next(remaining)}, "finish_reason": "stop"}]}

        return patch.object(self.provider, "_once", side_effect=receive)

    def execute(self, session, text, history=()):
        result = run(
            text, execution_policy.provider(self.provider, session, "executor"), Registry(),
            lambda: {"ok": True}, session=session, max_turns=1, system="仅核对已有记录",
            resume_msgs=[*history, Msg("user", text)] if history else None,
        )
        self.assertEqual(result["status"], "success", result["why"])

    def test_compacted_text_persists_and_resume_reuses_its_original_checkpoint(self):
        session = self.open_run()
        initial_question = "记录原始任务"
        followup = "接着使用上一轮的记录"
        with self.replay(self.old_reply, "已核对上一轮", "重开后继续处理"):
            self.execute(session, initial_question)
            history = [Msg.load(message) for message in session.load()["msgs"]]
            self.execute(session, followup, history)

            references = [json.loads(message["content"]) for message in self.requests[1]
                          if context_manager.is_history_reference(message)]
            self.assertEqual(len(references), 1)
            reference = references[0]
            checkpoint_id = reference["checkpointId"]
            page = context_manager.checkpoint_page(self.directory)
            self.assertEqual(page["totalCheckpoints"], 1)
            self.assertEqual(page["checkpoints"][0]["id"], checkpoint_id)
            checkpoint_path = self.directory / "context-checkpoints" / f"cp-{checkpoint_id}.json"
            checkpoint_bytes = checkpoint_path.read_bytes()
            checkpoint = json.loads(checkpoint_bytes)
            self.assertFalse(checkpoint["workingView"])
            original = checkpoint["original"]["messages"]
            self.assertEqual(original[reference["messageIndex"]]["content"], self.old_reply)
            self.assertEqual([message["content"] for message in self.requests[1]
                              if message["role"] == "user"], [initial_question, followup])

            restarted = self.reopen(session)
            checkpoint_state = restarted.load()
            self.assertIn("msgs", checkpoint_state)
            self.assertEqual([json.loads(message["content"]) for message in checkpoint_state["msgs"]
                              if context_manager.is_history_reference(message)], [reference],
                             "legacy compaction was sent to the model but lost from session.json")
            history = [Msg.load(message) for message in checkpoint_state["msgs"]]
            self.execute(restarted, "继续", history)

        self.assertEqual(len(self.requests), 3)
        self.assertEqual([json.loads(message["content"]) for message in self.requests[2]
                          if context_manager.is_history_reference(message)], [reference])
        self.assertEqual(checkpoint_path.read_bytes(), checkpoint_bytes)
        self.assertEqual(context_manager.checkpoint_page(self.directory)["totalCheckpoints"], 1)

    def test_compaction_keeps_old_video_markers_on_disk_and_filters_future_requests(self):
        session = self.open_run()
        text_part = {"type": "text", "text": "视频旁的说明要继续保留"}
        urls = {"standalone.mp4": "data:image/png;base64,AA==",
                "mixed.mp4": "data:image/png;base64,AQ=="}
        standalone, mixed = [
            video_inputs.part(dict(id=ident * 32, run=session.run_id, name=name,
                                   mime="video/mp4", attachment=False))
            for ident, name in zip(("a", "b"), urls)
        ]
        media_messages = [Msg("user", [standalone]), Msg("user", [text_part, mixed])]

        def frames(thread_id, reference):
            self.assertEqual(thread_id, self.directory.name)
            return {"image": {"data_url": urls[reference["name"]], "bytes": 1}, "frames": [0]}

        def image_urls(messages):
            return [block["image_url"]["url"] for message in messages
                    if isinstance(message["content"], list) for block in message["content"]
                    if block["type"] == "image_url"]

        # Decode and access checks are covered separately. The normal provider
        # still builds the wire request from the markers in the original run.
        with (self.replay(self.old_reply, "已接上记录", "重开后继续"),
              patch.object(video_inputs, "frames", side_effect=frames) as decode,
              patch.object(video_inputs, "authorize")):
            self.execute(session, "核对两段视频", media_messages)
            self.assertEqual(image_urls(self.requests[0]), list(urls.values()))
            self.assertEqual(decode.call_count, 2)

            # A process with a new creation identity gets a new run in this
            # conversation, so the previously sent video frames must expire.
            with patch.object(runtime, "identity", return_value="reopened-test-process"):
                next_run = self.open_run()
                self.assertNotEqual(next_run.run_id, session.run_id)
                history = [Msg.load(message) for message in next_run.load()["msgs"]]
                self.execute(next_run, "请继续处理旧记录", history)
                restarted = self.reopen(next_run)
                saved = restarted.load()["msgs"]
                self.assertEqual(saved[1:3], [message.dump() for message in media_messages])
                self.assertTrue(any(context_manager.is_history_reference(message) for message in saved))
                self.execute(restarted, "再继续", [Msg.load(message) for message in saved])

            self.assertEqual(decode.call_count, 2)

        self.assertEqual(len(self.requests), 3)
        for messages in self.requests[1:]:
            self.assertEqual(image_urls(messages), [])
            self.assertEqual([message["content"] for message in messages
                              if isinstance(message["content"], list)], [[text_part]])
            self.assertTrue(any(context_manager.is_history_reference(message) for message in messages))
        self.assertEqual(context_manager.checkpoint_page(self.directory)["totalCheckpoints"], 1)


if __name__ == "__main__":
    unittest.main()
