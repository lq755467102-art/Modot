"""Validate gflow's test command modes using a local Git repository."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


GFLOW = Path(__file__).resolve().parents[1] / "bin" / "gflow.py"


class GflowTestArgv(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="gflow 检查 ")
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        origin = cls.root / "origin"
        origin.mkdir()
        cls.work = cls.root / "work tree"
        cls.probe = cls.root / "参数 probe.py"
        cls.probe.write_text(
            "import json, sys\n"
            "args = sys.argv[1:]\n"
            "if args == ['exit7']:\n"
            "    sys.exit(7)\n"
            "if args == ['echo-stdin']:\n"
            "    print(sys.stdin.read().strip())\n"
            "else:\n"
            "    print(json.dumps(args))\n",
            encoding="utf-8",
        )
        config = cls.root / "empty.gitconfig"
        config.touch()
        cls.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        cls.env.update(
            GIT_ALLOW_PROTOCOL="file",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=str(config),
            PYTHONIOENCODING="utf-8",
        )
        cls.git(origin, "init", "--initial-branch=main")
        cls.git(origin, "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "--allow-empty", "-m", "base")
        cls.git(cls.root, "clone", "--", str(origin), str(cls.work))
        cls.git(cls.work, "switch", "-c", "agent/test-argv")

    @classmethod
    def git(cls, cwd, *args):
        git = cls.env.get("HARNESS_GIT") or "git"
        return subprocess.run([git, *args], cwd=cwd, env=cls.env, check=True,
                              capture_output=True, timeout=30)

    def finish(self, *args):
        return subprocess.run(
            [sys.executable, str(GFLOW), "--cwd", str(self.work), "finish", *args],
            cwd=self.root, env=self.env, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30,
        )

    def test_parameters_arrive_unchanged(self):
        values = ["two words", "中文", 'say "hi"', "trailing\\", "", "a|b", ">",
                  "never-created.txt", "--flag", "--", "--push", "--test"]
        result = self.finish("--test-argv", sys.executable, str(self.probe), *values)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(json.dumps(values), result.stdout.splitlines())
        self.assertFalse((self.work / "never-created.txt").exists())

    def test_legacy_quotes_pipeline_and_redirection(self):
        executable_and_script = f'"{sys.executable}" "{self.probe}"'
        result = self.finish(
            "--test",
            f'{executable_and_script} "two words" "a|b" | '
            f'{executable_and_script} echo-stdin > "legacy result.txt"',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = self.work / "legacy result.txt"
        self.assertEqual(json.loads(output.read_text(encoding="utf-8")), ["two words", "a|b"])

    def test_nonzero_exit_and_launch_failure_return_four(self):
        failed = self.finish("--test-argv", sys.executable, str(self.probe), "exit7")
        self.assertEqual(failed.returncode, 4, failed.stderr)
        self.assertIn("rc=7", failed.stderr)
        missing = self.finish("--test-argv", str(self.root / "missing-program"))
        self.assertEqual(missing.returncode, 4, missing.stderr)

    def test_invalid_cli_keeps_failing_at_argument_parsing(self):
        for args in [
            ["--test-argv"],
            ["--test-argv", ""],
            ["--test", "echo old", "--test-argv", sys.executable],
            ["--typo", "--test-argv", sys.executable, "--", "--child"],
        ]:
            with self.subTest(args=args):
                result = self.finish(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("usage:", result.stderr)
                self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
