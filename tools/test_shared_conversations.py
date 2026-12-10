import json
import unittest
from unittest.mock import patch

from loop import projects, shared_conversations as shared, workbench as W
from loop.tools import reset_call, set_call
from tools.test_conversations import ConversationFixture


class SharedConversationTests(ConversationFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        resolver = patch("loop.code_service.RuntimeView._resolve_sid", side_effect=self.sv._resolve_sid)
        resolver.start()
        self.addCleanup(resolver.stop)
        self.project = W.handle("POST", "/api/v2/projects", {}, {"name":"Compiler"}, self.sv)[1]["id"]

    def chat(self, title, project=None):
        return self.call("POST", body={"title":title, "projectId":project})[1]["id"]

    def events(self, ident, *rows):
        path = self.root / ident / "events.jsonl"
        with path.open("a", encoding="utf8", newline="\n") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")

    def identity(self, ident):
        token = set_call(dict(sessionId=ident, runId="live-test", role="executor"))
        self.addCleanup(reset_call, token)
        return W.workspace(projects.conversation(ident)["workspaceId"])["path"]

    def test_project_read_is_ondemand_public_and_revocable(self):
        owner = self.chat("Build", self.project)
        source = self.chat("Compiler handoff", self.project)
        outside = self.chat("Unrelated")
        tool_root = self.identity(owner)
        long = "词法单元" * 1500
        self.events(source, dict(seq=1, act="user", text="工单"),
                    dict(seq=2, act="say", text=long, role="executor"),
                    dict(seq=3, act="ask_human", question="选择编译目标？", role="executor"),
                    dict(seq=4, act="say", text="PRIVATE-CHILD", agent_id="isolated"),
                    dict(seq=5, act="say", text="PRIVATE-PRELUDE", toolPrelude=True),
                    dict(seq=6, act="agent_thought_chunk", text="PRIVATE-THINK"),
                    *(dict(seq=i, act="tool", text="PRIVATE-RECEIPT") for i in range(7, 120)))
        self.assertEqual([t["id"] for t in shared.tool_list(tool_root,query="handoff")["conversations"]],[source])
        self.assertEqual(shared.tool_list(tool_root,query="Unrelated")["conversations"],[])
        page = shared.tool_read(tool_root, conversation_id=source)
        self.assertEqual([t["seq"] for t in page["turns"]], [1,2,3])
        self.assertNotIn("PRIVATE-", json.dumps(page))
        second = page["turns"][1]
        params = dict(position=second["position"], offset=second["nextOffset"], generation=page["generation"])
        text = second["text"]
        while params["offset"] is not None:
            rest = shared.tool_read(tool_root, conversation_id=source, **params)["turns"][0]
            text += rest["text"]
            params["offset"] = rest["nextOffset"]
        self.assertEqual(text,long)
        with self.assertRaises(W.Problem) as outside_error:
            shared.tool_read(tool_root, conversation_id=outside)
        self.assertEqual(outside_error.exception.status,403)
        W.change_registry(lambda d:d["threads"][source].update(projectId=None))
        with self.assertRaises(W.Problem) as revoked:
            shared.tool_read(tool_root, conversation_id=source, before=second["position"],generation=page["generation"])
        self.assertEqual(revoked.exception.status,403)

    def test_fork_frozen_nested_projectless_and_rebuilt_source(self):
        a = self.chat("ordinary")
        self.events(a, dict(seq=1,act="user",text="retained decision"))
        code,b = self.call("POST","/"+a+"/fork")
        self.assertEqual(code,200)
        code,c = self.call("POST","/"+b["id"]+"/fork")
        self.assertEqual(code,200)
        self.events(a,dict(seq=2,act="user",text="later decision"))
        self.assertEqual(shared.read(b["id"])["turns"][0]["text"],"retained decision")
        earlier = shared.read(c["id"])
        self.assertEqual(earlier["earlierSource"],a)
        self.assertEqual(shared.read(c["id"],a)["turns"][0]["text"],"retained decision")
        another = self.chat("other")
        with self.assertRaises(W.Problem):
            shared.read(another,a)
        (self.root/a/"events.jsonl").write_text(json.dumps(dict(seq=1,act="user",text="rewritten"))+"\n",encoding="utf8")
        with self.assertRaises(W.Problem) as changed:
            shared.read(b["id"])
        self.assertEqual(changed.exception.code,"history_changed")

    def test_restricted_threads_removed_projects_and_wrong_runtime_root(self):
        a=self.chat("Main",self.project)
        b=self.chat("Peer",self.project)
        restricted=self.chat("Evidence",self.project)
        W.change_registry(lambda d:d["threads"][restricted].update(readonlyEvidence=True))
        tool_root=self.identity(a)
        for source in (a, restricted, "missing"):
            with self.assertRaises(W.Problem):
                shared.tool_read(tool_root, conversation_id=source)
        with self.assertRaises(W.Problem):
            shared.read(restricted,a)
        with self.assertRaises(W.Problem):
            shared.tool_read(W.workspace(projects.conversation(b)["workspaceId"])["path"],conversation_id=a)
        W.change_registry(lambda d:d["projects"][self.project].update(removed=True))
        with self.assertRaises(W.Problem):
            shared.tool_list(tool_root)
        with self.assertRaises(W.Problem):
            shared.tool_read(tool_root,conversation_id=b)

    def test_empty_freeze_and_malformed_paging(self):
        a=self.chat("Empty")
        b=self.call("POST","/"+a+"/fork")[1]["id"]
        self.events(a,dict(seq=1,act="user",text="posted after fork"))
        self.assertEqual(shared.read(b)["turns"],[])
        code,err=W.handle("GET","/api/v2/conversations/threads/"+b+"/fork",{"position":["bad"]},{},self.sv)
        self.assertEqual((code,err["code"]),(400,"invalid_cursor"))

    def test_message_level_fork_truncates_later_turns_and_validates_position(self):
        from loop import event_index
        a = self.chat("Multi-turn")
        self.events(
            a,
            dict(seq=1, act="user", text="First question"),
            dict(seq=2, act="say", text="First answer", role="executor"),
            dict(seq=3, act="user", text="Second question"),
            dict(seq=4, act="say", text="Second answer", role="executor"),
        )
        rows, _, meta = event_index.page(self.root / a / "events.jsonl", limit=10)
        first_answer_offset = next(row["sourceOffset"] for row in rows if row.get("seq") == 2)
        code, forked = self.call("POST", "/" + a + "/fork", {"position": first_answer_offset, "generation": meta["generation"]})
        self.assertEqual(code, 200, forked)
        page = shared.read(forked["id"])
        self.assertEqual([t["seq"] for t in page["turns"]], [1, 2])
        self.assertEqual([t["text"] for t in page["turns"]], ["First question", "First answer"])
        ctx = shared.initial_context(projects.conversation(forked["id"]), self.root / forked["id"])
        self.assertIn("First answer", ctx)
        self.assertNotIn("Second answer", ctx)
        self.assertEqual(self.call("POST", "/" + a + "/fork", {"position": -1})[0], 400)
        self.assertEqual(self.call("POST", "/" + a + "/fork", {"position": "bad"})[0], 400)
        self.assertEqual(self.call("POST", "/" + a + "/fork", {"position": first_answer_offset + 1})[0], 409)
        self.assertEqual(
            self.call("POST", "/" + a + "/fork", {"position": first_answer_offset, "generation": "stale-gen"})[1]["code"],
            "history_changed",
        )
