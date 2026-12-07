"""Stage reviewed changes from a private commit on a clean public release tree."""

import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import stat
import subprocess
import tempfile
from zipfile import ZipFile


def git(repository, *args):
    return subprocess.check_output(["git", "-C", str(repository), *args])


def revision(repository, ref):
    return git(repository, "rev-parse", "--verify", ref + "^{commit}").decode("ascii").strip()


def tree(repository, commit):
    entries = {}
    for row in git(repository, "ls-tree", "-r", "-z", commit).split(b"\0"):
        if row:
            metadata, name = row.split(b"\t", 1)
            mode, _, _ = metadata.split()
            entries[name.decode("utf8")] = mode
    return entries


def blob(repository, commit, files, name):
    if name not in files:
        return None
    if files[name] not in (b"100644", b"100755"):
        raise ValueError(f"Expected a tracked regular file: {name}")
    return git(repository, "show", f"{commit}:{name}")


def safe_path(name):
    path = PurePosixPath(name)
    if (not path.parts or path.is_absolute() or ".." in path.parts
            or any(":" in part or "\\" in part for part in path.parts)):
        raise ValueError(f"Invalid archive path: {name}")
    return path


def merge_change(name, public, before, after, scratch):
    if public == after or public == before:
        return after
    if before is None or after is None or public is None:
        raise ValueError(f"Public release needs manual review for add/delete: {name}")
    inputs = []
    for side, data in (("public", public), ("development-base", before), ("development", after)):
        path = scratch / side
        path.write_bytes(data)
        inputs.append(str(path))
    result = subprocess.run(["git", "merge-file", "--stdout", *inputs], capture_output=True)
    if result.returncode:
        raise ValueError(f"Public release needs manual review for overlapping changes: {name}")
    return result.stdout


def stage(source, base, head, public, public_head, names, output):
    base, head = revision(source, base), revision(source, head)
    public_head = revision(public, public_head)
    changes = set(git(source, "diff", "--name-only", "--no-renames", "-z", base, head)
                  .decode("utf8").split("\0"))
    bases, heads, public_files = tree(source, base), tree(source, head), tree(public, public_head)
    selected = {}
    with tempfile.TemporaryDirectory(prefix="modot-release-merge-") as directory:
        for name in sorted(names):
            path = safe_path(name)
            if (path.as_posix() != name or name not in changes
                    or path.parts[0] not in {"bin", "desktop", "harness", "loop", "tools"}
                    or any(part.startswith(".") for part in path.parts)
                    or path.suffix not in {".py", ".js", ".cjs", ".ts", ".tsx", ".json", ".md", ".css"}):
                raise ValueError(f"Expected an explicitly approved changed source file: {name}")
            before = blob(source, base, bases, name)
            after = blob(source, head, heads, name)
            current = blob(public, public_head, public_files, name)
            selected[name] = merge_change(name, current, before, after, Path(directory))

    output.mkdir(parents=True)
    with ZipFile(io.BytesIO(git(public, "archive", "--format=zip", public_head))) as archive:
        for item in archive.infolist():
            if item.is_dir() or item.filename in selected:
                continue
            relative = safe_path(item.filename)
            if stat.S_ISLNK(item.external_attr >> 16) or ".git" in relative.parts:
                raise ValueError(f"Unexpected link or Git metadata in public source: {item.filename}")
            target = output.joinpath(*relative.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(item))

    for name, content in selected.items():
        if content is not None:
            target = output / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)

    return {
        "developmentBase": base, "development": head, "publicBase": public_head,
        "reviewedPaths": {name: hashlib.sha256(content).hexdigest() if content is not None else None
                          for name, content in selected.items()},
        "otherDevelopmentChanges": sorted(changes - set(selected) - {""}),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--development", required=True, type=Path)
    parser.add_argument("--development-base", required=True)
    parser.add_argument("--development-commit", required=True)
    parser.add_argument("--public", required=True, type=Path)
    parser.add_argument("--public-commit", required=True)
    parser.add_argument("--path", required=True, action="append",
                        help="Explicitly reviewed repository-relative path, repeatable")
    parser.add_argument("--output", required=True, type=Path, help="New stage containing source and provenance")
    args = parser.parse_args()
    if args.output.exists() or args.output.is_symlink():
        parser.error("--output must be a new directory")
    try:
        receipt = stage(args.development, args.development_base, args.development_commit,
                        args.public, args.public_commit, set(args.path), args.output / "source")
    except (ValueError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    (args.output / "source-provenance.json").write_text(
        json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print(f"Staged {len(receipt['reviewedPaths'])} reviewed paths at {args.output / 'source'}")


if __name__ == "__main__":
    main()
