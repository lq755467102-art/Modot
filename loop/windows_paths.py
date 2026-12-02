"""Adapt Windows paths at filesystem calls while keeping normal path identities."""

import os
from pathlib import Path

_DIRECTORY_LIMIT = 248


def io_path(path, *, tree=False):
    """Use an extended absolute path for long paths and directory traversal.

    Callers check ownership and scope with logical paths. A short directory
    traversed recursively can still contain descendants beyond the limit.
    """
    path = Path(path)
    if os.name != "nt" or str(path).startswith(("\\\\?\\", "\\\\.\\")):
        return path
    absolute = os.path.abspath(path)
    if not tree and len(absolute.encode("utf-16-le", "surrogatepass")) < 2 * _DIRECTORY_LIMIT:
        return path
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


def resolve_path(path, *, strict=False):
    """Resolve an existing or prospective path and return its logical spelling."""
    from .authority_paths import normalized

    resolved = io_path(path).resolve(strict=strict)
    logical = normalized(resolved)
    # A volume GUID has no unprefixed absolute spelling.
    return logical if logical.is_absolute() else resolved
