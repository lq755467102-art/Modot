"""Verify master comparisons use pinned, scoped local snapshots."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "atlas-core"), str(ROOT / "atlas-mcp")]

from atlas_core.engine import AtlasEngine, ScanLimits
from atlas_mcp.master_compare import comparison_diff, comparison_rows, master_snapshot


@unittest.skipUnless(shutil.which("git"), "requires local Git")
class AtlasMasterCompareTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory(prefix="atlas-master-"))
        self.root = Path(temporary) / "project"
        self.root.mkdir()
        self.git = shutil.which("git")
        self.engine = AtlasEngine(self.root, Path(temporary) / "cache", ScanLimits(4096, 20), code_only=True)
        self.git_run("init", "--initial-branch=master")
        self.write("changed file.py", "value = 'master'\n")
        self.write("removed.py", "old = 1\n")
        self.write("same.py", "same = 1\n")
        self.write("secrets/hidden.py", "excluded = 'synthetic master value'\n")
        self.write("notes.txt", "outside the code graph\n")
        self.git_run("add", "-f", "--", ".")
        self.git_run("commit", "-m", "Local master fixture")

    def git_run(self, *args):
        return subprocess.run(
            [self.git, "-C", str(self.root), "-c", "user.name=Atlas", "-c", "user.email=atlas@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
            capture_output=True, check=True, text=True, encoding="utf-8",
        ).stdout.strip()

    def write(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode("utf-8"))

    def diff(self, oid, base, head, path):
        return comparison_diff(self.git, self.root, oid, base, head, path, self.engine.limits.max_file_bytes)

    def test_working_copy_and_pinned_master_produce_scoped_file_diffs(self):
        initial = self.git_run("rev-parse", "refs/heads/master")
        self.git_run("switch", "-c", "feature")
        self.write("changed file.py", "value = 'new master candidate'\n")
        self.git_run("add", "--", "changed file.py")
        self.git_run("commit", "-m", "New commit on feature")
        replacement = self.git_run("rev-parse", "HEAD")
        self.write("changed file.py", "value = 'staged'\n")
        self.git_run("add", "--", "changed file.py")
        self.write("changed file.py", "value = 'working tree'\n")
        self.write("added.py", "added = 1")
        self.write("secrets/hidden.py", "excluded = 'synthetic working value'\n")
        self.write("notes.txt", "changed but outside the code graph\n")
        (self.root / "removed.py").unlink()
        status_before = self.git_run("status", "--porcelain=v1")

        oid, base = master_snapshot(self.git, self.engine)
        head = self.engine.scan()
        self.assertEqual(oid, initial)
        self.assertEqual(comparison_rows(base, head), [
            {"path": "added.py", "status": "A"},
            {"path": "changed file.py", "status": "M"},
            {"path": "removed.py", "status": "D"},
        ])

        self.git_run("update-ref", "refs/heads/master", replacement)
        changed = self.diff(oid, base, head, "changed file.py")
        self.assertEqual(changed["path"], "changed file.py")
        self.assertIn("-value = 'master'\n+value = 'working tree'\n", changed["text"])
        self.assertNotIn("staged", changed["text"])
        added = self.diff(oid, base, head, "added.py")["text"]
        self.assertTrue(added.startswith("--- /dev/null\n+++ b/added.py\n"))
        self.assertIn("+added = 1\n\\ No newline at end of file\n", added)
        deleted = self.diff(oid, base, head, "removed.py")["text"]
        self.assertTrue(deleted.startswith("--- a/removed.py\n+++ /dev/null\n"))
        self.assertIn("-old = 1\n", deleted)
        self.assertEqual(self.git_run("status", "--porcelain=v1"), status_before)
        for path in ("notes.txt", "same.py", "secrets/hidden.py", "../outside.py"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "未列入"):
                self.diff(oid, base, head, path)

    def test_no_master_fallback_to_tag_or_remote_tracking_ref(self):
        oid = self.git_run("rev-parse", "HEAD")
        self.git_run("branch", "-m", "feature")
        self.git_run("tag", "master")
        self.git_run("update-ref", "refs/remotes/origin/master", oid)
        with self.assertRaisesRegex(ValueError, "没有本地 master"):
            master_snapshot(self.git, self.engine)

    def test_stale_working_bytes_and_reappearing_deleted_file_are_rejected(self):
        oid, base = master_snapshot(self.git, self.engine)
        self.assertEqual(comparison_rows(base, self.engine.scan()), [])
        self.write("changed file.py", "value = 'earlier'\n")
        (self.root / "removed.py").unlink()
        head = self.engine.scan()
        self.write("changed file.py", "value = 'later'\n")
        self.write("removed.py", "old = 1\n")
        for path in ("changed file.py", "removed.py"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "工作树不一致"):
                self.diff(oid, base, head, path)

    def test_crlf_working_copy_matches_lf_git_blob_without_false_changes(self):
        _, base = master_snapshot(self.git, self.engine)
        # Simulate Windows core.autocrlf checkout: rewrite unchanged tracked files with CRLF.
        for name in ("same.py", "changed file.py", "removed.py"):
            raw = (self.root / name).read_bytes()
            (self.root / name).write_bytes(raw.replace(b"\n", b"\r\n"))
        head = self.engine.scan()
        self.assertEqual([], comparison_rows(base, head))
        self.assertEqual(base.files, head.files)


if __name__ == "__main__":
    unittest.main()
