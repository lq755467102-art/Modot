"""Verify shared projects over the two installed-host MCP protocol modes."""

import json
import os
from pathlib import Path
from shutil import which
import subprocess
import tempfile
import unittest

from tools.test_atlas_mcp import _Peer


class SharedHostTests(unittest.TestCase):
    def _call(self, peer, name, **arguments):
        result = peer.request("tools/call", {"name": name, "arguments": arguments})["result"]
        self.assertFalse(result["isError"], result)
        return result["structuredContent"]

    def _page(self, peer, project, section, **options):
        chunks, offset = [], 0
        while offset is not None:
            page = self._call(
                peer, "atlas_read_shared_project_page", projectId=project["id"], revision=project["revision"],
                section=section, offset=offset, **options,
            )
            chunks.append(page["chunk"])
            offset = page["nextOffset"]
        return json.loads("".join(chunks))

    def test_host_without_checkout_registration_can_preview_updated_graph_and_white_notes(self):
        git = os.environ.get("HARNESS_GIT") or which("git")
        if not git:
            self.skipTest("requires local Git")
        temp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-shared-hosts-")))
        root, sibling, cache = temp / "codex-project", temp / "sibling", temp / "cache"
        root.mkdir()
        source = root / "app.py"
        source.write_text('def initial_name():\n    return "codex"\n', encoding="utf-8")

        def run_git(*args):
            subprocess.run([git, "-C", str(root), *args], check=True, capture_output=True)

        run_git("init", "--initial-branch=master")
        run_git("add", "app.py")
        run_git("-c", "user.name=Atlas", "-c", "user.email=atlas@example.invalid", "commit", "-m", "Initial")
        run_git("worktree", "add", "-b", "sibling", str(sibling))

        def peer(host, project, checkout):
            diag = self.enterContext(tempfile.TemporaryFile())
            instance = _Peer(project, cache, diag, host, cwd=checkout, git=git)
            self.addCleanup(instance.close)
            return instance

        codex = peer("codex", root, root)
        agy = peer("antigravity", None, temp)
        self.assertEqual([], self._call(agy, "atlas_list_shared_projects")["projects"])
        opened = self._call(codex, "atlas_show_graph")
        entry = opened["sharedProject"]
        self.assertEqual(str(root), entry["path"])
        self.assertEqual("Codex", entry["host"])
        self.assertEqual("master", entry["branch"])
        self.assertEqual(1, len(self._call(agy, "atlas_list_shared_projects")["projects"]))

        preview = self._call(agy, "atlas_open_shared_project", projectId=entry["id"])
        self.assertEqual(entry, preview)
        symbols = self._page(agy, preview, "fileSymbols", path="app.py")
        self.assertEqual({"initial_name"}, {node["name"] for node in symbols["nodes"]})
        self._call(codex, "atlas_annotate", runId=opened["runId"],
                   annotations=[{"targetType": "file", "target": "app.py", "summary": "仓库在 Codex 写入的白话"}])
        annotated = self._call(agy, "atlas_open_shared_project", projectId=entry["id"])
        self.assertNotEqual(preview["revision"], annotated["revision"])
        files = self._page(agy, annotated, "overview")["files"]
        self.assertEqual("仓库在 Codex 写入的白话", files[0]["summary"])

        source.write_text('def new_name():\n    return "updated"\n', encoding="utf-8")
        self._call(codex, "atlas_refresh_graph", runId=opened["runId"])
        edited = self._call(agy, "atlas_open_shared_project", projectId=entry["id"])
        self.assertNotEqual(annotated["revision"], edited["revision"])
        self.assertIn("new_name", {node["name"] for node in self._page(agy, edited, "symbols")["nodes"]})

        sibling_peer = peer("antigravity", sibling, sibling)
        second = self._call(sibling_peer, "atlas_show_graph")["sharedProject"]
        self.assertEqual("Antigravity", second["host"])
        self.assertNotEqual(entry["id"], second["id"])
        self.assertEqual("sibling", second["branch"])
        self.assertNotIn("new_name", {node["name"] for node in self._page(agy, second, "symbols")["nodes"]})
        self.assertEqual({entry["id"], second["id"]},
                         {item["id"] for item in self._call(agy, "atlas_list_shared_projects")["projects"]})


if __name__ == "__main__":
    unittest.main()
