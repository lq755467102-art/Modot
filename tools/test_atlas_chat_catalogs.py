"""Check metadata-only Antigravity lookup and Codex-compatible worktree choices."""

import os
from pathlib import Path
from shutil import which
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "atlas-core"), str(ROOT / "atlas-mcp")]
from atlas_mcp import ServiceError
from atlas_mcp.antigravity_catalog import AntigravityCatalog
from atlas_mcp.antigravity_hook import persist_worktree_binding


class AntigravityCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.git = os.environ.get("HARNESS_GIT") or which("git")
        if not cls.git:
            raise unittest.SkipTest("Git is required")
        cls.directory = tempfile.TemporaryDirectory(prefix="atlas-catalog-")
        cls.addClassCleanup(cls.directory.cleanup)
        cls.workspace = Path(cls.directory.name).resolve()
        cls.first = cls.workspace / "测试 main"
        cls.second = cls.workspace / "测试 second"
        cls.unlisted = cls.workspace / "another worktree"
        cls.first.mkdir()

        def git(*args):
            subprocess.run([cls.git, "-C", str(cls.first), "-c", "user.name=Atlas",
                            "-c", "user.email=atlas@example.invalid", *args],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        git("init", "--initial-branch=master")
        git("commit", "--allow-empty", "-m", "Synthetic master")
        git("worktree", "add", "-b", "second", str(cls.second))
        git("worktree", "add", "-b", "unlisted", str(cls.unlisted))
        cls.unknown_workspace = cls.workspace / "not configured"
        cls.unknown_workspace.mkdir()

    @staticmethod
    def session(session_id, cwd, time):
        path = cwd.as_posix()
        if os.name == "nt":
            path = "/" + quote(path, safe="/")
        return {"sessionId": session_id, "title": "同名聊天", "cwd": path, "updatedAt": time}

    def setUp(self):
        storage = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-catalog-state-")))
        self.annotations = storage / "annotations"
        self.annotations.mkdir()
        self.bindings = storage / "worktree-bindings"
        self.catalog = AntigravityCatalog("unused-fixture", self.git, {
            self.workspace: (self.first, self.second),
        }, annotations=self.annotations, bindings=self.bindings)
        self.addCleanup(self.catalog.close)
        initial = [self.session("second", self.second, "2026-12-09T02:00:00Z"),
                   self.session("fork", self.workspace, "2026-12-09T01:00:00Z")]
        following = [self.session("first", self.first, "2026-12-09T00:00:00Z"),
                     self.session("unknown-workspace", self.unknown_workspace, "2026-12-08T23:00:00Z")]

        def request(method, params):
            self.assertEqual("session/list", method)
            return ({"sessions": following} if params == {"cursor": "following"}
                    else {"sessions": initial, "nextCursor": "following"})

        self.catalog._process.request = Mock(side_effect=request)

    def test_duplicate_titles_keep_ids_dates_and_decode_windows_worktree(self):
        page = self.catalog.list_threads()
        self.assertEqual(["同名聊天", "同名聊天"], [row["title"] for row in page["threads"]])
        self.assertEqual(["second", "fork"], [row["id"] for row in page["threads"]])
        self.assertEqual("2026-12-09T02:00:00Z", page["threads"][0]["updatedAt"])
        self.assertEqual(self.second, Path(page["threads"][0]["cwd"]).resolve())
        self.assertEqual("following", page["nextCursor"])

    def test_current_checkout_is_discovered_and_opened_from_visible_chat(self):
        for chat, expected in (("first", self.first), ("second", self.second)):
            options = self.catalog.list_worktrees(chat)["worktrees"]
            self.assertEqual(3, len(options))
            self.assertEqual([True, False, False], [option["current"] for option in options])
            self.assertEqual(expected, self.catalog.resolve_worktree(chat, options[0]["id"]))
            self.assertIsInstance(options[0]["committedAt"], int)
        with self.assertRaises(ServiceError):
            self.catalog.resolve_worktree("first", str(self.second))
        with self.assertRaises(ServiceError):
            self.catalog.list_worktrees("no recorded chat")

    def test_ambiguous_workspace_requires_explicit_selection_of_known_repositories(self):
        choices = self.catalog.list_worktrees("fork")["worktrees"]
        self.assertEqual({self.first, self.second}, {Path(row["path"]) for row in choices})
        self.assertFalse(any(row["current"] for row in choices))
        self.assertEqual(Path(choices[0]["path"]), self.catalog.resolve_worktree("fork", choices[0]["id"]))
        rows = self.catalog.list_worktrees("first")["worktrees"]
        unlisted = next(row for row in rows if Path(row["path"]) == self.unlisted)
        with self.assertRaises(ServiceError):
            self.catalog.resolve_worktree("fork", unlisted["id"])
        unknown = self.catalog.list_worktrees("unknown-workspace")
        self.assertEqual([], unknown["worktrees"])
        self.assertTrue(unknown["notice"])

    def test_archived_chats_are_filtered_and_unarchiving_restores_them(self):
        archived = "e7ba5e9e-37f2-48cf-9c76-188ad20d47ab"
        active = "ffbf5cfd-b767-4b36-884a-56d670bdce48"
        timestamp = "2026-12-09T00:00:00Z"
        archived_file = self.annotations / (archived + ".pbtxt")
        archived_file.write_text('title:"old" archived:true', encoding="utf-8")
        (self.annotations / (active + ".pbtxt")).write_text(
            r'title:"Note containing \"archived:true\""', encoding="utf-8",
        )

        def request(method, params):
            self.assertEqual("session/list", method)
            if params == {"cursor": "following"}:
                return {"sessions": [self.session(active, self.first, timestamp)]}
            return {"sessions": [self.session(archived, self.second, timestamp)], "nextCursor": "following"}

        self.catalog._process.request = Mock(side_effect=request)
        self.assertEqual({"threads": [], "nextCursor": "following"}, self.catalog.list_threads())
        self.assertEqual([active], [row["id"] for row in self.catalog.list_threads("following")["threads"]])
        with self.assertRaises(ServiceError):
            self.catalog.list_worktrees(archived)
        archived_file.write_text('title:"old" archived:false', encoding="utf-8")
        self.assertEqual([archived], [row["id"] for row in self.catalog.list_threads()["threads"]])

    def test_restores_only_the_last_configured_checkout_opened_for_this_chat(self):
        first = persist_worktree_binding("fork", self.first, self.bindings)
        second = persist_worktree_binding("fork", self.second, self.bindings)
        first_file = self.bindings / (first + ".json")
        second_file = self.bindings / (second + ".json")
        os.utime(first_file, (100, 100))
        os.utime(second_file, (200, 200))
        persist_worktree_binding("fork", self.unlisted, self.bindings)
        persist_worktree_binding("unknown-workspace", self.first, self.bindings)

        choices = self.catalog.list_worktrees("fork")["worktrees"]
        self.assertFalse(any(row["current"] for row in choices))
        restored = [Path(row["path"]) for row in choices if row.get("remembered")]
        self.assertEqual([self.second], restored)
        self.assertEqual([], self.catalog.list_worktrees("unknown-workspace")["worktrees"])

    def test_host_checkout_takes_precedence_over_previously_opened_checkout(self):
        persist_worktree_binding("first", self.second, self.bindings)
        choices = self.catalog.list_worktrees("first")["worktrees"]
        self.assertEqual(self.first, Path(choices[0]["path"]))
        self.assertTrue(choices[0]["current"])
        self.assertFalse(any(row.get("remembered") for row in choices))


if __name__ == "__main__":
    unittest.main()
