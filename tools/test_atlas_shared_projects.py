"""Atlas project and annotation sharing across local host processes."""

from pathlib import Path
import os
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from atlas_preview_core.annotations import AnnotationStore
from atlas_preview_core.engine import ATLAS_GRAPH_VERSION, AtlasEngine, ScanLimits
from atlas_preview_core.graph import build_graph
from atlas_preview_core.shared_projects import SharedProjects, read_lock, shared_cache_root


class SharedProjectsTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory(prefix="atlas-shared-projects-")))
        self.root = self.temp / "项目"
        self.root.mkdir()
        self.cache = self.temp / "shared"
        self.store = SharedProjects(self.cache)

    def graph(self, root, source, *, white=""):
        engine = AtlasEngine(root, self.cache, ScanLimits(8192, 30))
        before = engine.snapshot_sources({})
        after = engine.snapshot_sources({"main.py": source.encode()})
        annotations = AnnotationStore(root, self.cache)
        if white:
            annotations.apply(
                [{"targetType": "file", "target": "main.py", "summary": white}],
                live_files=after.files, live_modules={},
            )
        return build_graph(before, after, annotations=annotations.load(), run_id="native-session")

    def test_default_cache_roots_and_overrides(self):
        local, configured = self.temp / "local", self.temp / "custom"
        with patch.dict(os.environ, {"LOCALAPPDATA": str(local), "MODOT_ATLAS_SHARED_CACHE": ""}):
            self.assertEqual(shared_cache_root(), local / "Modot-Atlas" / "shared-cache")
            with patch.dict(os.environ, {"MODOT_ATLAS_SHARED_CACHE": str(configured)}):
                self.assertEqual(shared_cache_root(), configured)
                self.assertEqual(shared_cache_root(self.cache), self.cache)
        self.assertEqual(self.store.list_projects(), [])
        self.assertFalse(self.cache.exists())

    def test_multi_host_publish_current_graph_and_keep_annotation(self):
        first = self.graph(self.root, "def first(): return 1\n", white="Codex 写的文件说明")
        first["runId"] = "one-host-only"
        first["timeline"] = {"batches": [{"id": "one-host-only"}]}
        entry = self.store.publish(self.root, first, host="codex", branch="main")
        self.assertEqual(self.store.metadata(entry["id"]), entry)
        self.assertEqual(self.store.list_projects(), [entry])
        preview = SharedProjects(self.cache).read(entry["id"])
        self.assertEqual(preview["project"], entry)
        self.assertNotIn("runId", preview["graph"])
        self.assertNotIn("runId", preview["graph"]["scope"])
        self.assertNotIn("timeline", preview["graph"])
        self.assertEqual(preview["graph"]["overview"]["files"][0]["summary"], "Codex 写的文件说明")
        self.assertEqual(
            SharedProjects(self.cache).publish(self.root, first, host="antigravity", branch="main"),
            entry,
        )

        next_graph = self.graph(self.root, "def changed(): return 2\n")
        second_entry = SharedProjects(self.cache).publish(self.root, next_graph, host="modot", branch="main")
        self.assertNotEqual(entry["revision"], second_entry["revision"])
        self.assertEqual(second_entry["host"], "modot")
        self.assertEqual(self.store.metadata(entry["id"]), second_entry)
        second = self.store.read(entry["id"])["graph"]
        self.assertTrue(any(node.get("name") == "changed" for node in second["symbols"]["nodes"]))
        self.assertEqual(AnnotationStore(self.root, self.cache).load()["files"]["main.py"]["summary"],
                         "Codex 写的文件说明")

    def test_catalog_still_previews_a_moved_directory(self):
        graph = self.graph(self.root, "def original(): return 1\n")
        entry = self.store.publish(self.root, graph, host="modot")
        self.root.rename(self.temp / "elsewhere")
        changed = self.store.metadata(entry["id"])
        self.assertFalse(changed["available"])
        self.assertEqual(self.store.read(entry["id"])["graph"]["overview"], graph["overview"])
        self.assertIsNone(self.store.read("../shared"))

    def test_pruning_preserves_lock_for_a_preview_already_opening(self):
        source = "def original(): return 1\n"
        (self.root / "main.py").write_text(source, encoding="utf-8")
        graph = {"version": ATLAS_GRAPH_VERSION, "overview": {}, "symbols": {}}
        entry = self.store.publish(self.root, graph, host="modot")
        moved = self.root.rename(self.temp / "elsewhere")
        lock = self.cache / entry["id"] / "shared-graph.lock"
        lock_inode = lock.stat().st_ino

        def prune_before_read_lock(path):
            # Another host prunes after the reader has located the package.
            self.assertEqual(SharedProjects(self.cache).prune_unavailable(), {"removed": 1, "remaining": 0})
            return read_lock(path)

        with patch("atlas_preview_core.shared_projects.read_lock", side_effect=prune_before_read_lock):
            self.assertIsNone(self.store.read(entry["id"]))
        self.assertEqual(lock.stat().st_ino, lock_inode)
        self.assertIsNone(self.store.read(entry["id"]))
        self.assertEqual((moved / "main.py").read_text(encoding="utf-8"), source)

    def test_stale_annotation_projection_cannot_replace_a_newer_graph(self):
        source = "def first(): return 1\n"
        notes = AnnotationStore(self.root, self.cache)
        previous_graph = self.graph(self.root, source, white="先前的白话")
        previous_notes, previous_signature = notes.snapshot()
        self.assertEqual(previous_notes["files"]["main.py"]["summary"], "先前的白话")
        old_entry = self.store.publish(
            self.root, previous_graph, host="codex", annotation_signature=previous_signature,
        )
        latest_graph = self.graph(self.root, source, white="另一宿主保存的新白话，应该保留")
        latest_notes, latest_signature = notes.snapshot()
        self.assertNotEqual(previous_signature, latest_signature)
        self.assertEqual(latest_notes["files"]["main.py"]["summary"], "另一宿主保存的新白话，应该保留")
        latest_entry = self.store.publish(
            self.root, latest_graph, host="modot", annotation_signature=latest_signature,
        )
        self.assertNotEqual(old_entry["revision"], latest_entry["revision"])

        self.assertIsNone(self.store.publish(
            self.root, previous_graph, host="codex", annotation_signature=previous_signature,
        ))
        saved = self.store.read(latest_entry["id"])
        self.assertEqual(saved["project"], latest_entry)
        self.assertEqual(saved["graph"]["overview"]["files"][0]["summary"], "另一宿主保存的新白话，应该保留")

    def test_same_repository_two_worktrees_remain_separate(self):
        executable = os.environ.get("HARNESS_GIT") or shutil.which("git")
        if not executable:
            self.skipTest("Git binary unavailable")
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_CONFIG_")}

        def git(*args):
            subprocess.run(
                [executable, "-C", str(self.root), "-c", "user.name=Atlas Tests",
                 "-c", "user.email=atlas-test@example.invalid", "-c", "commit.gpgsign=false",
                 "-c", "core.hooksPath=" + str(self.temp / "empty-hooks"), *args],
                env=env, capture_output=True, check=True,
            )

        git("init", "-q")
        git("commit", "--allow-empty", "-qm", "Test base")
        another = self.temp / "worktrees" / self.root.name
        git("worktree", "add", "--detach", str(another), "HEAD")
        graph_a = self.graph(self.root, "def in_first_worktree(): return 1\n", white="第一棵")
        graph_b = self.graph(another, "def in_second_worktree(): return 2\n", white="第二棵")
        entry_a = self.store.publish(self.root, graph_a, host="codex")
        entry_b = self.store.publish(another, graph_b, host="antigravity")
        self.assertEqual(entry_a["name"], entry_b["name"])
        self.assertNotEqual(entry_a["id"], entry_b["id"])
        self.assertEqual({entry["id"] for entry in self.store.list_projects()}, {entry_a["id"], entry_b["id"]})
        self.assertEqual(self.store.read(entry_a["id"])["graph"]["overview"]["files"][0]["summary"], "第一棵")
        self.assertEqual(self.store.read(entry_b["id"])["graph"]["overview"]["files"][0]["summary"], "第二棵")

    def test_two_processes_merge_annotation_updates(self):
        # Hold the first process after loading the old generation to put the second
        # update precisely in the read/modify/write window that lost notes before.
        worker = r"""
from pathlib import Path
from time import monotonic, sleep
import sys
from atlas_preview_core.annotations import AnnotationStore

root, cache, markers, name = sys.argv[1:]
markers = Path(markers)
class ObservedStore(AnnotationStore):
    def _load_locked(self):
        current = super()._load_locked()
        if name == 'first':
            (markers / 'loaded-first').touch()
            deadline = monotonic() + 12
            while not (markers / 'release').exists():
                if monotonic() >= deadline:
                    raise TimeoutError('First writer was not released.')
                sleep(.02)
        return current

(markers / ('started-' + name)).touch()
file = name + '.py'
ObservedStore(root, cache).apply(
    [{'targetType': 'file', 'target': file, 'summary': name + ' summary'}],
    live_files={file: 'a' * 64},
    live_modules={},
)
"""
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}

        def start(name):
            return subprocess.Popen(
                [sys.executable, "-B", "-c", worker, str(self.root), str(self.cache), str(self.temp), name],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )

        def wait_marker(filename, child):
            stop = monotonic() + 8
            while not (self.temp / filename).exists():
                if child.poll() is not None:
                    self.fail(child.communicate()[1].decode("utf-8", "replace"))
                if monotonic() >= stop:
                    self.fail(f"Could not observe {filename}")
                sleep(.02)

        children = []
        try:
            first = start("first")
            children.append(first)
            wait_marker("loaded-first", first)
            second = start("second")
            children.append(second)
            wait_marker("started-second", second)
            with self.assertRaises(subprocess.TimeoutExpired):
                second.wait(timeout=.25)
            (self.temp / "release").touch()
            for child in children:
                _, stderr = child.communicate(timeout=12)
                self.assertEqual(child.returncode, 0, stderr.decode("utf-8", "replace"))
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.communicate()
        self.assertEqual(
            {key: record["summary"] for key, record in AnnotationStore(self.root, self.cache).load()["files"].items()},
            {"first.py": "first summary", "second.py": "second summary"},
        )


if __name__ == "__main__":
    unittest.main()
