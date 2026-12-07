"""Checks that the offline acceptance runner cannot mistake no execution for a pass."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.accept_agent_first import runtime_provenance


RUNNER = Path(__file__).with_name("accept_agent_first.py").resolve()


class AcceptanceEntryPointTests(unittest.TestCase):
    def test_atlas_runtime_provenance_records_explicit_values_and_missing_settings(self):
        configured = {"MODOT_ATLAS_NODE": "trusted node path",
                      "MODOT_ATLAS_COMPILER": "trusted compiler path"}
        self.assertEqual(runtime_provenance(configured)["atlas"], {
            **configured, "MODOT_ATLAS_ELECTRON": None,
        })
        electron = {"MODOT_ATLAS_ELECTRON": "trusted electron path"}
        self.assertEqual(runtime_provenance({**configured, **electron})["atlas"],
                         {**configured, **electron})

    def run_worker(self, source):
        with tempfile.TemporaryDirectory(prefix="acceptance-worker-") as tmp:
            Path(tmp, "runner_fixture.py").write_text(source, encoding="utf8")
            return self.invoke(tmp, "runner_fixture")

    def invoke(self, directory, module, *extra):
        env = dict(os.environ, PYTHONPATH=str(directory), PYTHONIOENCODING="utf8")
        result = subprocess.run(
            [sys.executable, "-B", str(RUNNER), "--worker", module, *map(str, extra)],
            capture_output=True,
            text=True,
            encoding="utf8",
            env=env,
            timeout=20,
        )
        counts = [
            json.loads(line.removeprefix("TEST_COUNTS="))
            for line in result.stdout.splitlines()
            if line.startswith("TEST_COUNTS=")
        ]
        self.assertEqual(len(counts), 1, result.stderr + result.stdout)
        return result, counts[0]

    def test_worker_counts_a_pass_and_a_skip(self):
        result, counts = self.run_worker(
            """
import unittest

class Fixture(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(2 + 2, 4)

    @unittest.skip("fixture skip")
    def test_skip(self):
        pass
"""
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(counts, dict(discovered=2, started=2, executed=1, skipped=1, duplicates=0))
        self.assertIn("fixture skip", result.stdout)

    def test_worker_refuses_an_empty_suite_and_a_load_failure(self):
        result, counts = self.run_worker("pass\n")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(counts, dict(discovered=0, started=0, executed=0, skipped=0, duplicates=0))
        self.assertIn("No test cases executed", result.stderr)
        for source in ("raise ImportError('fixture load error')\n",
                       "import unittest\nraise unittest.SkipTest('fixture load error')\n"):
            with self.subTest(source=source):
                result, counts = self.run_worker(source)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(counts, dict(discovered=None, started=0, executed=0, skipped=0, duplicates=0))
                self.assertIn("fixture load error", result.stderr)

    def test_collection_deduplicates_imports_and_keeps_distinct_inherited_cases(self):
        with tempfile.TemporaryDirectory(prefix="acceptance-collection-") as tmp:
            directory = Path(tmp)
            collection = directory / "collected-test-ids.json"
            collection.write_text("[]", encoding="utf8")
            (directory / "base_case.py").write_text(
                "import unittest\nclass Base(unittest.TestCase):\n    def test_shared(self): pass\n",
                encoding="utf8",
            )
            (directory / "child_case.py").write_text(
                "from base_case import Base\nAlias = Base\nclass Child(Base):\n    def test_own(self): pass\n",
                encoding="utf8",
            )
            (directory / "import_only.py").write_text("from base_case import Base\n", encoding="utf8")
            plan = ("--collection", collection)

            first, first_counts = self.invoke(directory, "base_case", *plan)
            second, second_counts = self.invoke(directory, "child_case", *plan)
            third, third_counts = self.invoke(directory, "import_only", *plan)

            self.assertEqual([result.returncode for result in (first, second, third)], [0, 0, 0])
            self.assertEqual(first_counts, dict(discovered=1, started=1, executed=1, skipped=0, duplicates=0))
            self.assertEqual(second_counts, dict(discovered=2, started=2, executed=2, skipped=0, duplicates=2))
            self.assertEqual(third_counts, dict(discovered=0, started=0, executed=0, skipped=0, duplicates=1))
            self.assertEqual(json.loads(collection.read_text("utf8")),
                             ["base_case.Base.test_shared", "child_case.Child.test_own", "child_case.Child.test_shared"])
