from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "atlas-core"))

from atlas_core import behavior, engine
from atlas_core.boundaries import BoundaryError
from atlas_core.engine import AtlasEngine, ScanLimits, graph_delta


_OVERSIZED_ASSETS = {
    "image.PNG": b"\x89PNG\r\n\x1a\n" + b"\0" * 256,
    "movie.mp4": b"\0\0\0\x18ftypmp42" + b"\0" * 256,
    "archive.zip": b"PK\x03\x04" + b"\0" * 256,
    "local.sqlite": b"SQLite format 3\0" + b"\0" * 256,
    "local.db": b"SQLite format 3\0" + b"\0" * 256,
}
_TEXT_SOURCES = {"main.py": b"def run(): return 1\n", "icon.svg": b"<svg/>\n"}


class EngineTests(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-engine-")))
        self.root = path / "project"
        self.root.mkdir()
        self.cache = path / "cache"
        self.engine = AtlasEngine(self.root, self.cache, ScanLimits(8192, 60))

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)

    def test_fixed_shape_fact_order_matches_canonical_json(self):
        common = [
            dict(kind="call", line=line, path=path, source="entry")
            for line in (2, 11, 1, 0)
            for path in ('Name "quoted".py', "文件.py", "a\tb.py", "a.py")
        ]
        for name, rows in (
            ("edges", [dict(row, target="target") for row in common]),
            ("unresolved", [dict(row, name="check", reason="external") for row in common]),
        ):
            with self.subTest(name=name):
                self.assertEqual(engine._ordered_facts([{name: rows}], name),
                                 tuple(sorted(rows, key=engine._json)))
                extended = [*rows, dict(rows[0], extension=True)]
                self.assertEqual(engine._ordered_facts([{name: extended}], name),
                                 tuple(sorted(extended, key=engine._json)))

    def test_incremental_impact_uses_transitive_reverse_calls(self):
        self.write("api.py", "from service import execute\ndef run():\n    return execute()\n")
        self.write("service.py", "from inner import value\ndef execute():\n    return value()\n")
        self.write("inner.py", "def value():\n    return 1\n")
        self.write("other.py", "def ignored():\n    return 7\n")
        before = self.engine.scan()
        self.write("inner.py", "def value():\n    return 2\n\ndef never_called():\n    return 8\n")
        after = self.engine.scan(["inner.py"])
        self.assertEqual(self.engine.files_read, ("inner.py",))
        self.assertEqual(self.engine.python.parsed_paths, ("inner.py",))
        self.assertNotIn("other.py", self.engine.python.resolved_paths)
        delta = graph_delta(before, after, run_id="test-run")
        self.assertEqual(delta, graph_delta(before, after, run_id="test-run"))
        self.assertIn({"symbolId": "service.py#execute", "distance": 1}, delta["codeGraph"]["blastRadius"])
        self.assertIn({"symbolId": "api.py#run", "distance": 2}, delta["codeGraph"]["blastRadius"])
        self.assertEqual(delta["codeGraph"]["orphanSymbols"], ["inner.py#never_called"])
        cached = list(self.cache.glob(f"*/{after.revision}.json"))
        self.assertEqual(len(cached), 1)
        self.assertNotIn("return 2", cached[0].read_text(encoding="utf-8"))

    def test_relative_import_changes_and_rename_invalidate_old_edges(self):
        self.write("pkg/__init__.py", "")
        self.write("pkg/caller.py", "from .helpers import visit as other\ndef run():\n    return other()\n")
        self.write("pkg/helpers.py", "def visit():\n    return 1\n")
        before = self.engine.scan()
        (self.root / "pkg/helpers.py").rename(self.root / "pkg/new.py")
        after = self.engine.scan(["pkg/helpers.py", "pkg/new.py"])
        delta = graph_delta(before, after)
        self.assertIn(("pkg/helpers.py", "removed"), {(row["path"], row["change"]) for row in delta["codeGraph"]["files"]})
        self.assertTrue(any(edge["target"] == "pkg/helpers.py#visit" and edge["change"] == "removed"
                            for edge in delta["codeGraph"]["edges"]))
        self.assertTrue(any(row["path"] == "pkg/caller.py" for row in delta["codeGraph"]["unresolved"]))
        self.write("pkg/caller.py", "from .new import visit as other\ndef run():\n    return other()\n")
        latest = self.engine.scan(["pkg/caller.py"])
        self.assertTrue(any(edge["target"] == "pkg/new.py#visit" and edge["kind"] == "call" for edge in latest.edges))

    def test_nested_git_projects_are_excluded_during_full_and_incremental_scans(self):
        (self.root / ".git").mkdir()
        self.write("root_module.py", "def root_value(): return 1\n")
        self.write("nested/child.py", "def nested_value(): return 2\n")
        self.write("nested/sibling.py", "def nested_sibling(): return 3\n")
        self.write("worktree/child.py", "def worktree_value(): return 4\n")
        self.write("worktree/.git", "gitdir: /outside/fixture\n")
        self.assertEqual(set(self.engine.scan().files),
                         {"root_module.py", "nested/child.py", "nested/sibling.py"})
        (self.root / "nested/.git").mkdir()
        snapshot = self.engine.scan(["nested/child.py", "worktree/child.py", "root_module.py"])
        self.assertEqual(set(snapshot.files), {"root_module.py"})
        self.assertEqual(self.engine.files_read, ("root_module.py",))
        self.assertEqual(set(self.engine.scan(["nested/.git"]).files), {"root_module.py"})
        (self.root / "nested/.git").rmdir()
        self.assertEqual(set(self.engine.scan(["nested/.git"]).files),
                         {"root_module.py", "nested/child.py", "nested/sibling.py"})

    def _git(self):
        git = os.environ.get("HARNESS_GIT") or shutil.which("git")
        if not git:
            self.skipTest("A trusted Git executable is required for the local-tree test.")

        def command(*args):
            subprocess.run([git, "-C", str(self.root), *args], check=True, capture_output=True)

        return git, command

    def test_git_ignores_secret_blobs_and_tracks_non_code_text_as_file(self):
        git, command = self._git()
        command("init")
        self.write("entry.py", "def value():\n    return 1\n")
        self.write("notes.md", "old")
        self.write(".env", "THIS_MUST_NEVER_BE_CACHED")
        command("add", "--", ".")
        command("-c", "user.name=Atlas", "-c", "user.email=atlas@example.test", "commit", "-m", "fixture")
        before = self.engine.git_snapshot("HEAD", git)
        self.write("entry.py", "def value():\n    return 2\n")
        self.write("notes.md", "new")
        after = self.engine.scan()
        delta = graph_delta(before, after)
        self.assertNotIn(".env", before.files)
        self.assertNotIn(".env", after.files)
        self.assertIn(("notes.md", "modified"), {(row["path"], row["change"]) for row in delta["codeGraph"]["files"]})
        self.assertFalse(any(node["path"] == "notes.md" for node in delta["codeGraph"]["nodes"]))

    def test_directory_traversal_skips_junction_and_protected_source(self):
        self.write("normal.py", "def good(): pass")
        self.write("secrets/config.py", "def forbidden(): pass")
        self.write(".env", "sensitive fixture")
        self.write(".netrc", "sensitive fixture")
        self.write("credentials.yaml", "sensitive fixture")
        external = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-outside-")))
        (external / "outside.py").write_text("def escaped(): pass", encoding="utf-8")
        link = self.root / "escape"
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(external), str(link))
        else:
            link.symlink_to(external, target_is_directory=True)
        try:
            snapshot = self.engine.scan()
            self.assertEqual(set(snapshot.files), {"normal.py"})
            self.assertEqual(self.engine.files_read, ("normal.py",))
            with self.assertRaises(BoundaryError):
                self.engine.scan(["escape/outside.py"])
            with self.assertRaises(BoundaryError):
                self.engine.scan(["escape/outside.png"])
        finally:
            link.rmdir() if os.name == "nt" else link.unlink()

    def test_known_binary_paths_skip_disk_and_memory_reads_before_size_limits(self):
        engine = AtlasEngine(self.root, self.cache, ScanLimits(128, 2))
        sources = {**_OVERSIZED_ASSETS, **_TEXT_SOURCES}
        for path, content in sources.items():
            self.write(path, content)
        disk = engine.scan()
        self.assertEqual(set(_TEXT_SOURCES), set(disk.files))
        self.assertEqual(tuple(sorted(_TEXT_SOURCES)), engine.files_read)
        update = engine.scan(list(_OVERSIZED_ASSETS))
        self.assertEqual(disk.revision, update.revision)
        self.assertEqual((), engine.files_read)
        explicit = engine.snapshot_sources(sources)
        self.assertEqual(disk.revision, explicit.revision)

        oversized = b"pass\n" * 100
        self.write("too_large.py", oversized)
        with self.assertRaisesRegex(BoundaryError, "max_file_bytes: too_large.py"):
            engine.scan(["too_large.py"])
        with self.assertRaisesRegex(BoundaryError, "max_file_bytes: too_large.py"):
            engine.snapshot_sources({"too_large.py": oversized, **_OVERSIZED_ASSETS})
        with self.assertRaisesRegex(BoundaryError, "max_file_bytes: too_large.py"):
            AtlasEngine(self.root, self.cache, ScanLimits(128, 3)).scan()

    def test_git_ignores_known_binary_blobs_before_size_and_batch_reads(self):
        git, command = self._git()
        engine = AtlasEngine(self.root, self.cache, ScanLimits(128, 2))
        command("init")
        for path, content in {**_OVERSIZED_ASSETS, **_TEXT_SOURCES}.items():
            self.write(path, content)
        command("add", "--", ".")
        command("-c", "user.name=Atlas", "-c", "user.email=atlas@example.test", "commit", "-m", "assets")
        head = engine.git_snapshot("HEAD", git)
        self.assertEqual(set(_TEXT_SOURCES), set(head.files))
        self.assertEqual(engine.scan().revision, head.revision)

        self.write("too_large.py", b"pass\n" * 100)
        command("add", "--", "too_large.py")
        command("-c", "user.name=Atlas", "-c", "user.email=atlas@example.test", "commit", "-m", "large source")
        with self.assertRaisesRegex(BoundaryError, "max_file_bytes: too_large.py"):
            AtlasEngine(self.root, self.cache, ScanLimits(128, 3)).git_snapshot("HEAD", git)

    def test_cache_and_capacity_guard(self):
        with self.assertRaisesRegex(BoundaryError, "outside"):
            AtlasEngine(self.root, self.root / "cache", ScanLimits(50, 3))
        engine = AtlasEngine(self.root, self.cache, ScanLimits(12, 2))
        with self.assertRaisesRegex(BoundaryError, "max_file_bytes"):
            engine.snapshot_sources({"a.py": b"x" * 13})
        with self.assertRaisesRegex(BoundaryError, "max_files"):
            engine.snapshot_sources({"a.py": b"x", "b.py": b"x", "c.py": b"x"})
        with self.assertRaises(BoundaryError):
            engine.snapshot_sources({"../outside.py": b"bad"})

    def test_seeded_python_checks_dependency_stamps_and_keeps_live_facts_isolated(self):
        caller = b"from dependency import value\ndef run():\n    return value()\n"
        isolated = (
            b"from fastapi import APIRouter\nrouter = APIRouter()\n"
            b"@router.get('/status')\ndef status():\n    return 'up'\n"
        )
        live_sources = {"caller.py": caller, "dependency.py": b"def value(): return 1\n", "route.py": isolated}
        head_sources = {**live_sources, "dependency.py": b"def renamed(): return 2\n"}
        live = self.engine.snapshot_sources(live_sources)
        head_engine = AtlasEngine(self.root, self.cache, ScanLimits(8192, 60))
        head_engine.seed_python_cache(self.engine, iter(["caller.py", "route.py"]))
        head = head_engine.snapshot_sources(head_sources)

        self.assertEqual(head_engine.python.parsed_paths, ("dependency.py",))
        self.assertEqual(head_engine.python.resolved_paths, ("caller.py", "dependency.py"))
        self.assertTrue(any(edge["target"] == "dependency.py#value" for edge in live.edges))
        self.assertFalse(any(edge["target"] == "dependency.py#value" for edge in head.edges))
        fresh = AtlasEngine(self.root, self.cache, ScanLimits(8192, 60))
        self.assertEqual(head, fresh.snapshot_sources(head_sources))
        node = next(row for row in head.nodes if row["id"] == "route.py#status")
        node["effects"].append("network")
        node["entrypoint"]["name"] = "should not appear in any other snapshot"
        next(row for row in head.edges if row["path"] == "route.py")["line"] = 99
        next(row for row in head.unresolved if row["path"] == "route.py")["reason"] = "ambiguous"
        self.assertEqual(head_engine.snapshot_sources(head_sources), fresh.snapshot_sources(head_sources))
        self.assertEqual(head_engine.python.resolved_paths, ())
        self.assertEqual(live, self.engine.snapshot_sources(live_sources))
        self.assertEqual(self.engine.python.parsed_paths, ())
        self.assertEqual(self.engine.python.resolved_paths, ())

    def test_mixed_extraction_joins_python_and_closes_compiler_after_failure(self):
        python_started, typescript_started = Event(), Event()
        compiler = Mock()
        atlas = AtlasEngine(self.root, self.cache, ScanLimits(8192, 60), typescript=compiler)

        def parse(_):
            python_started.set()
            self.assertTrue(typescript_started.wait(5))
            raise ValueError("Python fixture failure")

        def compile_sources(_):
            self.assertTrue(python_started.wait(5))
            typescript_started.set()
            raise RuntimeError("TypeScript fixture failure")

        with patch.object(atlas.python, "extract", side_effect=parse):
            compiler.extract.side_effect = compile_sources
            with self.assertRaisesRegex(ValueError, "Python fixture failure"):
                atlas.snapshot_sources({"first.py": b"pass\n", "second.ts": b"export {};\n"})
        compiler.close.assert_called_once_with()

    def test_combined_projection_validates_once_and_standalone_delta_still_validates(self):
        first = self.engine.snapshot_sources({"main.py": b"def run(): return 1\n"})
        last = self.engine.snapshot_sources({"main.py": b"def run(): return 2\n"})
        plane = {"bindings": [], "steps": [], "deliverables": []}

        with patch.object(engine, "validate_atlas", wraps=engine.validate_atlas) as structure_validator, \
             patch.object(behavior, "validate_atlas", wraps=behavior.validate_atlas) as report_validator:
            report = behavior.project_behavior(first, last, "run", plane)
            structure_validator.assert_not_called()
            report_validator.assert_called_once_with(report)
            delta = graph_delta(first, last, run_id="run")
            structure_validator.assert_called_once_with(delta)

    def test_mixed_python_and_typescript_snapshot(self):
        node = os.environ.get("MODOT_ATLAS_NODE")
        compiler = os.environ.get("MODOT_ATLAS_COMPILER")
        if not (node and compiler):
            self.skipTest("Configure trusted MODOT_ATLAS_NODE and MODOT_ATLAS_COMPILER.")
        from atlas_core.ts_extractor import TypeScriptExtractor

        with TypeScriptExtractor(node, compiler) as ts:
            engine = AtlasEngine(self.root, self.cache, ScanLimits(8192, 20), typescript=ts)
            self.write("a.py", "def get():\n    return 1\n")
            self.write("util.ts", "export function value() { return 1; }\n")
            self.write("unrelated.ts", "export function unrelated() { return 9; }\n")
            self.write("main.ts", "import {value} from './util';\nexport function call() { return value(); }\n")
            first = engine.scan()
            self.write("util.ts", "export function value() { return 2; }\n")
            second = engine.scan(["util.ts"])
            self.assertEqual(engine.files_read, ("util.ts",))
            self.assertEqual(ts.parsed_paths, ("util.ts",))
            self.assertNotIn("unrelated.ts", ts.resolved_paths)
            report = graph_delta(first, second)
            self.assertTrue(any(edge["path"] == "main.ts" and edge["target"] == "util.ts#value"
                                and edge["kind"] == "call" for edge in report["codeGraph"]["edges"]))
            self.assertEqual({node["language"] for node in second.nodes}, {"python", "typescript"})
