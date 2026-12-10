"""Compare scoped working-copy source with a pinned local master commit."""

from hashlib import sha256
from pathlib import Path
import re
import subprocess

from atlas_preview_core.boundaries import checked_path, is_excluded, open_source, project_root
from atlas_preview_core.engine import _source_text, source_digest
from atlas_preview_core.git_compare import local_master_revision, unified_source_diff

from .git_cli import run_git


def _git(git, root, *args):
    return run_git(git, root, *args, local_only=True, error_message="无法启动 Git 来读取本地 master。")


def master_snapshot(git, engine):
    """Resolve the branch once so all later reads use the same Git object."""
    def read_git(*args):
        result = _git(git, engine.root, *args)
        if result.returncode not in (0, 1):
            raise ValueError("无法读取本地 master 版本。")
        return result.stdout

    revision = local_master_revision(read_git)
    if revision is None:
        raise ValueError("当前仓库没有本地 master 分支。")
    try:
        return revision, engine.git_snapshot(revision, git, local_only=True)
    except subprocess.CalledProcessError as error:
        raise ValueError("无法从本地 Git 对象读取 master 对照版本。") from error


def comparison_rows(base, head):
    """Collect changed files from the same scoped inputs as the graph."""
    if base.project_root != head.project_root:
        raise ValueError("比较的两个版本不属于同一工作树。")
    rows = []
    for path in sorted(base.files.keys() | head.files.keys()):
        before, after = base.files.get(path), head.files.get(path)
        if before == after or is_excluded(path):
            continue
        status = "A" if before is None else "D" if after is None else "M"
        rows.append({"path": path, "status": status})
    return rows


def _read_master(git, root, revision, path, fingerprint):
    result = _git(git, root, "cat-file", "blob", f"{revision}:{path}")
    if result.returncode or source_digest(result.stdout) != fingerprint:
        raise ValueError("无法读取与对照版本一致的 master 文件。")
    return result.stdout


def _read_working(root, path, fingerprint, byte_limit):
    if fingerprint is None:
        try:
            checked_path(root, path)
        except (FileNotFoundError, NotADirectoryError):
            return b""
        except (OSError, ValueError) as error:
            raise ValueError("当前文件与对照时的工作树不一致，请刷新后重试。") from error
        raise ValueError("当前文件与对照时的工作树不一致，请刷新后重试。")

    try:
        with open_source(root, path) as stream:
            data = stream.read(byte_limit + 1)
    except (OSError, ValueError) as error:
        raise ValueError("无法读取对照时的工作树文件，请刷新后重试。") from error
    if len(data) > byte_limit or source_digest(data) != fingerprint:
        raise ValueError("当前文件与对照时的工作树不一致，请刷新后重试。")
    return data


def comparison_diff(git, root, master_oid, base, head, path, byte_limit):
    """Read a listed file only, reground its fingerprint, and produce its unified diff."""
    root = project_root(root)
    if Path(base.project_root) != root or Path(head.project_root) != root:
        raise ValueError("比较的两个版本不属于当前工作树。")
    before, after = base.files.get(path), head.files.get(path)
    if before == after or is_excluded(path):
        raise ValueError("该文件未列入当前对照的变更。")
    if not isinstance(master_oid, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", master_oid):
        raise ValueError("master 对照版本不可用。")

    working = _read_working(root, path, after, byte_limit)
    master = _read_master(git, root, master_oid, path, before) if before is not None else b""
    suffix = Path(path).suffix.casefold()
    old_text = (_source_text(master, suffix) or "") if before is not None else None
    new_text = (_source_text(working, suffix) or "") if after is not None else None
    return {"path": path, "text": unified_source_diff(path, old_text, new_text)}
