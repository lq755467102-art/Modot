"""Shared helpers for a comparison against the repository's local master."""

from difflib import unified_diff
from io import StringIO
import re


def local_master_revision(read_git):
    """Resolve master once and use the resulting object for subsequent reads."""
    result = read_git("rev-parse", "--verify", "--quiet", "--end-of-options", "refs/heads/master^{commit}")
    oid = result.strip()
    if not oid:
        return None
    if not re.fullmatch(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?", oid):
        raise ValueError("无法读取本地 master 版本。")
    return oid.decode("ascii")


def unified_source_diff(path, before, after):
    """Format a single text file; None represents an absent file."""
    old_label = "/dev/null" if before is None else f"a/{path}"
    new_label = "/dev/null" if after is None else f"b/{path}"
    old_lines = StringIO(before or "").readlines()
    new_lines = StringIO(after or "").readlines()
    lines = unified_diff(old_lines, new_lines, fromfile=old_label, tofile=new_label)
    text = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)
    return text or f"--- {old_label}\n+++ {new_label}\n"
