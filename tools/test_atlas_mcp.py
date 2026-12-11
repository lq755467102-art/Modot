"""Offline MCP App checks including real Atlas stdio subprocesses and worktree flows."""

import json
import os
from pathlib import Path
from queue import Empty, Queue
from shutil import which
import subprocess
import sys
import tempfile
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "atlas-core"), str(ROOT / "atlas-mcp")]

from atlas_core.engine import AtlasEngine, ScanLimits
from atlas_mcp.antigravity_hook import bind, handle_event
from atlas_mcp.app import AtlasApp, GRAPH_URI, PICKER_URI
from atlas_mcp.codex_catalog import CodexCatalog
from atlas_mcp.protocol import Protocol
from atlas_mcp.session import AtlasSessions


class _Peer:
    def __init__(
        self, project, cache, stderr, app_mode="codex", *, cwd=ROOT, git=None,
        skip_untracked_under=None, respect_git_ignore_for=None, max_file_bytes=4096,
    ):
        self._replies = Queue()
        self._id = 0
        self._stderr = stderr
        self._process = subprocess.Popen(
            [
                sys.executable, "-X", "utf8", "-B", str(ROOT / "atlas-mcp" / "run_atlas.py"),
                *(["--project", str(project)] if project else ["--session-project"]),
                "--cache", str(cache),
                "--max-files", "24", "--max-file-bytes", str(max_file_bytes),
                "--mcp-app", app_mode,
                *(["--git", git] if git else []),
                *(["--skip-untracked-under", str(skip_untracked_under)] if skip_untracked_under else []),
                *(["--respect-git-ignore-for", str(respect_git_ignore_for)] if respect_git_ignore_for else []),
            ],
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
        )
        self._reader = Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        with self._process.stdout as pipe:
            for line in pipe:
                self._replies.put(line)
        self._replies.put(None)

    def close(self):
        self._process.stdin.close()
        try:
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(timeout=10)
        self._reader.join(timeout=2)

    def raw(self, raw):
        try:
            self._process.stdin.write(raw + b"\n")
            self._process.stdin.flush()
            reply = self._replies.get(timeout=15)
        except (BrokenPipeError, Empty):
            reply = None
        if reply is None:
            self._stderr.seek(0)
            detail = self._stderr.read().decode("utf-8", errors="replace")
            raise AssertionError(f"Atlas did not reply on stdio: {detail}")
        return json.loads(reply)

    def request(self, method, params=None):
        self._id += 1
        return self.raw(json.dumps({
            "jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {},
        }).encode("utf-8"))


class _SectionReaderMixin:
    def page_request(self, client, meta, section, offset=0, **extra):
        return client.request("tools/call", {"name": "atlas_read_graph_page", "arguments": {
            "runId": meta["runId"], "revision": meta["revision"],
            "section": section, "offset": offset, **extra,
        }})

    def read_section(self, client, meta, section, **extra):
        offset, chunks = 0, []
        while offset is not None:
            reply = self.page_request(client, meta, section, offset, **extra)
            self.assertIn("result", reply, reply)
            result = reply["result"]
            self.assertFalse(result["isError"], result.get("content"))
            wire_bytes = len(json.dumps(reply, ensure_ascii=True, separators=(",", ":"))) + 1
            self.assertLess(wire_bytes, 16 * 1024 * 1024)
            page = result["structuredContent"]
            for key, value in {"runId": meta["runId"], "revision": meta["revision"],
                               "section": section, "offset": offset, **extra}.items():
                self.assertEqual(value, page[key])
            chunks.append(page["chunk"])
            offset = page["nextOffset"]
        return json.loads("".join(chunks)), len(chunks)


