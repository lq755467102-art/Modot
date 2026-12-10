"""Shared read-only Git subprocess helper for Atlas MCP adapters."""

import os
import subprocess

from . import ServiceError


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_GIT_ROUTE = frozenset({
    "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX", "GIT_NAMESPACE",
})


def run_git(git, cwd, *args, local_only=False, timeout=None, error_message="无法启动 Git。"):
    """Run Git rooted explicitly at cwd without inherited repository routing."""
    env = {key: value for key, value in os.environ.items() if key.upper() not in _GIT_ROUTE}
    cmd = [str(git), "--no-optional-locks"]
    if local_only:
        cmd.append("--no-replace-objects")
        env["GIT_NO_LAZY_FETCH"] = "1"
        env["GIT_ALLOW_PROTOCOL"] = ""
    cmd.extend(["-C", str(cwd), *args])
    try:
        return subprocess.run(
            cmd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ServiceError(error_message) from error
