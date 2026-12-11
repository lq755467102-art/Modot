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


def symbol_unified_diff(path, before, after, before_range=None, after_range=None):
    """Produce a unified diff scoped specifically to one symbol's before/after line ranges."""
    old_label = "/dev/null" if before is None or before_range is None else f"a/{path}"
    new_label = "/dev/null" if after is None or after_range is None else f"b/{path}"
    old_all = StringIO(before or "").readlines()
    new_all = StringIO(after or "").readlines()

    def _slice(lines, span):
        if not span:
            return [], 1
        start = max(1, int(span[0]))
        end = max(start, int(span[1]))
        return lines[start - 1:end], start

    old_slice, old_start = _slice(old_all, before_range if before is not None else None)
    new_slice, new_start = _slice(new_all, after_range if after is not None else None)
    raw = list(unified_diff(old_slice, new_slice, fromfile=old_label, tofile=new_label, n=3))
    if not raw:
        return f"--- {old_label}\n+++ {new_label}\n"

    # Shift relative hunk headers back to exact 1-based file line numbers.
    hunk_re = re.compile(r"^@@ -(\d+)(,\d+)? \+(\d+)(,\d+)? @@(.*)$")
    out = []
    for line in raw:
        match = hunk_re.match(line.rstrip("\r\n"))
        if match:
            o_num = int(match.group(1))
            o_cnt = match.group(2) or ""
            n_num = int(match.group(3))
            n_cnt = match.group(4) or ""
            tail = match.group(5) or ""
            o_adj = o_num + (old_start - 1) if o_num > 0 else 0
            n_adj = n_num + (new_start - 1) if n_num > 0 else 0
            out.append(f"@@ -{o_adj}{o_cnt} +{n_adj}{n_cnt} @@{tail}\n")
        else:
            out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(out)