class FixedProjectMcpAppTests(unittest.TestCase, _SectionReaderMixin):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-mcp-fixed-")))
        self.root = tmp / "project"
        self.root.mkdir()
        (self.root / "app.py").write_text(
            '"""Application entrypoint."""\nfrom helper import read_order\ndef review():\n    return read_order()\n',
            encoding="utf-8",
        )
        (self.root / "helper.py").write_text("def read_order():\n    return 7\n", encoding="utf-8")
        (self.root / ".env").write_text("SECRET=must-not-leak\n", encoding="utf-8")

    def test_fixed_project_opens_annotates_reads_pages_and_rejects_malformed_json(self):
        for host in ("antigravity", "codex"):
            with self.subTest(host=host), tempfile.TemporaryFile() as diagnostics:
                peer = _Peer(self.root, self.root.parent / f"cache-{host}", diagnostics, host)
                try:
                    hello = peer.request("initialize", {
                        "protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "atlas-check", "version": "1"},
                    })["result"]
                    self.assertIn("resources", hello["capabilities"])

                    self.assertEqual(-32700, peer.raw(b"{invalid")["error"]["code"])
                    self.assertEqual(-32700, peer.raw(b'{"jsonrpc":"2.0","method":"ping","id":1,"id":2}')["error"]["code"])

                    tools = {row["name"]: row for row in peer.request("tools/list")["result"]["tools"]}
                    self.assertIn("atlas_show_graph", tools)
                    self.assertIn("atlas_annotate", tools)
                    self.assertIn("atlas_record_turn", tools)
                    self.assertIn("atlas_select_scope", tools)
                    self.assertNotIn("atlas_scan_delta", tools)
                    self.assertNotIn("atlas_open_view", tools)
                    self.assertEqual(["app"], tools["atlas_read_graph_page"]["_meta"]["ui"]["visibility"])
                    self.assertEqual(["app"], tools["atlas_select_scope"]["_meta"]["ui"]["visibility"])
                    self.assertNotIn("_meta", tools["atlas_annotate"])
                    self.assertNotIn("_meta", tools["atlas_record_turn"])

                    opening = "atlas_show_graph" if host == "antigravity" else "atlas_home"
                    if host == "antigravity":
                        ep_types = [ep["type"] for ep in tools["atlas_show_graph"]["_meta"]["com.google.antigravity/ui"]["entrypoints"]]
                        self.assertEqual(["aux_pane", "global"], ep_types)
                    uri = tools[opening]["_meta"]["ui"]["resourceUri"]
                    self.assertEqual(GRAPH_URI, uri)
                    content = peer.request("resources/read", {"uri": uri})["result"]["contents"][0]
                    self.assertEqual("text/html;profile=mcp-app", content["mimeType"])
                    self.assertIn("mountAtlasViewer", content["text"])
                    self.assertIn("mountAtlasMcpApp", content["text"])
                    self.assertEqual(-32602, peer.request("resources/read", {"uri": "ui://modot-atlas/unknown.html"})["error"]["code"])

                    def call(name, arguments):
                        res = peer.request("tools/call", {"name": name, "arguments": arguments})["result"]
                        self.assertFalse(res["isError"], res)
                        return res["structuredContent"]

                    opened = call(opening, {})
                    meta = call("atlas_read_graph", {"runId": opened["runId"]})
                    overview, _ = self.read_section(peer, meta, "overview")
                    files = {row["path"]: row for row in overview["files"]}
                    self.assertNotIn(".env", files)
                    self.assertEqual("Application entrypoint.", files["app.py"]["summary"])
                    self.assertEqual("doc", files["app.py"]["annotationSource"])

                    # AI annotation updates overview immediately on next read.
                    annotated = call("atlas_annotate", {
                        "runId": opened["runId"],
                        "annotations": [{"targetType": "file", "target": "helper.py", "summary": "订单读取辅助函数"}],
                    })
                    self.assertEqual(1, annotated["updated"])
                    meta2 = call("atlas_read_graph", {"runId": opened["runId"]})
                    self.assertNotEqual(meta["revision"], meta2["revision"])
                    overview2, _ = self.read_section(peer, meta2, "overview")
                    helper_row = next(row for row in overview2["files"] if row["path"] == "helper.py")
                    self.assertEqual(("订单读取辅助函数", "ai", False),
                                     (helper_row["summary"], helper_row["annotationSource"], helper_row["stale"]))

                    # Record an Agent turn, verify timeline & symbolDiff pages, and scope switch!
                    (self.root / "helper.py").write_text("def read_order():\n    return 99\n", encoding="utf-8")
                    recorded = call("atlas_record_turn", {
                        "runId": opened["runId"],
                        "title": "订单返回码调整为 99",
                        "kind": "behavior",
                        "topicTitle": "订单逻辑迭代",
                        "beforeAfter": {"before": "返回 7", "after": "返回 99"},
                        "flows": [{
                            "title": "订单读取主链路",
                            "steps": [
                                {"path": "app.py", "symbolId": "app.py#review", "label": "审单入口"},
                                {"path": "helper.py", "symbolId": "helper.py#read_order", "label": "返回新订单码", "changeNote": "7 -> 99"},
                            ],
                        }],
                    })
                    self.assertEqual(1, recorded["seq"])
                    meta3 = call("atlas_read_graph", {"runId": opened["runId"]})
                    tl, _ = self.read_section(peer, meta3, "timeline")
                    self.assertEqual(1, len(tl["batches"]))
                    sdiff, _ = self.read_section(peer, meta3, "symbolDiff", symbolId="helper.py#read_order")
                    self.assertIn("+    return 99", sdiff["text"])
                    switched = call("atlas_select_scope", {"runId": opened["runId"], "scope": "working"})
                    self.assertEqual("working", switched["activeScope"])

                    symbols, _ = self.read_section(peer, meta2, "symbols") if False else self.read_section(peer, call("atlas_read_graph", {"runId": opened["runId"]}), "symbols")
                    self.assertIn("helper.py#read_order", {row["id"] for row in symbols["nodes"]})
                    meta_now = call("atlas_read_graph", {"runId": opened["runId"]})
                    source, _ = self.read_section(peer, meta_now, "source", symbolId="helper.py#read_order")
                    self.assertEqual("helper.py", source["path"])
                    self.assertIn("return 99", source["text"])
                    self.assertTrue(self.page_request(peer, meta_now, "source", symbolId="../outside")["result"]["isError"])
                finally:
                    peer.close()


