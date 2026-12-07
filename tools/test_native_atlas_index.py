"""Verify native Atlas reads against real project scope and retained source versions."""

from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import unittest
import uuid
from unittest.mock import patch

from loop import change_history, index, native_atlas as atlas, project_workroom, projects, project_transaction
from loop import workbench as W
from tools import test_agent_code, test_change_ranges, test_project_workroom
from tools.test_conversations import ConversationFixture


class NativeAtlasIndexTests(ConversationFixture, unittest.TestCase):
    setup_project = test_project_workroom.ProjectWorkroomTests.setup_project
    setup_code = test_agent_code.AgentCodeTests.setup_code
    grant = test_agent_code.AgentCodeTests.grant
    operation = test_change_ranges.RangeTests.operation
    write = test_change_ranges.RangeTests.write

    def setUp(self):
        super().setUp()
        self.addCleanup(self._close_snapshots)
        env = patch.dict(os.environ, {
            "HARNESS_INDEX_DIR": str(self.root / "indexes"),
            "GIT_CONFIG_GLOBAL": str(self.root / "no-global-config"),
            "GIT_CONFIG_NOSYSTEM": "1",
        })
        env.start()
        self.addCleanup(env.stop)

    def _close_snapshots(self):
        for root in list(atlas._WORKSPACES):
            if root.is_relative_to(self.root):
                atlas._close(atlas._WORKSPACES.pop(root).engine)
        for key in list(atlas._VIEWS):
            if Path(key[3]).is_relative_to(self.root):
                del atlas._VIEWS[key]

    def grant_scope(self, ident, rid):
        return ident, rid, project_workroom.context(ident)["scopeRevision"]

    def find(self, view, path, name):
        return next(node for node in view["frames"][0]["document"]["codeGraph"]["nodes"]
                    if node["path"] == path and node["name"] == name)

    def snippet(self, scope, view, node):
        return atlas.source(*scope, view["revision"], view["activeId"], node["id"])

    def test_workspace_without_git_reads_only_changed_candidate_files(self):
        path, _, resource, thread = self.setup_project()
        (path / "api.py").write_text("from util import helper\ndef entry():\n    return helper()\n", encoding="utf-8")
        util = path / "util.py"
        util.write_text("def helper():\n    return 1\n", encoding="utf-8")
        (path / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
        for name in (".env", "ignored.py", "credentials.json", ".scratch/draft.py"):
            file = path / name
            file.parent.mkdir(exist_ok=True)
            file.write_text("PRIVATE_MARKER", encoding="utf-8")
        scope = self.grant_scope(thread["id"], resource["id"])
        with patch.object(atlas, "_read_source", wraps=atlas._read_source) as reads:
            first = atlas.view(*scope)
            self.assertEqual({c.args[1] for c in reads.call_args_list}, {"api.py", "util.py"})
            self.assertEqual(first["coverage"], "workspace-initial")
            self.assertIn("首次", first["notice"])
            self.assertEqual(first["frames"][0]["document"]["scope"]["baseRevision"],
                             first["frames"][0]["document"]["scope"]["headRevision"])
            reads.reset_mock()
            self.assertEqual(first, atlas.view(*scope))
            reads.assert_not_called()

            captured = util.stat()
            util.write_text("def helper():\n    return 2\n", encoding="utf-8")
            os.utime(util, ns=(captured.st_atime_ns, captured.st_mtime_ns))
            index.note_atlas_change(path, [util])
            updated = atlas.view(*scope)
            self.assertEqual([c.args[1] for c in reads.call_args_list], ["util.py"])
        self.assertNotEqual(first["revision"], updated["revision"])
        node = self.find(updated, "util.py", "helper")
        self.assertIn("return 2", self.snippet(scope, updated, node)["text"])
        with self.assertRaises(W.Problem) as caught:
            self.snippet(scope, first, self.find(first, "util.py", "helper"))
        self.assertEqual(caught.exception.code, "atlas_changed")
        external = index.atlas_graph_path(path)
        self.assertFalse(external.is_relative_to(path))
        with closing(sqlite3.connect(external)) as db:
            self.assertEqual(db.execute("SELECT path FROM atlas_edges WHERE kind='call'").fetchall(), [("api.py",)])
            self.assertEqual(db.execute("SELECT count(*) FROM atlas_entries WHERE path='api.py'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM atlas_dirty").fetchone()[0], 0)

    def test_initial_snapshot_survives_reopen_and_current_ignore_rules_win(self):
        path, _, resource, thread = self.setup_project()
        source = path / "api.py"
        source.write_text("def entry():\n    return 1\n", encoding="utf-8")
        scope = self.grant_scope(thread["id"], resource["id"])
        first = atlas.view(*scope)
        original = self.find(first, "api.py", "entry")
        atlas._close(atlas._WORKSPACES.pop(path).engine)
        source.write_text("def entry():\n    return 2\n", encoding="utf-8")
        reopened = atlas.view(*scope)
        self.assertEqual(reopened["frames"][0]["document"]["scope"]["baseRevision"],
                         first["frames"][0]["document"]["scope"]["baseRevision"])
        current = self.find(reopened, "api.py", "entry")
        self.assertIn("return 2", self.snippet(scope, reopened, current)["text"])
        (path / ".gitignore").write_text("api.py\n", encoding="utf-8")
        hidden = atlas.view(*scope)
        self.assertNotIn("api.py", {row["path"] for row in hidden["frames"][0]["document"]["codeGraph"]["files"]})
        for result, node in ((first, original), (reopened, current)):
            with self.assertRaises(W.Problem) as caught:
                self.snippet(scope, result, node)
            self.assertEqual(caught.exception.code, "resource_denied")

    def test_other_languages_have_an_explicit_coverage_notice(self):
        path, _, resource, thread = self.setup_project()
        (path / "api.py").unlink()
        (path / "main.rs").write_text("fn main() {}", encoding="utf-8")
        view = atlas.view(*self.grant_scope(thread["id"], resource["id"]))
        self.assertEqual(view["coverage"], "workspace-initial")
        self.assertIn("首次打开", view["notice"])
        self.assertIn("没有可分析的 Python、TypeScript 或 JavaScript 源码", view["notice"])
        self.assertEqual(view["frames"][0]["document"]["codeGraph"]["nodes"], [])

    def test_revocation_during_projection_and_path_substitution_reject_cached_source(self):
        path, owner, resource, thread = self.setup_project()
        (path / "api.py").write_text("def entry():\n    return True\n", encoding="utf-8")
        scope = self.grant_scope(thread["id"], resource["id"])
        first = atlas.view(*scope)
        symbol = self.find(first, "api.py", "entry")
        self.assertIn("return True", self.snippet(scope, first, symbol)["text"])
        original_projection = atlas._projection

        def revoke(*args, **kwargs):
            data = original_projection(*args, **kwargs)
            projects.route("POST", ["projects", owner["id"], "resources", resource["id"], "permission"],
                           {"permission": "none"})
            return data

        with patch.object(atlas, "_projection", side_effect=revoke):
            with self.assertRaises(W.Problem):
                atlas.view(*scope)
        with self.assertRaises(W.Problem):
            self.snippet(scope, first, symbol)
        projects.route("POST", ["projects", owner["id"], "resources", resource["id"], "permission"],
                       {"permission": "read", "confirm": True})
        scope = self.grant_scope(thread["id"], resource["id"])
        path.rename(path.with_name("moved"))
        with self.assertRaises(W.Problem) as caught:
            atlas.view(*scope)
        self.assertEqual(caught.exception.code, "resource_moved")

    def test_git_base_resolves_removed_symbol_in_modified_file(self):
        path = self.setup_code()
        scope = self.grant_scope(self.t["id"], self.r["id"])
        (path / "calc.py").write_text("def replacement():\n    return 2\n", encoding="utf-8")
        view = atlas.view(*scope)
        self.assertEqual(view["coverage"], "workspace-git")
        original = self.find(view, "calc.py", "add")
        self.assertEqual(original["change"], "removed")
        self.assertIn("return a-b", self.snippet(scope, view, original)["text"])

    def test_run_and_task_use_retained_bytes_after_live_edits(self):
        self.path = self.setup_code()
        W.safe_git(self.ws, ["switch", "-c", "agent/atlas-retained"])
        first = "a-note.txt"
        note = self.path / first
        note.write_text("original note", encoding="utf-8")
        note_revision = W.file_read(self.ws, first)["revision"]
        ident = uuid.uuid4().hex
        operation = dict(id=ident, operation="write", source=dict(actionId=ident, runId="run-a"),
                         target=dict(relative_path=first))
        change_history.prepare(self.t["id"], self.r, self.ws, operation)
        note.write_text("new note", encoding="utf-8")
        change_history.finish(self.t["id"], ident, self.ws, verified=[
            dict(path=first, before=note_revision, after=W.digest(b"new note"))])
        row = self.write("def add(a,b):\n    return a+b\n")
        self.assertEqual(row["state"], "observed")
        (self.path / "calc.py").write_text("def other():\n    return 99\n", encoding="utf-8")
        scope = self.grant_scope(self.t["id"], self.r["id"])
        for kind, run in (("run", "run-a"), ("task", None)):
            with self.subTest(kind=kind):
                retained = atlas.view(*scope, scope=kind, run_id=run)
                self.assertEqual(retained["coverage"], "retained")
                self.assertEqual(retained["range"]["paths"], ["", "calc.py"])
                self.assertIn("return a+b", self.snippet(
                    scope, retained, self.find(retained, "calc.py", "add"))["text"])
        self.grant(permission="none")
        with self.assertRaises(W.Problem):
            atlas.view(*scope, scope="run", run_id="run-a")

    @unittest.skipUnless(os.name == "nt", "Windows transaction View")
    def test_staged_snapshot_has_its_own_bytes_and_does_not_replace_live_index(self):
        path, _, resource, thread = self.setup_project()
        (path / "api.py").write_text("def old():\n    return True\n", encoding="utf-8")
        scope = self.grant_scope(thread["id"], resource["id"])
        authority = atlas.authority(*scope)
        live = atlas.current_snapshot(authority)
        stage = project_transaction.View.create(self.root / "stages", path, ["atlas-test"])
        self.addCleanup(stage.discard)
        stage.remove("api.py")
        staged_bytes = b"def candidate():\n    return False\n"
        stage.replace("new.py", staged_bytes)
        staged = atlas.current_snapshot(authority, project_view=stage)
        self.assertNotIn("api.py", staged.files)
        self.assertEqual(staged.files["new.py"], sha256(staged_bytes).hexdigest())
        self.assertEqual(atlas.read_project_bytes(path, "new.py", project_view=stage), staged_bytes)
        self.assertEqual(atlas.current_snapshot(authority).revision, live.revision)
        self.assertFalse((path / "new.py").exists())

    def test_junction_is_not_walked_and_a_boundary_naming_it_fails_closed(self):
        path, _, resource, thread = self.setup_project()
        outside = self.root / "external"
        outside.mkdir()
        (outside / "outside.py").write_text("def outside():\n    return 1\n", encoding="utf-8")
        link = path / "linked"
        if os.name == "nt":
            subprocess.run([shutil.which("cmd.exe"), "/c", "mklink", "/J", str(link), str(outside)],
                           check=True, capture_output=True)
            self.addCleanup(link.rmdir)
        else:
            link.symlink_to(outside, target_is_directory=True)
            self.addCleanup(link.unlink)
        scope = self.grant_scope(thread["id"], resource["id"])
        graph = atlas.view(*scope)["frames"][0]["document"]["codeGraph"]
        self.assertNotIn("linked/outside.py", {row["path"] for row in graph["files"]})
        (path / "atlas.boundaries.json").write_text('{"modules":{"bad":["linked"]}}', encoding="utf-8")
        with self.assertRaises(W.Problem) as caught:
            atlas.view(*scope)
        self.assertEqual(caught.exception.code, "atlas_source_invalid")

    def test_typescript_facts_use_the_trusted_host_compiler_or_report_absence(self):
        path, _, resource, thread = self.setup_project()
        (path / "entry.ts").write_text(
            "export function call(): number { return helper(); }\nfunction helper(): number { return 1; }\n",
            encoding="utf-8")
        scope = self.grant_scope(thread["id"], resource["id"])
        original = atlas._host_runtime()
        with patch.object(atlas, "_host_runtime", return_value=()):
            reduced = atlas.view(*scope)
        self.assertIn("编译器不可用", reduced["notice"])
        self.assertNotIn("entry.ts", {row["path"] for row in reduced["frames"][0]["document"]["codeGraph"]["files"]})
        if not original:
            self.skipTest("Host TypeScript compiler not configured for the real compiler case")
        real = atlas.view(*scope)
        graph = real["frames"][0]["document"]["codeGraph"]
        self.assertTrue(any(edge["path"] == "entry.ts" and edge["kind"] == "call" for edge in graph["edges"]))
        self.assertNotIn("编译器不可用", real["notice"])
