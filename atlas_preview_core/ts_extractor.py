"""Incremental TypeScript Compiler API worker for an approved source snapshot."""

import json
import os
from pathlib import Path
import subprocess

from .boundaries import is_excluded, project_path_parts


_SOURCE_SUFFIXES = frozenset({".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"})
_CONFIG_FILES = frozenset({"tsconfig.json", "jsconfig.json", "package.json"})
_OUTPUT_KEYS = ("nodes", "edges", "unresolved")


class TypeScriptExtractionError(RuntimeError):
    """The trusted extractor failed to produce a complete reply."""


def accepts_source(name):
    path = Path(name)
    return path.suffix.lower() in _SOURCE_SUFFIXES or path.name in _CONFIG_FILES


class TypeScriptExtractor:
    """Reconcile one virtual project with a trusted stable compiler.

    The worker admits TypeScript >=5.8.3,<6.1.0 with the required Compiler API.
    It reports its startup check before receiving any source text.
    """

    def __init__(self, node_path, compiler_path, *, electron=False):
        self.node = Path(node_path).resolve(strict=True)
        self.electron = electron or self.node.name.casefold() in {"electron", "electron.exe"}
        compiler = Path(compiler_path).resolve(strict=True)
        self.compiler = (compiler / "typescript.js" if compiler.is_dir() else compiler).resolve(strict=True)
        self._worker = None
        self._sources = {}
        self.parsed_paths = ()
        self.resolved_paths = ()

    def _start(self):
        env = os.environ.copy()
        env.pop("NODE_OPTIONS", None)
        env.pop("NODE_PATH", None)
        if self.electron:
            env["ELECTRON_RUN_AS_NODE"] = "1"
        return subprocess.Popen(
            [str(self.node), str(Path(__file__).with_name("ts_extract.cjs")), str(self.compiler)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def extract(self, sources):
        current = {}
        for path, source in sources.items():
            if not project_path_parts(path) or is_excluded(path) or not accepts_source(path):
                raise ValueError(f"Unexpected compiler input: {path}")
            if not isinstance(source, str):
                raise TypeError("TypeScript source snapshots contain text.")
            current[path] = source

        update = {
            "changed": {path: current[path] for path in sorted(current) if self._sources.get(path) != current[path]},
            "removed": sorted(self._sources.keys() - current.keys()),
        }
        try:
            if self._worker is None:
                self._worker = self._start()
                if self._read_reply().get("ready") is not True:
                    raise TypeScriptExtractionError("TypeScript worker returned an invalid startup response.")
            assert self._worker.stdin is not None
            self._worker.stdin.write(json.dumps(update) + "\n")
            self._worker.stdin.flush()
            reply = self._read_reply()
            if not all(isinstance(reply.get(key), list) for key in (*_OUTPUT_KEYS, "parsedPaths", "resolvedPaths")):
                raise TypeScriptExtractionError("TypeScript worker returned an invalid response.")
        except (OSError, ValueError, TypeScriptExtractionError):
            self.close()
            raise

        self._sources = current
        self.parsed_paths = tuple(reply["parsedPaths"])
        self.resolved_paths = tuple(reply["resolvedPaths"])
        return {key: reply[key] for key in _OUTPUT_KEYS}

    def _read_reply(self):
        assert self._worker is not None and self._worker.stdout is not None
        message = self._worker.stdout.readline()
        if not message:
            raise TypeScriptExtractionError("TypeScript worker exited without a response.")
        try:
            reply = json.loads(message)
        except ValueError as error:
            raise TypeScriptExtractionError("TypeScript worker returned invalid JSON.") from error
        if not isinstance(reply, dict):
            raise TypeScriptExtractionError("TypeScript worker returned an invalid response.")
        if "error" in reply:
            raise TypeScriptExtractionError(reply["error"])
        return reply

    def close(self):
        worker, self._worker = self._worker, None
        self._sources = {}
        self.parsed_paths = ()
        self.resolved_paths = ()
        if worker is None:
            return
        if worker.stdin is not None:
            try:
                worker.stdin.close()
            except OSError:
                pass
        try:
            worker.wait(timeout=2)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()
        if worker.stdout is not None:
            worker.stdout.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
