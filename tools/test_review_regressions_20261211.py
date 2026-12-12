"""针对 2026-12-11 合入前复核第二批全部 16 项问题（B1–B16）与 3 项验收缺口（G1–G3）的专项回归测试。"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from loop import (
    code_service as C,
    context_manager as CM,
    context_view as CV,
    control as CTRL,
    history_compaction as HC,
    input_budget as IB,
    loop as LOOP,
    memory_learning as ML,
    permissions as PERMS,
    policy as POLICY,
    project_delivery as PD,
    project_task_view as PTV,
    projects as PROJ,
    review_notes as RN,
    subtasks as SUB,
    task_input as TI,
    workbench as W,
    worker_plugins as WP,
    workspace_instructions as WI,
)
from loop.context_inspection import active_request
from loop.filelock import atomic_json
from loop.provider import Msg, OpenAICompatProvider, Reply, StreamAcc
from loop.session import Session
from loop.tools import Registry, reset_call, set_call


def _load_run_task_module():
    spec = importlib.util.spec_from_file_location(
        "run_task_cli_under_test",
        str(Path(__file__).resolve().parents[1] / "bin" / "run-task.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ReviewRegressions20261211Tests(unittest.TestCase):
    # ── B1: Gemini 并行工具同索引省略 ID 尾段归还给未闭合槽位 ──────────
    def test_b01_parallel_tool_idless_tail_routes_to_incomplete_slot_via_chat_stream(self):
        posts = []

        class SSEHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                posts.append(1)
                chunks = [
                    # A 先发半截参数
                    {"choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": 0, "id": "call_A", "type": "function",
                         "function": {"name": "read_file", "arguments": '{"path":'}}
                    ]}}]},
                    # B 同一索引发完整参数
                    {"choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": 0, "id": "call_B", "type": "function",
                         "function": {"name": "list_dir", "arguments": '{"dir":"."}'}}
                    ]}}]},
                    # 省略 ID 的尾段属于尚未闭合的 A，绝不能拼进已经闭合的 B
                    {"choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": 0, "function": {"arguments": '"a.py"}'}}
                    ]}, "finish_reason": "tool_calls"}]},
                ]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for c in chunks:
                    self.wfile.write(("data: " + json.dumps(c) + "\n\n").encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), SSEHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        prov = OpenAICompatProvider(
            base_url=f"http://127.0.0.1:{server.server_port}/v1",
            api_key="test-key",
            model="gemini-2.5-pro",
        )
        reply = prov.chat_stream([Msg("user", "并行调用两个工具")], [])
        self.assertEqual(len(posts), 1, "不应触发假断网重试")
        self.assertEqual(len(reply.tool_calls), 2)
        by_id = {c["id"]: (c["name"], c["args"]) for c in reply.tool_calls}
        self.assertEqual(by_id["call_A"], ("read_file", {"path": "a.py"}))
        self.assertEqual(by_id["call_B"], ("list_dir", {"dir": "."}))

        # 对照：同索引两条完整无 ID 调用仍拆成两条独立调用
        acc = StreamAcc()
        acc.feed({"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"name": "first_fn", "arguments": '{"k":1}'}}
        ]}}]})
        acc.feed({"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"name": "second_fn", "arguments": '{"k":2}'}}
        ]}, "finish_reason": "tool_calls"}]})
        r2 = acc.reply()
        self.assertEqual([(c["name"], c["args"]) for c in r2.tool_calls], [
            ("first_fn", {"k": 1}),
            ("second_fn", {"k": 2}),
        ])

    # ── B2: 由主模型在正常回复中区分插话、续接和新任务 ──────────────────────
    def test_b02_common_chinese_continuations_and_cross_ping_unfinished_resume(self):
        from loop.task_selection import TaskSelection
        paused = {
            "run_id": "run-1",
            "status": "paused",
            "taskInput": {"id": "task-alpha", "revision": 1, "messageStart": 0, "readBindings": {"repo": "v1"}},
            "effectiveRequirements": {"taskId": "task-alpha", "revision": 1,
                                      "entries": [{"kind": "goal", "text": "修复核心解析器"}]},
            "msgs": [
                {"role": "user", "content": "修复核心解析器"},
                {"role": "assistant", "content": "已读取 parser.py"},
            ],
        }
        for phrase in ("继续吧。", "接着做！", "重试一下", "继续刚才的任务", "继续之前的任务。"):
            with self.subTest(phrase=phrase):
                self.assertEqual(TI.classify(phrase, paused), "select")
                bound, eff = TaskSelection(paused).resolve("resume:1", "run-2", phrase)
                self.assertEqual(bound["id"], "task-alpha")
                self.assertEqual(eff["entries"], paused["effectiveRequirements"]["entries"])
                self.assertEqual(TI.message_start(paused, "select"), 2)

        self.assertEqual(TI.classify("还在吗", paused), "select")
        selection = TaskSelection(paused)
        ping_bound, ping_goal = selection.resolve("aside", "run-ping", "还在吗")
        self.assertNotEqual(ping_bound["id"], "task-alpha")
        ping_bound["messageStart"] = TI.message_start(paused, "select")
        ping_bound["readBindings"] = {"repo": "v1"}
        after_ping = {
            "run_id": "run-ping",
            "status": "success",
            "public_reply_persisted": True,
            "final": "在的，有什么可以帮你的？",
            "taskInput": ping_bound,
            "effectiveRequirements": ping_goal,
            "dialogueTasks": selection.directory,
            "msgs": [
                {"role": "user", "content": "修复核心解析器"},
                {"role": "assistant", "content": "已读取 parser.py"},
                {"role": "user", "content": "还在吗"},
                {"role": "assistant", "content": "在的，有什么可以帮你的？"},
            ],
        }
        # 插话保留独立的物理记录，原任务的有效目标和版本由再次选中的任务恢复。
        text = "你之前的任务没完成"
        self.assertEqual(TI.classify(text, after_ping), "select")
        f_bound, eff = TaskSelection(after_ping).resolve("amend:1", "run-3", text)
        self.assertEqual((f_bound["id"], f_bound["revision"]), ("task-alpha", 2))
        self.assertEqual(f_bound["resumedUnfinishedFrom"], "run-1")
        self.assertEqual(TI.message_start(after_ping, "select"), len(after_ping["msgs"]))
        self.assertEqual(eff["taskId"], "task-alpha")
        self.assertEqual(eff["entries"][0]["text"], "修复核心解析器")
        self.assertEqual(eff["entries"][-1]["text"], "你之前的任务没完成")

        for text, state in (("新任务：你之前的任务没完成可以先放着，帮我写新脚本", after_ping),
                            ("继续：新任务，重写 README", paused)):
            self.assertEqual(TI.classify(text, state), "select")
            fresh, material = TaskSelection(state).resolve("new", "run-new", text)
            self.assertEqual(fresh["id"], "run-new")
            self.assertEqual(material["entries"], [{"kind": "goal", "text": text}])

    # ── B3: 旧资料撤权后 end.why 不得泄漏到近期公开对话摘录 ───────────
    def test_b03_revoked_run_end_why_never_leaks_into_recent_dialogue(self):
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            rows = [
                {"seq": 1, "act": "user", "run_id": "r1", "text": "检查秘密配置"},
                {"seq": 2, "act": "ask_human", "run_id": "r1", "question": "要修改 SECRET_TOKEN_ALPHA 吗？"},
                {"seq": 3, "act": "end", "run_id": "r1", "status": "needs_human",
                 "why": "它在问你：要修改 SECRET_TOKEN_ALPHA 吗？"},
            ]
            (d / "events.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")
            cp = {"run_id": "r1", "status": "needs_human", "waitQuestion": "要修改 SECRET_TOKEN_ALPHA 吗？",
                  "taskInput": {"id": "r1", "readBindings": {"secret_res": "v1"}}}
            with patch("loop.projects.retained_run_reads", return_value={"secret_res": "v1"}):
                entries = TI.recent_public_dialogue(cp, d)
            # 撤权后只剩 other_res：问题与 end.why 均不可泄漏，仅保留用户原话与固定状态
            rendered = TI.render_recent_dialogue(entries, {"other_res": "v1"})
            self.assertIsNotNone(rendered)
            self.assertNotIn("SECRET_TOKEN_ALPHA", rendered)
            parsed = json.loads(rendered)["近期公开对话"]
            self.assertEqual(parsed[0]["用户"], "检查秘密配置")
            self.assertEqual(parsed[0]["状态"], "needs_human")
            self.assertNotIn("说明", parsed[0])
            self.assertNotIn("待答问题", parsed[0])

    # ── B4: 早绑定、晚绑定 32K 窗口与单轮显式 max_tokens 三阶段预算一致 ──
    def test_b04_budget_consistency_early_late_bind_and_per_request_override(self):
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            # 1. 早绑定 32K 窗口 + service_default (128K) -> 三阶段均为 8192
            s_early = Session(d / "early")
            s_early.executor_core = object()
            s_early.context_compaction_enabled = True
            s_early.context_model_limits = {}
            prov = OpenAICompatProvider(base_url="http://127.0.0.1:9/v1", api_key="k", model="qwen-32k", max_tokens=128000)
            prov.max_tokens_source = "service_default"
            CM.bind_capacity(s_early, prov, 32768)
            token = active_request.set((s_early, "executor"))
            try:
                body = prov._body([Msg("system", "sys"), Msg("user", "hello")], [])
                self.assertEqual(body["max_tokens"], 8192)
                wire = CM.prepare(prov, body)
                pol = HC.policy(s_early, prov, wire, 32768)
                self.assertEqual(wire["max_tokens"], 8192)
                self.assertEqual(wire.input_budget["reservedOutput"], 8192)
                self.assertEqual(pol["reservedOutput"], 8192)
                self.assertGreater(wire.input_budget["inputLimit"], 0)
            finally:
                active_request.reset(token)

            # 2. 晚绑定：构建 body 时还不知道窗口，prepare 内部 discover_model_window 发现 32K -> 同步收敛为 8192
            s_late = Session(d / "late")
            s_late.executor_core = object()
            s_late.context_compaction_enabled = True
            s_late.context_model_limits = {}
            token = active_request.set((s_late, "executor"))
            try:
                body_late = prov._body([Msg("system", "sys"), Msg("user", "hello")], [])
                self.assertEqual(body_late["max_tokens"], 128000)
                with patch.object(CM, "discover_model_window", return_value=32768):
                    wire_late = CM.prepare(prov, body_late)
                pol_late = HC.policy(s_late, prov, wire_late, 32768)
                self.assertEqual(wire_late["max_tokens"], 8192)
                self.assertEqual(wire_late.input_budget["reservedOutput"], 8192)
                self.assertEqual(pol_late["reservedOutput"], 8192)
                self.assertGreater(wire_late.input_budget["inputLimit"], 0)
            finally:
                active_request.reset(token)

            # 3. 已知 32K 窗口但单轮显式指定 max_tokens=24000 -> 三阶段全部按 24000 计算
            token = active_request.set((s_early, "executor"))
            try:
                body_override = prov._body([Msg("system", "sys"), Msg("user", "hello")], [], max_tokens=24000)
                self.assertEqual(body_override["max_tokens"], 24000)
                wire_override = CM.prepare(prov, body_override)
                pol_override = HC.policy(s_early, prov, wire_override, 32768)
                self.assertEqual(wire_override["max_tokens"], 24000)
                self.assertEqual(wire_override.input_budget["reservedOutput"], 24000)
                self.assertEqual(pol_override["reservedOutput"], 24000)
            finally:
                active_request.reset(token)

    # ── B5: 检查点取消/写盘失败绝不先删旧记录 + 256 个旧运行 latest 指针可轮转 ──
    def test_b05_checkpoint_cancel_write_fail_and_stale_pointers_rotation(self):
        from loop.provider import Interrupted

        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            sess = Session(d)
            sess.run_id = "a" * 32
            sess.context_compaction_enabled = True
            prov = OpenAICompatProvider(base_url="http://127.0.0.1:9/v1", api_key="k", model="m-test", max_tokens=100)
            CM.bind_capacity(sess, prov, 600)
            cp_dir = d / "context-checkpoints"
            cp_dir.mkdir(parents=True, exist_ok=True)
            for i in range(256):
                ident = f"{i:032x}"
                atomic_json(cp_dir / f"cp-{ident}.json", {"id": ident, "old": i})
                atomic_json(cp_dir / f"p-{i:024x}-latest.json", {"id": ident, "runId": f"{i:032x}"})
                os.utime(cp_dir / f"cp-{ident}.json", (1700000000 + i, 1700000000 + i))

            big_body = CM.RequestBody({
                "model": "m-test",
                "max_tokens": 100,
                "messages": [
                    {"role": "system", "content": "sys"},
                    {"role": "user", "content": "goal"},
                    {"role": "assistant", "content": "call1", "tool_calls": [
                        {"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
                    ]},
                    {"role": "tool", "tool_call_id": "c1", "content": "x" * 4000},
                    {"role": "assistant", "content": "call2", "tool_calls": [
                        {"id": "c2", "type": "function", "function": {"name": "read", "arguments": "{}"}}
                    ]},
                    {"role": "tool", "tool_call_id": "c2", "content": "y" * 200},
                    {"role": "user", "content": "continue"},
                ],
            }, {})
            evidence = {"kind": "api_context_limit", "inputTokens": 2300, "limit": 600}

            token = active_request.set((sess, "executor"))
            try:
                # 1. 进入检查点落盘锁后、发布前取消：绝不先删旧检查点，仍为 256 份
                stop_checks = []
                def stop_in_save_phase():
                    stop_checks.append(1)
                    return len(stop_checks) >= 2
                with self.assertRaises(Interrupted):
                    CM.prepare(prov, big_body, limit_evidence=evidence, should_stop=stop_in_save_phase)
                self.assertGreaterEqual(len(stop_checks), 2)
                self.assertEqual(len(list(cp_dir.glob("cp-*.json"))), 256)
                self.assertTrue((cp_dir / f"cp-{0:032x}.json").exists())

                # 2. 保存新检查点时磁盘写失败：绝不先删旧检查点，仍为 256 份
                real_atomic = CM.atomic_json
                def fail_new_cp(path, obj):
                    if Path(path).name.startswith("cp-"):
                        raise OSError("disk full")
                    return real_atomic(path, obj)
                with patch.object(CM, "atomic_json", side_effect=fail_new_cp):
                    with self.assertRaises(CM.ContextBlocked):
                        CM.prepare(prov, big_body, limit_evidence=evidence)
                self.assertEqual(len(list(cp_dir.glob("cp-*.json"))), 256)
                self.assertTrue((cp_dir / f"cp-{0:032x}.json").exists())

                # 3. 256 份全部带旧运行 latest 指针时，第 257 次正常运行可成功提交并轮转淘汰最旧项
                prepared = CM.prepare(prov, big_body, limit_evidence=evidence)
                self.assertIsNotNone(prepared)
                self.assertEqual(len(list(cp_dir.glob("cp-*.json"))), 256)
                self.assertFalse((cp_dir / f"cp-{0:032x}.json").exists())
                self.assertFalse((cp_dir / f"p-{0:024x}-latest.json").exists())
            finally:
                active_request.reset(token)

    # ── B6: 零改动答复服从实际 unchanged 回执 ──────────────────────────
    def test_b06_zero_diff_unchanged_reconciles_false_writeback_claim(self):
        rows = [{"resourceId": "r1", "state": "unchanged", "paths": ["calc.py"]}]
        seen = []
        class StubProv:
            model = "stub"
            def chat(self, messages, tools, should_stop=None):
                seen.append(messages)
                return Reply(text="说明：两次编辑互相抵消，原文件 calc.py 保持不变。")
        text, sent = PD.close_answer(
            StubProv(), "修 calc.py", "已把 calc.py 修成相加，并写回项目目录。",
            rows, '[project-writeback]\n{"state":"unchanged"}',
            can_request=True, stop=lambda: False, review=None, record=lambda *a, **k: None, turn=1,
        )
        self.assertEqual(sent, 1)
        self.assertEqual(len(seen), 1)
        self.assertIn("unchanged", seen[0][0].content)
        self.assertIn("保持不变", text)
        self.assertNotIn("并写回项目目录", text)

    # ── B7: 记忆冲突拒收否定/犹豫/疑问，只认明确选定 ───────────────────
    def test_b07_memory_conflict_rejects_negation_and_hesitation(self):
        nodes = [
            {"id": "n1", "title": "使用 pnpm 管理依赖"},
            {"id": "n2", "title": "使用 npm 管理依赖"},
        ]
        for rejected in (
            "我不想使用 pnpm 管理依赖。",
            "1. 我还没决定",
            "暂不使用 pnpm，先看看",
            "don't use pnpm",
            "使用 pnpm 管理依赖好吗？",
            "1. 我有两个问题想问",
        ):
            with self.subTest(rejected=rejected):
                self.assertEqual(ML._match_conflict_choice(nodes, rejected), [])
        for accepted, expected in (
            ("使用 pnpm 管理依赖", ["n1"]),
            ("使用 pnpm 管理依赖，顺便跑测试", ["n1"]),
            ("1", ["n1"]),
            ("选 1，顺便跑测试", ["n1"]),
            ("1. 使用 pnpm 管理依赖", ["n1"]),
            ("前者，继续改代码", ["n1"]),
            ("选后者", ["n2"]),
        ):
            with self.subTest(accepted=accepted):
                self.assertEqual(ML._match_conflict_choice(nodes, accepted), expected)

    # ── B8: 项目记忆向同一项目升格快速明确报错，绝不自锁 10 秒 ─────────
    def test_b08_same_scope_project_promotion_fails_fast_without_lock_deadlock(self):
        node = {
            "id": "fact-proj-1",
            "scope": "project",
            "version": 1,
            "title": "项目约定",
            "body": "使用 ruff",
            "layer": ["规范"],
            "weight": 5,
            "priority": 1,
            "sources": [],
            "evidence": [],
        }
        class FakeStore:
            def load(self):
                return {"revision": 3, "nodes": {"fact-proj-1": node}}
        with patch("loop.memory_learning.M.projects.conversation", return_value={"projectId": "p1", "resourceIds": []}), \
                patch("loop.memory_learning.M.permitted", return_value=True):
            with self.assertRaises(W.Problem) as ctx:
                ML.propose("s1", FakeStore(), 3, "human",
                           {"id": "fact-proj-1", "targetScope": "project", "userRequested": True})
            self.assertIn("项目", ctx.exception.message)

    # ── B9: 普通隔离只读检查仍严格执行项目 commands.deny / commands.only / 错误配置 ──
    def test_b09_isolated_check_still_enforces_project_policy_deny_only_and_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".harness").mkdir()
            (root / ".harness" / "policy.json").write_text(
                json.dumps({"commands": {"deny": ["python -V"]}}), encoding="utf-8"
            )
            pol = POLICY.Policy("workspace", root=root)
            ok_deny, why_deny = pol.check("run_check", {"cmd": ["python", "-V"]}, kind="exec", skip_danger=True)
            self.assertFalse(ok_deny)
            self.assertIn("commands.deny", why_deny)
            # 无害测试带敏感词（如 test_delete）在只读隔离副本 skip_danger=True 下放行
            ok_safe, _ = pol.check("run_check", {"cmd": ["pytest", "-k", "test_delete"]}, kind="exec", skip_danger=True)
            self.assertTrue(ok_safe)
            # commands.only 依然强制生效
            (root / ".harness" / "policy.json").write_text(
                json.dumps({"commands": {"only": ["pytest"]}}), encoding="utf-8"
            )
            pol_only = POLICY.Policy("workspace", root=root)
            ok_only, why_only = pol_only.check("run_check", {"cmd": ["python", "-V"]}, kind="exec", skip_danger=True)
            self.assertFalse(ok_only)
            self.assertIn("commands.only", why_only)
            # 无效 JSON 配置依然拒绝
            (root / ".harness" / "policy.json").write_text("{broken json", encoding="utf-8")
            pol_bad = POLICY.Policy("workspace", root=root)
            ok_bad, _ = pol_bad.check("run_check", {"cmd": ["pytest"]}, kind="exec", skip_danger=True)
            self.assertFalse(ok_bad)

    # ── B10: Git 子目录继承受保护主分支判断，并支持直接启动普通隔离检查 ──
    def test_b10_git_subdirectory_inherits_protected_branch_and_allows_isolated_check(self):
        git_bin = os.environ.get("HARNESS_GIT") or shutil.which("git")
        if not git_bin:
            self.skipTest("Git binary unavailable")
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / "repo"
            sub = repo / "sub"
            sub.mkdir(parents=True)
            (sub / "app.py").write_text("x = 1\n", encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")}
            def git(*args):
                subprocess.run(
                    [git_bin, "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.invalid",
                     "-c", "commit.gpgsign=false", *args],
                    env=env, check=True, capture_output=True,
                )
            git("init", "-q", "-b", "main")
            git("add", ".")
            git("commit", "-qm", "init")
            # 1. file_workspace_state 在子目录上必须识别外层仓库的 main 保护分支
            st = W.file_workspace_state({"path": str(sub)})
            self.assertTrue(st["available"])
            self.assertEqual(st["branch"], "main")
            self.assertTrue(st["protected"])
            # 2. check_source_state 在子目录上不再抛 repository_root_required，而是返回受限目录快照
            cstate = W.check_source_state({"path": str(sub)})
            self.assertTrue(cstate["folderObservation"])
            self.assertTrue(str(cstate["revision"]).startswith("folder:"))

    # ── B11: mock 的小写 status: error 不能遮盖后续真实 result: FAILURE ──
    def test_b11_weak_mock_status_error_does_not_mask_later_real_result_failure(self):
        lines_with_real_fail = [
            (1, 0, "status: error"),
            (2, 14, "2 passed in 0.1s"),
            (3, 32, "result: FAILURE"),
        ]
        with patch.object(C, "_check_log_lines", return_value=iter(lines_with_real_fail)):
            diag = C.check_diagnostics({"process": {"id": "p1", "argv": ["pytest"]}})
        self.assertEqual(diag["testReport"]["state"], "failed")
        self.assertEqual(diag["outputFailure"]["text"], "result: FAILURE")

        lines_mock_only = [
            (1, 0, "status: error"),
            (2, 14, "2 passed in 0.1s"),
        ]
        with patch.object(C, "_check_log_lines", return_value=iter(lines_mock_only)):
            diag_ok = C.check_diagnostics({"process": {"id": "p2", "argv": ["pytest"]}})
        self.assertEqual(diag_ok["testReport"]["state"], "passed")
        self.assertNotIn("outputFailure", diag_ok)

    # ── B12: 1.0.0 旧版摘要升级兼容 + 权限缩小仍拒绝 ────────────────────
    def test_b12_legacy_1_0_0_summary_upgrade_and_permission_shrink_rejection(self):
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder) / "sess-1"
            d.mkdir(parents=True)
            cp_dir = d / "context-checkpoints"
            cp_dir.mkdir()
            sess = Session(d)
            sess.task_input = {"id": "task-1"}
            old_resources = [{"id": "r1", "path": "/repo", "permission": "read", "write": False, "execute": False}]
            sess.context_scope = {"projectId": "p1", "plugins": [], "resources": old_resources}
            legacy_grants = [("r1", "/repo", "read", False, False)]
            legacy_scope = CM.fingerprint(["task-1", legacy_grants])
            legacy_history = CM.fingerprint([d.name, "p1", legacy_grants, []])
            cp_id = "a" * 32
            summary_row = {
                "scope": legacy_scope,
                "historyScope": legacy_history,
                "summaryFormat": HC.FORMAT,
                "checkpointId": cp_id,
                "archive": [{"id": "g1"}],
                "sourceCount": 2,
            }
            record = {
                "id": cp_id,
                "role": "executor",
                "runId": "run-old",
                "workSummary": summary_row,
                "resourceScope": {"projectId": "p1", "plugins": [], "resources": old_resources},
            }
            record["recordVersion"] = CM.fingerprint(record)
            atomic_json(cp_dir / f"cp-{cp_id}.json", record)
            atomic_json(CV.summary_path(sess), summary_row)

            # 1. 升级后权限不变 -> 直接命中 legacy_scope
            with patch("loop.projects.scope", return_value={"projectId": "p1", "resources": old_resources}):
                self.assertEqual(CV._state(sess)["checkpointId"], cp_id)
                _, h_scope, grants = CV._scopes(sess)
                self.assertTrue(CV._same_history_scope(sess, summary_row, h_scope, grants))

            # 2. 升级后放宽 write/execute（可读集未缩） -> 通过不可变检查点核验继续沿用
            widened = [{"id": "r1", "path": "/repo", "permission": "read", "write": True, "execute": True}]
            with patch("loop.projects.scope", return_value={"projectId": "p1", "resources": widened}):
                self.assertEqual(CV._state(sess)["checkpointId"], cp_id)
                _, h_scope, grants = CV._scopes(sess)
                self.assertTrue(CV._same_history_scope(sess, summary_row, h_scope, grants))

            # 3. 权限缩小（撤销 read） -> 必须立即拒绝
            revoked = [{"id": "r1", "path": "/repo", "permission": "none", "write": False, "execute": False}]
            with patch("loop.projects.scope", return_value={"projectId": "p1", "resources": revoked}):
                self.assertEqual(CV._state(sess), {})
                _, h_scope, grants = CV._scopes(sess)
                self.assertFalse(CV._same_history_scope(sess, summary_row, h_scope, grants))

    # ── B13 + G1: 长文截断续写保留前后两段，含两次触顶与暂存改动(hold_text) ──
    def test_b13_and_g01_length_continuation_preserves_both_parts_and_works_with_hold_text(self):
        part1 = "PART1:" + ("这是一段很长的核心排查分析结论。" * 10)
        self.assertGreaterEqual(len(part1), 120)

        def run_case(replies, *, staged_changes=False):
            with tempfile.TemporaryDirectory() as folder:
                d = Path(folder)
                sess = Session(d)
                events = []
                sess.on_event = events.append
                it = iter(replies)
                class FakeProv:
                    model = "stub"
                    def chat_stream(self, msgs, tools, on_delta=None, should_stop=None):
                        return next(it)
                    chat = chat_stream
                reg = Registry()
                fake_core = SimpleNamespace(
                    root=d,
                    session=sess,
                    task={"id": "t-b13"},
                    state={},
                    _persisted_runtime_facts=None,
                    feedback=lambda *a, **k: None,
                    awaited_background=lambda *a, **k: (False, False),
                    observe=lambda *a, **k: None,
                    finish=lambda *a, **k: None,
                )
                with patch.object(PTV, "pending_changes", return_value=staged_changes), \
                        patch.object(PTV, "resume", return_value=[]), \
                        patch.object(PTV, "settle", return_value=[]), \
                        patch("loop.projects.scope", return_value={"projectId": "p1", "resources": []}), \
                        patch("loop.completion_review.CompletionReview.enabled", return_value=None):
                    res = LOOP.run(
                        "分析长报告", FakeProv(), reg, lambda *_: {"ok": True},
                        session=sess, max_turns=5, executor_only=True,
                        execution_core=fake_core if staged_changes else None,
                    )
                saved = sess.load()
                return res, events, saved

        # 1. 一次截断 + 续写完成：final、say 事件与会话落盘都保留 PART1 + REST.
        res1, ev1, saved1 = run_case([
            Reply(text=part1, finish_reason="length"),
            Reply(text="REST.", finish_reason="stop"),
        ])
        self.assertEqual(res1["status"], "success")
        self.assertIn(part1, res1["final"])
        self.assertIn("REST.", res1["final"])
        say_ev = [e for e in ev1 if e.get("act") == "say"]
        self.assertTrue(say_ev and part1 in say_ev[-1]["text"] and "REST." in say_ev[-1]["text"])
        self.assertIn(part1, saved1["msgs"][-1]["content"])
        self.assertIn("REST.", saved1["msgs"][-1]["content"])

        # 2. 两次触顶：保留 PART1 + PART2.
        res2, ev2, _ = run_case([
            Reply(text=part1, finish_reason="length"),
            Reply(text="PART2.", finish_reason="length"),
        ])
        self.assertEqual(res2["status"], "budget")
        self.assertIn(part1, res2["final"])
        self.assertIn("PART2.", res2["final"])

        # 3. G1：沙箱已有暂存改动（hold_text=True）时同样触发自动续写并保留完整两段正文
        res3, ev3, saved3 = run_case([
            Reply(text=part1, finish_reason="length"),
            Reply(text="STAGED_REST.", finish_reason="stop"),
        ], staged_changes=True)
        self.assertEqual(res3["status"], "success")
        self.assertTrue(any(e.get("act") == "model_output_continued" for e in ev3))
        self.assertIn(part1, res3["final"])
        self.assertIn("STAGED_REST.", res3["final"])
        self.assertIn(part1, saved3["msgs"][-1]["content"])
        self.assertIn("STAGED_REST.", saved3["msgs"][-1]["content"])

    # ── B14: 连续插话保步边界且不被子进程迟到初始化擦除 ───────────────
    def test_b14_consecutive_steers_preserve_after_turn_and_survive_late_child_startup(self):
        run_task_mod = _load_run_task_module()
        spec = importlib.util.spec_from_file_location(
            "server_cli_under_test",
            str(Path(__file__).resolve().parents[1] / "bin" / "server.py"),
        )
        server_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server_mod)
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            sess = Session(d)
            sess.run_id = "run-steer-1"
            # 1. 宿主发给当前进程/轮次的步边界停止信号，子进程稍晚初始化时绝不能擦掉
            CTRL.request_stop(
                d, why="用户追加了新的插话", after_turn=True, interrupt_model=False,
                target_pid=os.getpid(), target_run_id=sess.run_id,
            )
            _, watch = run_task_mod._prepare_cli_stop_watch(sess, None)
            self.assertTrue(CTRL.path(d).exists())
            self.assertTrue(watch.after_turn())
            self.assertFalse(watch.immediate())

            # 2. 旧死进程遗留的无关停止信号仍会被正常清掉
            CTRL.request_stop(d, why="旧轮次遗留", after_turn=False, target_pid=99999999, target_run_id="run-old")
            _, watch2 = run_task_mod._prepare_cli_stop_watch(sess, None)
            self.assertFalse(CTRL.path(d).exists())
            self.assertFalse(watch2())

            # 3. 连续两条 Steer 排队：第一条派发后，_run_pending 对第二条 Steer 仍按 after_turn=True 补发步边界停止并绑定新 PID/run_id
            d2 = Path(folder) / "sess-two-steers"
            d2.mkdir()
            req1 = {"text": "第一条调整", "after_turn": True, "interrupt_model": False}
            req2 = {"text": "第二条调整", "after_turn": True, "interrupt_model": False}
            self.assertTrue(server_mod._save_pending(d2, "interrupt", req1, append=True))
            self.assertTrue(server_mod._save_pending(d2, "interrupt", req2, append=True))
            fake_proc = SimpleNamespace(pid=424242, poll=lambda: None)
            queued_next = []
            with patch.object(server_mod, "_active_proc", side_effect=[None, fake_proc]), \
                    patch.object(server_mod, "_dispatch_pending", return_value=(200, {"ok": True})), \
                    patch.object(server_mod.RT, "read", return_value={"run_id": "run-steer-2"}), \
                    patch.object(server_mod, "_queue_after", side_effect=lambda *a, **k: queued_next.append(a[1])):
                server_mod._run_pending(d2)
            ctrl_data = json.loads(CTRL.path(d2).read_text(encoding="utf-8"))
            self.assertTrue(ctrl_data.get("after_turn"), "第二条 Steer 绝不能退化为立即急停")
            self.assertFalse(ctrl_data.get("interrupt_model"))
            self.assertEqual(ctrl_data.get("target_pid"), 424242)
            self.assertEqual(ctrl_data.get("target_run_id"), "run-steer-2")
            self.assertEqual(queued_next, [fake_proc])

    # ── B15: 外部安全模型审批前被拒的载荷不扣额度且不留 reviewing 行 ────
    def test_b15_rejected_external_security_payload_consumes_zero_quota_and_leaves_no_reviewing_row(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(W.P, "data_root", return_value=Path(folder)):
                PERMS.change_preset({"mode": "auto", "expectedRevision": PERMS.profile("s1")["revision"]}, "s1")
                PERMS.freeze("run-b15", "s1")
                huge_action = {"tool": "run_project_shell", "argv": ["echo", "A" * 70000]}
                token = set_call({"runId": "run-b15", "sessionId": "s1", "actionId": "act-b15"})
                try:
                    with patch.dict(os.environ, HARNESS_AUTO_LLM_REVIEW="1"), \
                            patch.object(PERMS, "_review", side_effect=AssertionError("不得外发外部审批模型")):
                        with self.assertRaises(W.Problem) as ctx:
                            PERMS.authorize(huge_action)
                finally:
                    reset_call(token)
                self.assertEqual(ctx.exception.code, "security_payload")
                with PERMS.database() as db:
                    run_state = json.loads(db.execute("SELECT data FROM runs WHERE id=?", ("run-b15",)).fetchone()[0])
                    req_rows = db.execute("SELECT id, data FROM requests WHERE run=?", ("run-b15",)).fetchall()
                self.assertEqual(run_state["reviews"], 0, "未外发动作绝不能消耗审批额度")
                self.assertEqual(req_rows, [], "未外发动作绝不能留下 reviewing 行")

    # ── B16 + G2: 大指令走授权读取+草稿、shell 带 resource_id+cwd、委派升权 ──
    def test_b16_and_g02_large_instructions_and_shell_cwd_and_worker_upgrade(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "repo"
            sub = root / "packages" / "web"
            sub.mkdir(parents=True)
            big_text = "ROOT_RULE_HEAD\n" + ("R" * (WI.MAX_BYTES + 4096))
            (root / "AGENTS.md").write_text(big_text, encoding="utf-8")
            (sub / "AGENTS.md").write_text("WEB_SUBDIR_RULE", encoding="utf-8")
            sess_dir = Path(folder) / "sess-b16"
            sess_dir.mkdir()
            sess = Session(sess_dir)
            resource = {"id": "r1", "path": str(root), "permission": "read", "kind": "code", "name": "Repo"}

            # 1. B16：当 projects.read_resource 返回 resource_denied 时，>64 KiB 的 AGENTS.md 同样被拒绝，绝不绕过直读磁盘
            body_root = CM.RequestBody({"messages": [{"role": "user", "content": "hi"}]}, {})
            with patch("loop.projects.scope", return_value={"resources": [resource]}), \
                    patch("loop.projects.read_resource", side_effect=W.Problem("resource_denied", "无权读取", 403)):
                cur_denied, _ = WI.observe(sess, body_root)
            self.assertEqual(cur_denied, {})

            # 2. B16：通过真实 projects.read_resource(..., max_bytes=MAX_BYTES) 截断并如实回执 clipped=True
            def fake_real_read(sid, rid, rel, *, max_bytes=None):
                raw = (root / rel).read_bytes()
                if max_bytes is not None:
                    return {"text": raw[:max_bytes].decode("utf-8", "ignore"), "clipped": len(raw) > max_bytes}
                return {"text": raw.decode("utf-8")}

            with patch("loop.projects.scope", return_value={"resources": [resource]}), \
                    patch("loop.projects.read_resource", side_effect=fake_real_read):
                cur_big, _ = WI.observe(sess, body_root)
            big_paths = {row["path"]: row for row in cur_big.values()}
            self.assertIn("AGENTS.md", big_paths)
            self.assertTrue(big_paths["AGENTS.md"]["clipped"])

            # G2a：run_project_shell 同时带 resource_id 与子目录 cwd="packages/web" 时，必须发现子目录指令
            (root / "AGENTS.md").write_text("ROOT_RULE_SHORT", encoding="utf-8")
            body_shell = CM.RequestBody({"messages": [
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "tc1", "type": "function", "function": {
                        "name": "run_project_shell",
                        "arguments": json.dumps({"resource_id": "r1", "cwd": "packages/web", "argv": ["pwd"]}),
                    }}
                ]},
                {"role": "tool", "tool_call_id": "tc1", "content": json.dumps({"ok": True})},
            ]}, {})
            with patch("loop.projects.scope", return_value={"resources": [resource]}), \
                    patch("loop.projects.read_resource", side_effect=fake_real_read):
                cur_ok, _ = WI.observe(sess, body_shell)
            paths_found = {row["path"]: row for row in cur_ok.values()}
            self.assertIn("AGENTS.md", paths_found)
            self.assertIn("packages/web/AGENTS.md", paths_found)
            self.assertEqual(paths_found["packages/web/AGENTS.md"]["text"], "WEB_SUBDIR_RULE")

            # 3. B16 真实 projects.read_resource + staged draft：超 64 KiB 大指令若在暂存草稿里更新，读到的是新草稿而非旧磁盘
            class FakeStaged:
                def guard(self):
                    pass
                def normalize(self, rel):
                    return rel
                def existing(self, rel):
                    from contextlib import nullcontext
                    return nullcontext((root / rel, None))
                def read(self, rel, offset, size):
                    return ("STAGED_UPDATED_RULE\n" + "S" * (WI.MAX_BYTES + 2048)).encode("utf-8")[offset:offset + size]

            with patch("loop.projects._read_scope", return_value=({"projectId": "p1"}, None, resource, root)), \
                    patch("loop.project_task_view.lookup", return_value=FakeStaged()), \
                    patch("loop.project_activity.watch", return_value=None):
                staged_res = PROJ.read_resource(sess_dir.name, "r1", "AGENTS.md", max_bytes=WI.MAX_BYTES)
            self.assertTrue(staged_res["clipped"])
            self.assertTrue(staged_res["text"].startswith("STAGED_UPDATED_RULE"))

            # 4. G2b：跨父轮次委派在 ask -> full 权限升档后，手动校验 _source(strict_permission=False) 放行，
            #    自动唤醒 _source(strict_permission=True) 与权限降级仍拒绝。
            parent_dir = Path(folder) / "parent-sess"
            (parent_dir / "execution-runs").mkdir(parents=True)
            row = {
                "id": "sub-1",
                "parentRunId": "pr-1",
                "parentPid": os.getpid(),
                "parentIdentity": "id-1",
                "rootBudget": str(parent_dir / "execution-runs" / "pr-1.json"),
                "projectId": "p1",
                "resources": [],
                "worker": {
                    "lifetime": "manual",
                    "permissionRevision": 1,
                    "permissionMode": "ask",
                    "permissionSandboxDraft": False,
                },
            }
            with patch("loop.worker_plugins.check_grant", return_value=None), \
                    patch.object(W.RT, "read", return_value={"run_id": "pr-1", "pid": os.getpid(), "identity": "id-1"}), \
                    patch.object(W.RT, "identity", return_value="id-1"), \
                    patch.object(W.RT, "status", return_value={"active": True}), \
                    patch("loop.projects.scope", return_value={"projectId": "p1", "resources": []}), \
                    patch("loop.permissions.profile", return_value={"revision": 2, "mode": "full", "sandboxDraft": False}):
                SUB._source("parent-sess", row, strict_permission=False)
                with self.assertRaises(W.Problem) as strict_err:
                    SUB._source("parent-sess", row, strict_permission=True)
                self.assertEqual(strict_err.exception.code, "permission_changed")

    # ── G3: 代码围栏内的字面 <harness-review-notes> 保持实时流式输出 ────
    def test_g03_public_stream_streams_fenced_review_notes_live_and_hides_unfenced(self):
        emitted = []
        stream = RN.PublicStream(lambda kind, text: emitted.append((kind, text)))
        fenced = (
            "示例如下：\n"
            "```xml\n"
            "<harness-review-notes>[{\"text\":\"示例\",\"actions\":[\"a1\"]}]</harness-review-notes>\n"
            "```\n"
            "正文继续输出。\n"
        )
        # 故意按 5 字符极小分片喂入，验证跨分片围栏状态依然准确
        for i in range(0, len(fenced), 5):
            stream.add("text", fenced[i:i + 5])
        live_so_far = "".join(t for k, t in emitted if k == "text")
        self.assertIn("<harness-review-notes>", live_so_far)
        self.assertIn("正文继续输出。", live_so_far)

        # 围栏外真正的尾部私有审查标记仍被拦截，不泄露到实时流
        trailer = '<harness-review-notes>[{"text":"真实私有摘要","actions":["act1"]}]</harness-review-notes>'
        for i in range(0, len(trailer), 7):
            stream.add("text", trailer[i:i + 7])
        stream.flush()
        full_emitted = "".join(t for k, t in emitted if k == "text")
        self.assertNotIn("真实私有摘要", full_emitted)
        self.assertIn("正文继续输出。", full_emitted)


if __name__ == "__main__":
    unittest.main()
