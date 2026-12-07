"""Current clean-checkout offline regression. Never reads personal model config.

Run with the project's Python dependencies installed, or pass the trusted staging
directories in HARNESS_TEST_DEPENDENCIES (os.pathsep-separated). Each module gets
its own interpreter; reports are outside the source tree by default.
"""

from __future__ import annotations
import argparse
import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
COUNTS_PREFIX = "TEST_COUNTS="
COUNT_KEYS = ("discovered", "started", "executed", "skipped", "duplicates")
ATLAS_RUNTIME_VARIABLES = ("MODOT_ATLAS_NODE", "MODOT_ATLAS_ELECTRON", "MODOT_ATLAS_COMPILER")
MANUAL_MODULES = {
    "tools.test_receipt_live": "real model and Electron",
    "tools.test_selected_baseline": "requires --core",
    "tools.test_selected_p2_handoff": "requires --core",
    "tools.test_selected_p2_scope": "requires --core",
}


def collect_unique(suite, seen):
    """Select each concrete unittest ID once, including across worker processes."""
    from unittest import TestSuite

    selected = []
    duplicates = 0

    def collect(items):
        nonlocal duplicates
        for case in items:
            if isinstance(case, TestSuite):
                collect(case)
                continue
            ident = case.id()
            if ident in seen:
                duplicates += 1
            else:
                seen.add(ident)
                selected.append(case)

    collect(suite)
    return TestSuite(selected), duplicates


def worker(module, collection=None):
    sys.path.insert(0, str(ROOT))
    for directory in os.environ.get("HARNESS_TEST_DEPENDENCIES", "").split(os.pathsep):
        if directory:
            sys.path.append(str(Path(directory).resolve(strict=True)))
    import ipaddress

    # Test-side guard only, not an OS sandbox or a product capability.
    def audit(event, args):
        if event == "socket.connect":
            address = args[1]
            if isinstance(address, tuple):
                host = address[0]
                try:
                    local = ipaddress.ip_address(host).is_loopback
                except ValueError:
                    local = host == "localhost"
                if not local:
                    raise RuntimeError(
                        "Offline regression refused a non-loopback connection"
                    )

    sys.addaudithook(audit)
    import unittest

    class ExecutionResult(unittest.TextTestResult):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.current_test = None
            self.executed = 0

        def startTest(self, test):
            super().startTest(test)
            self.current_test = test
            self.executed += 1

        def stopTest(self, test):
            self.current_test = None
            super().stopTest(test)

        def addSkip(self, test, reason):
            super().addSkip(test, reason)
            if test is self.current_test:
                self.executed -= 1

    loader = unittest.TestLoader()
    try:
        suite = loader.loadTestsFromName(module)
    except Exception as error:
        # Import-time SkipTest also lands here. Only the explicit catalog
        # controls which modules are separate from offline acceptance.
        loader.errors.append(f"Could not load {module}: {type(error).__name__}: {error}")
    if loader.errors:
        print("\n".join(loader.errors), file=sys.stderr)
        print(COUNTS_PREFIX + json.dumps(dict(discovered=None, started=0, executed=0, skipped=0, duplicates=0)))
        return 1

    seen = set(json.loads(collection.read_text(encoding="utf8"))) if collection else set()
    suite, duplicates = collect_unique(suite, seen)
    discovered = suite.countTestCases()
    if collection and discovered:
        # Workers run serially. Claim the IDs before running so a stopped
        # worker cannot cause the same case to be scheduled a second time.
        temporary = collection.with_suffix(".tmp")
        temporary.write_text(json.dumps(sorted(seen)) + "\n", encoding="utf8")
        temporary.replace(collection)
    if not discovered and duplicates:
        counts = dict(discovered=0, started=0, executed=0, skipped=0, duplicates=duplicates)
        print(COUNTS_PREFIX + json.dumps(counts))
        print("All discovered tests are already in the acceptance plan")
        return 0

    result = unittest.TextTestRunner(verbosity=2, resultclass=ExecutionResult).run(suite)
    counts = dict(discovered=discovered, started=result.testsRun,
                  executed=result.executed, skipped=len(result.skipped), duplicates=duplicates)
    print(COUNTS_PREFIX + json.dumps(counts))
    if result.skipped:
        print("SKIPPED_TESTS=" + json.dumps([(str(test), reason) for test, reason in result.skipped]))
    if not result.executed:
        print("No test cases executed", file=sys.stderr)
    return 0 if result.executed and result.wasSuccessful() and not result.skipped else 1


def runtime_provenance(env):
    """Record the runner's tools, sandbox Python candidate and explicit Atlas runtime settings."""
    git_override = env.get("HARNESS_GIT")
    git_path = shutil.which(git_override or "git", path=env.get("PATH"))
    sandbox = {"source": "unavailable", "root": None}
    for bundled in (ROOT / "desktop" / "python", ROOT.parent / "python"):
        if (bundled / "python.exe").is_file():
            sandbox = {"source": "bundled", "root": str(bundled.resolve())}
            break
    else:
        configured = env.get("HARNESS_SANDBOX_PYTHON_ROOT")
        if configured:
            path = Path(configured)
            if (path / "python.exe").is_file() and (path / "Lib" / "os.py").is_file():
                sandbox = {"source": "HARNESS_SANDBOX_PYTHON_ROOT", "root": str(path)}
            else:
                sandbox["requestedRoot"] = str(path)
    return dict(
        python={"executable": str(Path(sys.executable).resolve()), "version": sys.version.split()[0]},
        git={"source": "HARNESS_GIT" if git_override else "PATH",
             "executable": str(Path(git_path).resolve()) if git_path else None},
        sandboxPython=sandbox,
        atlas={name: env.get(name) or None for name in ATLAS_RUNTIME_VARIABLES},
    )


