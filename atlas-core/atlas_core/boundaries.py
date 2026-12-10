"""File scope and project rule loading shared by all Atlas hosts."""

from contextlib import contextmanager
from dataclasses import dataclass
import json
import ntpath
import os
from pathlib import Path
import stat

from .contracts import ContractError, validate_boundary_config


CONFIG_NAME = "atlas.boundaries.json"
DEFAULT_RULES = {
    "sensitive_direct_dependency": "新增对敏感凭据或登录态代码的直连",
    "readonly_side_effect": "只读业务步骤存在写入或对外调用",
    "orphan_export": "新增导出未发现接入",
    "unwired_step": "业务步骤缺少对应代码接线",
    "stale_verification": "核验后锚定代码或下游依赖发生变化",
}
_IGNORED = frozenset({
    ".git", ".hg", ".svn", "node_modules", "dist", "__pycache__",
    "credentials", "secrets", "api-token", "api_token", "id_rsa", "id_dsa",
    "id_ecdsa", "id_ed25519", "credentials.json", "secrets.json", "token.json",
    "private-key.json", ".netrc", "_netrc", ".git-credentials", ".npmrc",
    ".pypirc", ".dockercfg", ".dockerconfigjson",
})
_PRIVATE_SUFFIXES = frozenset({".pem", ".key", ".pfx", ".p12", ".ppk", ".jks", ".kdbx"})
_CREDENTIAL_DATA = frozenset({".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env", ".txt", ".xml", ".properties"})
_CREDENTIAL_STEMS = frozenset({"credential", "credentials", "secret", "secrets", "private-key", "private_key"})


class BoundaryError(ValueError):
    """The configured path or a source input failed the scope check."""


def project_path_parts(relative):
    """Accept only portable project-relative paths with no alias components."""
    if relative == ".":
        return ()
    if not isinstance(relative, str) or not relative or "\\" in relative or ntpath.splitdrive(relative)[0]:
        raise BoundaryError("Use a project-relative path separated by '/'.")
    parts = tuple(relative.split("/"))
    if any(
        not part or part in {".", ".."} or part.endswith((".", " "))
        or any(char in '<>:"|?*' or ord(char) < 32 for char in part)
        or getattr(ntpath, "isreserved", lambda name: False)(part)
        for part in parts
    ):
        raise BoundaryError(f"Invalid project-relative path: {relative}")
    return parts


def is_excluded(relative):
    for part in project_path_parts(relative):
        name = part.casefold()
        suffix = Path(name).suffix
        stem = name.removesuffix(suffix)
        if name in _IGNORED or name.startswith(".env") or suffix in _PRIVATE_SUFFIXES:
            return True
        if suffix in _CREDENTIAL_DATA and (
            stem.split(".", 1)[0] in _CREDENTIAL_STEMS
            or stem.startswith(("service-account", "service_account"))
        ):
            return True
    return False