class WorktreeMcpAppTests(unittest.TestCase, _SectionReaderMixin):
    @unittest.skipUnless(os.environ.get("HARNESS_GIT") or which("git"), "requires local Git")
    def test_shared_graph_respects_ignored_and_untracked_paths_in_nested_directories(self):
        git_executable = os.environ.get("HARNESS_GIT") or which("git")
        temp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-wt-ignore-")))
        project = temp / "project"
        (project / "src" / "nested").mkdir(parents=True)
        (project / ".scratch").mkdir()
        (project / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
        tracked = project / "src" / "nested" / "tracked.py"
        tracked.write_text("def tracked():\n    return True\n", encoding="utf-8")

        def git(*args):
            subprocess.run([git_executable, "-C", str(project), *args], check=True, capture_output=True)

        git("init", "--initial-branch=master")
        git("add", ".gitignore", "src/nested/tracked.py")
        git("-c", "user.name=Atlas", "-c", "user.email=atlas@example.invalid", "commit", "-m", "Start")
        for path in ("src/nested/new.py", "src/nested/ignored.py", ".scratch/temporary.py"):
            (project / path).write_text("def local():\n    return True\n", encoding="utf-8")

        stderr = self.enterContext(tempfile.TemporaryFile())
        client = _Peer(None, temp / "cache", stderr, cwd=project, git=git_executable,
                       skip_untracked_under=project / ".scratch", respect_git_ignore_for=project)
        self.addCleanup(client.close)

        def call(name, **arguments):
            reply = client.request("tools/call", {"name": name, "arguments": arguments})
            self.assertIn("result", reply, reply)
            self.assertFalse(reply["result"]["isError"], reply)
            return reply["result"]["structuredContent"]

        opened = call("atlas_show_graph")
        shared, = call("atlas_list_shared_projects")["projects"]
        self.assertEqual(str(project), shared["path"])
        overview, _ = self.read_section(client, opened, "overview")
        self.assertEqual({"src/nested/tracked.py", "src/nested/new.py"}, {
            file["path"] for file in overview["files"] if file["path"].endswith(".py")
        })

    def test_codex_sidebar_picker_protocol_and_resources(self):
        catalog = Mock()
        checkout = ROOT / "fixture-worktree"
        chat = {"id": "chat-a", "title": "Atlas test chat", "cwd": str(ROOT)}
        worktree = {"id": "tree-b", "path": str(checkout), "branch": "second", "current": False}
        catalog.list_threads.return_value = {"threads": [chat], "nextCursor": "page-2"}
        catalog.list_worktrees.return_value = {"worktrees": [worktree]}
        catalog.resolve_worktree.return_value = checkout
        sessions = Mock()
        sessions.worktree_mode = True
        sessions.git = "git"
        opened = {"runId": "picked-graph", "projectName": checkout.name, "revision": "rev-1", "cached": False}
        sessions.open_checkout.return_value = opened

        app = AtlasApp(sessions, ROOT / "atlas-ui", "codex", codex_catalog=catalog)
        protocol = Protocol(app)

        def req(method, **params):
            return protocol.dispatch({"jsonrpc": "2.0", "method": method, "id": 1, "params": params})

        def tool(name, **arguments):
            reply = req("tools/call", name=name, arguments=arguments)["result"]
            self.assertFalse(reply["isError"], reply)
            return reply["structuredContent"]

        tools = {row["name"]: row for row in req("tools/list")["result"]["tools"]}
        self.assertEqual(PICKER_URI, tools["atlas_home"]["_meta"]["ui"]["resourceUri"])
        self.assertEqual(GRAPH_URI, tools["atlas_thread"]["_meta"]["ui"]["resourceUri"])
        picker_html = req("resources/read", uri=PICKER_URI)["result"]["contents"][0]["text"]
        self.assertIn('data-atlas-entry="workspaces"', picker_html)
        self.assertEqual({"workspacePicker": True}, tool("atlas_home"))
        self.assertEqual([chat], tool("atlas_list_chats", cursor="p1")["threads"])
        self.assertEqual([worktree], tool("atlas_list_worktrees", threadId="chat-a")["worktrees"])
        rejected = req("tools/call", name="atlas_open_worktree",
                       arguments={"threadId": "chat-a", "worktreeId": "tree-b", "path": str(ROOT)})
        self.assertEqual(-32602, rejected["error"]["code"])
        self.assertEqual(opened, tool("atlas_open_worktree", threadId="chat-a", worktreeId="tree-b"))
        sessions.open_checkout.assert_called_once_with(checkout, saved=True)

    @unittest.skipUnless(os.environ.get("HARNESS_GIT") or which("git"), "requires local Git")
    def test_worktrees_refresh_master_compare_and_antigravity_hook(self):
        git_executable = os.environ.get("HARNESS_GIT") or which("git")
        temp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-wt-")))
        first, second, cache = temp / "first", temp / "second", temp / "cache"
        first.mkdir()

        def git(root, *args):
            subprocess.run([git_executable, "-C", str(root), *args], check=True, capture_output=True)

        def edit(root, label):
            (root / "app.py").write_bytes(f'"""App module."""\ndef identify():\n    return {label!r}\n'.encode("utf-8"))

        git(first, "init", "--initial-branch=master")
        git(first, "config", "core.autocrlf", "false")
        edit(first, "committed")
        git(first, "add", "app.py")
        git(first, "-c", "user.name=Atlas", "-c", "user.email=atlas@example.invalid", "commit", "-m", "Start")
        git(first, "worktree", "add", "-b", "second", str(second))

        catalog = CodexCatalog("unused", git_executable)
        catalog._checkout = Mock(return_value=second)
        choices = catalog.list_worktrees("chat-b")["worktrees"]
        self.assertEqual([str(second), str(first)], [entry["path"] for entry in choices])
        self.assertTrue(choices[0]["current"])

        edit(first, "first edit")
        edit(second, "second edit")

        def peer(cwd, host="codex"):
            stderr = self.enterContext(tempfile.TemporaryFile())
            client = _Peer(None, cache, stderr, host, cwd=cwd, git=git_executable)
            self.addCleanup(client.close)
            return client

        def call(client, name, **arguments):
            res = client.request("tools/call", {"name": name, "arguments": arguments})["result"]
            self.assertFalse(res["isError"], res)
            return res["structuredContent"]

        left = peer(first, "codex")
        opened = call(left, "atlas_thread")
        meta = call(left, "atlas_read_graph", runId=opened["runId"])
        self.assertTrue(meta["canCompareMaster"])
        changes, _ = self.read_section(left, meta, "gitChanges")
        self.assertEqual([{"path": "app.py", "status": " M"}], changes)

        # Annotate, then edit -> becomes stale after refresh.
        call(left, "atlas_annotate", runId=opened["runId"], annotations=[
            {"targetType": "file", "target": "app.py", "summary": "工作树入口文件"},
        ])
        meta_ann = call(left, "atlas_read_graph", runId=opened["runId"])
        ov_ann, _ = self.read_section(left, meta_ann, "overview")
        self.assertFalse(ov_ann["files"][0]["stale"])

        # Compare against master and read unified diff.
        compared = call(left, "atlas_compare_master", runId=opened["runId"], revision=meta_ann["revision"])
        comp_meta = call(left, "atlas_read_graph", runId=compared["runId"])
        diff, _ = self.read_section(left, comp_meta, "diff", path="app.py")
        self.assertIn("-    return 'committed'", diff["text"])
        self.assertIn("+    return 'first edit'", diff["text"])

        # Edit working copy -> stale source read rejected, refresh marks annotation stale!
        edit(first, "after edit")
        self.assertTrue(self.page_request(left, meta_ann, "source", symbolId="app.py#identify")["result"]["isError"])
        call(left, "atlas_refresh_graph", runId=opened["runId"])
        meta_ref = call(left, "atlas_read_graph", runId=opened["runId"])
        ov_ref, _ = self.read_section(left, meta_ref, "overview")
        self.assertTrue(ov_ref["files"][0]["stale"])

        # Reopened worktree restores cache and background check reports 0 filesRead.
        reopened = peer(first, "codex")
        saved = call(reopened, "atlas_thread")
        self.assertTrue(saved["cached"])
        update = call(reopened, "atlas_update_worktree", runId=saved["runId"])
        deadline = monotonic() + 8
        while update["state"] == "pending" and monotonic() < deadline:
            sleep(0.02)
            update = call(reopened, "atlas_update_worktree", runId=saved["runId"], updateId=update["updateId"])
        self.assertEqual("done", update["state"])
        self.assertFalse(update["changed"])

        # Antigravity hook binding + opened_worktrees sidebar.
        server = "modot-atlas-graph_atlas"
        bound = bind({
            "toolCall": {"name": "call_mcp_tool", "args": {
                "ServerName": server, "ToolName": "atlas_show_graph", "Arguments": {},
            }},
            "cwd": str(second), "workspacePaths": [str(first)], "conversationId": "conv-1",
        }, server, cache)
        self.assertEqual("allow", bound["decision"])
        ag = peer(first, "antigravity")
        ag_tools = {row["name"]: row for row in ag.request("tools/list")["result"]["tools"]}
        ag_ep_types = [ep["type"] for ep in ag_tools["atlas_home"]["_meta"]["com.google.antigravity/ui"]["entrypoints"]]
        self.assertEqual(["aux_pane", "global"], ag_ep_types)
        ag_opened = call(ag, "atlas_show_graph", **bound["overwrite"]["Arguments"])
        picked = call(ag, "atlas_home")["openedWorktrees"]
        self.assertEqual([(ag_opened["runId"], str(second))], [(row["runId"], row["path"]) for row in picked])

    def test_antigravity_lifecycle_hooks_bind_all_tools_and_nudge_once_on_unrecorded_code_edit(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-hook-")))
        ws, artifacts, cache = temp / "ws", temp / "artifacts", temp / "cache"
        ws.mkdir()
        artifacts.mkdir()
        (ws / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
        (artifacts / "scratch.py").write_text("x = 1\n", encoding="utf-8")
        server = "modot-atlas-graph_atlas"
        common = {
            "conversationId": "conv-hook-1",
            "cwd": str(ws),
            "workspacePaths": [str(ws)],
            "artifactDirectoryPath": str(artifacts),
            "lastUserInput": "update run logic",
        }

        # 1. PreToolUse binds worktreeTicket onto atlas_record_turn and preserves model args.
        rec_bind = handle_event({
            **common,
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {
                    "ServerName": server,
                    "ToolName": "atlas_record_turn",
                    "Arguments": {"title": "Update run", "kind": "behavior"},
                },
            },
        }, server, cache)
        self.assertEqual("allow", rec_bind["decision"])
        self.assertEqual("Update run", rec_bind["overwrite"]["Arguments"]["title"])
        self.assertTrue(rec_bind["overwrite"]["Arguments"]["worktreeTicket"].startswith("atlas-worktree-"))

        # 2. PostToolUse ignores edits under artifacts, tracks edits to workspace code files.
        handle_event({
            **common,
            "hookEventName": "PostToolUse",
            "toolCall": {"name": "write_file", "args": {"Path": str(artifacts / "scratch.py")}},
        }, server, cache)
        stop_clean = handle_event({**common, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "continuationActive": False, "fullyIdle": True}, server, cache)
        self.assertEqual("allow", stop_clean["decision"])

        handle_event({
            **common,
            "hookEventName": "PostToolUse",
            "toolCall": {"name": "edit_file", "args": {"Path": str(ws / "app.py")}},
        }, server, cache)

        # 3. Stop nudges ONCE when code was edited without atlas_record_turn, and never loops!
        stop_nudge = handle_event({**common, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "continuationActive": False, "fullyIdle": True}, server, cache)
        self.assertEqual("continue", stop_nudge["decision"])
        self.assertIn("app.py", stop_nudge["reason"])
        self.assertIn("atlas_record_turn", stop_nudge["reason"])

        stop_second = handle_event({**common, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "continuationActive": True, "fullyIdle": True}, server, cache)
        self.assertEqual("allow", stop_second["decision"])

        # 4. Recording the turn clears pending state so Stop allows immediately.
        handle_event({
            **common,
            "hookEventName": "PostToolUse",
            "toolCall": {"name": "edit_file", "args": {"Path": str(ws / "app.py")}},
        }, server, cache)
        handle_event({
            **common,
            "hookEventName": "PostToolUse",
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {"ServerName": server, "ToolName": "atlas_record_turn", "Arguments": {"title": "Done", "kind": "fix"}},
            },
        }, server, cache)
        stop_after_record = handle_event({**common, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "continuationActive": False, "fullyIdle": True}, server, cache)
        self.assertEqual("allow", stop_after_record["decision"])

    @unittest.skipUnless(os.environ.get("HARNESS_GIT") or which("git"), "requires local Git")
    def test_parent_directory_resolves_child_repo_pins_clean_baseline_and_polls_async_refresh(self):
        git_executable = os.environ.get("HARNESS_GIT") or which("git")
        temp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-parent-")))
        parent = (temp / "workspace-parent").resolve()
        child = parent / "nested" / "app-src"
        outside = (temp / "outside-repo").resolve()
        cache = temp / "cache"
        child.mkdir(parents=True)
        outside.mkdir(parents=True)
        (child / "main.py").write_text("def run():\n    return 1\n", encoding="utf-8")
        (child / "messy.py").write_text("x = 1\n", encoding="utf-8")
        (outside / "secret.py").write_text("y = 2\n", encoding="utf-8")

        def run_git(repo, *args):
            subprocess.run([git_executable, "-C", str(repo), *args],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        run_git(child, "init", "--initial-branch=master")
        run_git(child, "config", "user.name", "Atlas")
        run_git(child, "config", "user.email", "atlas@example.invalid")
        run_git(child, "add", ".")
        run_git(child, "commit", "-m", "initial")

        # Create messy uncommitted working changes on child repo (simulating Vibe Coding sprawl).
        (child / "messy.py").write_text("x = 999\n", encoding="utf-8")
        (child / "temp_exp.py").write_text("def exp():\n    return 0\n", encoding="utf-8")

        limits = ScanLimits(max_file_bytes=65536, max_files=200)
        sessions = AtlasSessions(
            lambda project: AtlasEngine(project, cache, limits, code_only=True),
            git=git_executable,
            bindings=cache / "worktree-bindings",
            workspace_repositories={parent: [child]},
        )
        self.addCleanup(sessions.close)
        protocol = Protocol(AtlasApp(sessions, ROOT / "atlas-ui", "antigravity"))

        def call(name, **arguments):
            reply = protocol.dispatch({"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": {
                "name": name, "arguments": arguments,
            }})["result"]
            self.assertFalse(reply["isError"], reply)
            return reply["structuredContent"]

        # 1. Parent directory chat opens & annotates nested child repo seamlessly via PreToolUse binding!
        server = "modot-atlas-graph_atlas"
        bound = bind({
            "toolCall": {"name": "call_mcp_tool", "args": {
                "ServerName": server, "ToolName": "atlas_show_graph", "Arguments": {},
            }},
            "cwd": str(parent), "workspacePaths": [str(parent)], "conversationId": "conv-parent",
        }, server, cache)
        self.assertEqual("allow", bound["decision"])
        ticket = bound["overwrite"]["Arguments"]["worktreeTicket"]

        opened = call("atlas_show_graph", worktreeTicket=ticket)
        self.assertEqual("app-src", opened["projectName"])
        self.assertEqual(2, opened["impact"]["changedFileCount"])

        # Reject escaping parent directory via projectPath!
        bad = protocol.dispatch({"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": {
            "name": "atlas_show_graph",
            "arguments": {"worktreeTicket": ticket, "projectPath": str(outside)},
        }})["result"]
        self.assertTrue(bad["isError"])

        # Annotate nested child directly from parent chat!
        ann = call("atlas_annotate", worktreeTicket=ticket, annotations=[
            {"targetType": "file", "target": "main.py", "summary": "主入口"},
        ])
        self.assertEqual(1, ann["updated"])

        # 2. Pin clean baseline via atlas_pin_baseline (without touching Git!) -> dirty changes immediately zero out!
        pinned = call("atlas_pin_baseline", worktreeTicket=ticket, title="从本轮开始重构")
        self.assertEqual("baseline", pinned["activeScope"])
        self.assertEqual("从本轮开始重构", pinned["title"])

        meta_after_pin = call("atlas_read_graph", runId=ticket)
        self.assertEqual("baseline", meta_after_pin["activeScope"])
        ov_chunk = call("atlas_read_graph_page", runId=ticket, revision=meta_after_pin["revision"], section="overview", offset=0)["chunk"]
        self.assertEqual(0, json.loads(ov_chunk)["impact"]["changedFileCount"])

        # 3. Edit ONLY main.py and record a turn -> diff captures ONLY main.py (1 file), NOT messy.py or temp_exp.py!
        (child / "main.py").write_text("def run():\n    return 42\n", encoding="utf-8")
        turn = call("atlas_record_turn", worktreeTicket=ticket, title="修改返回值为 42", kind="behavior")
        self.assertEqual(1, turn["changedCount"])

        # 4. Async refresh + atlas_poll_job reports live progress and finishes with result!
        started = call("atlas_refresh_graph", runId=ticket, asyncMode=True)
        self.assertEqual("pending", started["state"])
        self.assertIn("progress", started)
        deadline = monotonic() + 10
        polled = started
        while polled["state"] == "pending" and monotonic() < deadline:
            sleep(0.02)
            polled = call("atlas_poll_job", jobId=started["jobId"])
        self.assertEqual("done", polled["state"])
        self.assertEqual(100, polled["progress"]["percent"])
        self.assertEqual(ticket, polled["result"]["runId"])

    def test_plain_non_git_directory_works_with_pin_baseline_and_turn_ledger(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-nongit-")))
        plain = (temp / "plain-proj").resolve()
        cache = temp / "cache"
        plain.mkdir()
        (plain / "app.py").write_text("def hello():\n    return 'hi'\n", encoding="utf-8")

        limits = ScanLimits(max_file_bytes=65536, max_files=200)
        sessions = AtlasSessions(
            lambda project: AtlasEngine(project, cache, limits, code_only=True),
            git=os.environ.get("HARNESS_GIT") or which("git"),
            bindings=cache / "worktree-bindings",
        )
        self.addCleanup(sessions.close)
        protocol = Protocol(AtlasApp(sessions, ROOT / "atlas-ui", "antigravity"))
        server = "modot-atlas-graph_atlas"
        bound = bind({
            "toolCall": {"name": "call_mcp_tool", "args": {
                "ServerName": server, "ToolName": "atlas_show_graph", "Arguments": {},
            }},
            "cwd": str(plain), "workspacePaths": [str(plain)], "conversationId": "conv-nongit",
        }, server, cache)
        ticket = bound["overwrite"]["Arguments"]["worktreeTicket"]

        def call(name, **arguments):
            reply = protocol.dispatch({"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": {
                "name": name, "arguments": arguments,
            }})["result"]
            self.assertFalse(reply["isError"], reply)
            return reply["structuredContent"]

        opened = call("atlas_show_graph", worktreeTicket=ticket)
        self.assertEqual("plain-proj", opened["projectName"])

        # Per-file symbol slice (fileSymbols) & server-side search (atlas_search) work without loading full symbols!
        meta = call("atlas_read_graph", runId=opened["runId"])
        fs_page = call(
            "atlas_read_graph_page",
            runId=opened["runId"], revision=meta["revision"], section="fileSymbols", path="app.py", offset=0,
        )
        fs_data = json.loads(fs_page["chunk"])
        self.assertEqual("app.py", fs_data["path"])
        self.assertIn("app.py#hello", {n["id"] for n in fs_data["nodes"]})
        searched = call("atlas_search", runId=opened["runId"], query="hello", filter="all", limit=10)
        self.assertTrue(any(r["kind"] == "symbol" and r["id"] == "app.py#hello" for r in searched["results"]))

        # atlas_annotation_plan is bound by Antigravity hook and returns resumable 4-layer targets!
        plan_bind = handle_event({
            "hookEventName": "PreToolUse",
            "conversationId": "conv-nongit",
            "cwd": str(plain),
            "workspacePaths": [str(plain)],
            "toolCall": {
                "name": "call_mcp_tool",
                "args": {"ServerName": server, "ToolName": "atlas_annotation_plan", "Arguments": {"layer": "all"}},
            },
        }, server, cache)
        self.assertEqual("allow", plan_bind["decision"])
        plan = call("atlas_annotation_plan", **plan_bind["overwrite"]["Arguments"])
        self.assertTrue(plan["includeTests"])
        self.assertEqual("core", plan["symbolScope"])
        self.assertIn("app.py", {f["target"] for f in plan["code"]["files"]["items"]})
        self.assertIn("app.py#hello", {s["target"] for s in plan["function"]["symbols"]["items"]})

        pinned = call("atlas_pin_baseline", worktreeTicket=ticket, title="非 Git 初始基线")
        self.assertEqual("baseline", pinned["activeScope"])
        (plain / "app.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
        recorded = call("atlas_record_turn", worktreeTicket=ticket, title="更新问候语", kind="behavior")
        self.assertEqual(1, recorded["changedCount"])


if __name__ == "__main__":
    unittest.main()