def read_counts(log):
    for line in reversed(log.read_text(encoding="utf8", errors="replace").splitlines()):
        if line.startswith(COUNTS_PREFIX):
            return json.loads(line[len(COUNTS_PREFIX):])
    return dict.fromkeys(COUNT_KEYS)


def write_report(out, results, planned, manual, runtime, preflight):
    totals = {key: sum(row["testCounts"][key] or 0 for row in results) for key in COUNT_KEYS}
    complete = bool(planned) and len(results) == planned and all(
        value is not None for row in results for value in row["testCounts"].values()
    )
    report = dict(
        kind="offline-regression",
        modules=results,
        plannedModules=planned,
        manualModules=manual,
        runtime=runtime,
        preflightExitCode=preflight,
        testCounts=totals,
        countsComplete=complete,
        realModelCalls=0,
        humanExperience="not-assessed",
    )
    (out / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")


def main():
    parser = argparse.ArgumentParser(
        description="Run offline acceptance with local test fixtures.",
        epilog=("For Atlas coverage, set MODOT_ATLAS_NODE to Node or Electron, "
                "MODOT_ATLAS_ELECTRON to Electron (or use Electron for MODOT_ATLAS_NODE), "
                "and MODOT_ATLAS_COMPILER to typescript.js or its containing directory. "
                "Use trusted local paths."),
    )
    parser.add_argument("--worker")
    parser.add_argument("--collection", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.worker:
        return worker(args.worker, args.collection)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = (args.out or ROOT.parent / "acceptance" / ("full-" + stamp)).resolve()
    out.mkdir(parents=True, exist_ok=False)
    fixture_home = out / "isolated-home"
    fixture_home.mkdir()
    empty = fixture_home / "empty-gitconfig"
    empty.write_text("", encoding="utf8")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("HARNESS_", "PYTHON", "GIT_CONFIG_"))
    }
    deps = os.environ.get("HARNESS_TEST_DEPENDENCIES", "")
    env.update(
        HARNESS_TEST_DEPENDENCIES=deps,
        PYTHONNOUSERSITE="1",
        PYTHONPATH=os.pathsep.join([str(ROOT), deps]) if deps else str(ROOT),
        PYTHONIOENCODING="utf-8",
        HARNESS_DATA=str(fixture_home / "data"),
        HARNESS_MODELS=str(fixture_home / "no-models.json"),
        HARNESS_CREDS=str(fixture_home / "no-credentials.env"),
        HARNESS_HOOKS=str(fixture_home / "no-hooks.json"),
        HARNESS_BASELINE_HITS=str(fixture_home / "hits.jsonl"),
        HARNESS_BASE_URL="http://127.0.0.1:9/v1",
        HARNESS_API_KEY="",
        HARNESS_MODEL="offline-unconfigured",
        HARNESS_PROXY="",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=str(empty),
    )
    for name in ("HARNESS_GIT", "HARNESS_PYTHON"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    sandbox_root = os.environ.get("HARNESS_SANDBOX_PYTHON_ROOT")
    if sandbox_root:
        env["HARNESS_SANDBOX_PYTHON_ROOT"] = str(Path(sandbox_root).resolve())
    runtime = runtime_provenance(env)
    print("RUNTIME=" + json.dumps(runtime), flush=True)
    unset_atlas = [name for name, value in runtime["atlas"].items() if value is None]
    if unset_atlas:
        print("Atlas runtime settings not supplied: " + ", ".join(unset_atlas) + ". See --help.",
              file=sys.stderr, flush=True)
    modules, manual = [], []
    for path in sorted((ROOT / "tools").glob("test_*.py")):
        module = "tools." + path.stem
        if module in MANUAL_MODULES:
            manual.append(dict(module=module, reason=MANUAL_MODULES[module]))
        else:
            modules.append(module)
    collection = out / "collected-test-ids.json"
    collection.write_text("[]\n", encoding="utf8")
    results = []
    # Fail rather than silently skipping native/image/document capabilities.
    check = "import winpty,debugpy,PIL,pypdf;print('all-required-dependencies-present')"
    preflight = subprocess.run([sys.executable, "-c", check], cwd=ROOT, env=env).returncode
    write_report(out, results, len(modules), manual, runtime, preflight)
    if preflight:
        return 1
    if not modules:
        print("No test modules discovered", file=sys.stderr)
        return 1
    for module in modules:
        start = time.monotonic()
        log = out / (module.split(".")[-1] + ".log")
        with log.open("w", encoding="utf8") as stream:
            try:
                run = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--worker", module,
                     "--collection", str(collection)],
                    cwd=ROOT,
                    env=env,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    timeout=1200,
                    creationflags=0x08000000 if os.name == "nt" else 0,
                )
                code = run.returncode
            except subprocess.TimeoutExpired:
                code = 124
        counts = read_counts(log)
        already_collected = counts["discovered"] == 0 and (counts["duplicates"] or 0) > 0
        if code == 0 and not (counts["executed"] or already_collected):
            code = 1
        result = dict(
            module=module,
            exitCode=code,
            seconds=round(time.monotonic() - start, 3),
            log=log.name,
            testCounts=counts,
        )
        results.append(result)
        write_report(out, results, len(modules), manual, runtime, preflight)
        print(json.dumps(result), flush=True)
    if not any(row["testCounts"]["executed"] for row in results):
        print("No test cases executed", file=sys.stderr)
        return 1
    return 1 if any(r["exitCode"] for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