def is_link(info):
    """Reject Windows junctions and other reparse points as well as symlinks."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def project_root(value):
    try:
        root = Path(value).resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as error:
        raise BoundaryError("Project root is unavailable.") from error
    if not root.is_dir():
        raise BoundaryError("Project root must be a directory.")
    return root


def checked_path(root, relative, *, missing_ok=False):
    """Check each path component before reaching a file or directory."""
    return _checked_path(root, relative, missing_ok)[0]


def _checked_path(root, relative, missing_ok=False):
    parts = project_path_parts(relative)
    current = root
    info = None
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            if missing_ok:
                return current.joinpath(*parts[index + 1:]), None
            raise
        if is_link(info):
            raise BoundaryError(f"Linked paths are outside the Atlas scan policy: {relative}")
    if not current.resolve(strict=True).is_relative_to(root):
        raise BoundaryError(f"Path escapes the project root: {relative}")
    return current, info


def _stamp(info):
    # Windows lstat and fstat expose different ctime meanings on some runtimes.
    stamp = getattr(info, "st_birthtime_ns", 0) if os.name == "nt" else info.st_ctime_ns
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, stamp


@dataclass(frozen=True)
class _CheckedSource:
    root: Path
    relative: str
    path: Path
    info: os.stat_result

    @contextmanager
    def open(self):
        expected = _stamp(self.info)
        with self.path.open("rb") as handle:
            try:
                if _stamp(os.fstat(handle.fileno())) != expected:
                    raise BoundaryError(f"File identity changed: {self.relative}")
                yield handle
            finally:
                if (_stamp(os.fstat(handle.fileno())) != expected
                        or _stamp(_checked_path(self.root, self.relative)[1]) != expected):
                    raise BoundaryError(f"File identity changed: {self.relative}")


def checked_source(root, relative):
    """Inspect a regular source and retain the identity required when reading it."""
    if is_excluded(relative):
        raise BoundaryError(f"Excluded from Atlas scan: {relative}")
    path, info = _checked_path(root, relative)
    if info is None or not stat.S_ISREG(info.st_mode):
        raise BoundaryError(f"Expected a regular file: {relative}")
    return _CheckedSource(root, relative, path, info)


@contextmanager
def open_source(root, relative):
    """Open one regular allowed file and bind the contents to its file identity."""
    with checked_source(root, relative).open() as handle:
        yield handle


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BoundaryError(f"Duplicate key in {CONFIG_NAME}: {key}")
        result[key] = value
    return result


def _invalid_json_number(value):
    raise BoundaryError(f"Non-JSON number in {CONFIG_NAME}: {value}")


def load_boundaries(root, *, byte_limit=None):
    """Load explicit configuration. Only an absent file selects the defaults."""
    root = project_root(root)
    try:
        (root / CONFIG_NAME).lstat()
    except FileNotFoundError:
        return parse_boundaries(None)
    except OSError as error:
        raise BoundaryError(f"Cannot inspect {CONFIG_NAME}: {error}") from error
    try:
        with open_source(root, CONFIG_NAME) as handle:
            raw = handle.read() if byte_limit is None else handle.read(byte_limit + 1)
            if byte_limit is not None and len(raw) > byte_limit:
                raise BoundaryError(f"{CONFIG_NAME} exceeds max_file_bytes.")
    except OSError as error:
        raise BoundaryError(f"Cannot read {CONFIG_NAME}: {error}") from error
    return parse_boundaries(raw, root=root)


def parse_boundaries(raw, *, root=None, links=()):
    """Validate explicit configuration from disk, a Git tree, or snapshot bytes."""
    if raw is None:
        return {"modules": {}, "allow": None, "deny": [], "sensitive": []}
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_json_number,
        )
        validate_boundary_config(value)
    except (UnicodeError, json.JSONDecodeError, ContractError) as error:
        raise BoundaryError(f"{CONFIG_NAME}: {error}") from error

    def verify(path):
        project_path_parts(path)
        if root is not None:
            checked_path(root, path, missing_ok=True)
        if any(path_matches(path, link) for link in links):
            raise BoundaryError(f"{CONFIG_NAME}: linked path is excluded: {path}")

    rules = {"allow": None, "deny": [], "sensitive": [], **value}
    modules = rules["modules"]
    owners = {}
    for name, prefixes in modules.items():
        for path in prefixes:
            verify(path)
            key = os.path.normcase(path)
            if key in owners and owners[key] != name:
                raise BoundaryError(f"{CONFIG_NAME}: ambiguous module prefix: {path}")
            owners[key] = name
    for rule in (*(rules["allow"] or ()), *rules["deny"]):
        if rule["from"] not in modules or ("to" in rule and rule["to"] not in modules):
            raise BoundaryError(f"{CONFIG_NAME}: unknown module in dependency rule.")
        if "toPath" in rule:
            verify(rule["toPath"])
    for rule in rules["sensitive"]:
        for path in rule["paths"]:
            verify(path)
    return rules


def path_matches(path, prefix):
    """Match a declared prefix at component boundaries."""
    path, prefix = os.path.normcase(path), os.path.normcase(prefix)
    if os.sep != "/":
        path, prefix = path.replace(os.sep, "/"), prefix.replace(os.sep, "/")
    return prefix == "." or path == prefix or path.startswith(prefix + "/")


def module_for(rules, path):
    matches = [
        (len(project_path_parts(prefix)), name)
        for name, prefixes in rules["modules"].items()
        for prefix in prefixes
        if path_matches(path, prefix)
    ]
    return min(matches, key=lambda match: (-match[0], match[1]))[1] if matches else None
