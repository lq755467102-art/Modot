"""Stage a Codex plugin and private marketplace for chat worktrees or one fixed project."""

import argparse
import json
import os
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "atlas-core"))
from atlas_core.shared_projects import shared_cache_root


PLUGIN_NAME = "modot-atlas"
SERVER_NAME = "modot_atlas_app"
MARKETPLACE_NAME = "modot-atlas-local"


def existing(path, *, directory=False):
    resolved = path.resolve(strict=True)
    if resolved.is_dir() if directory else resolved.is_file():
        return resolved
    raise ValueError(f"Expected a {'directory' if directory else 'file'}: {path}")


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Atlas source root")
    parser.add_argument("--python", type=Path, required=True, help="Python executable")
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--project", type=Path, help="Only project Atlas may read")
    scope.add_argument("--session-project", action="store_true", help="Use the worktree of each Codex chat")
    parser.add_argument("--cache", type=Path, help="Override the shared Atlas cache directory")
    parser.add_argument("--out", type=Path, required=True, help="New directory for the local marketplace")
    parser.add_argument("--max-files", type=int, required=True)
    parser.add_argument("--max-file-bytes", type=int, required=True)
    parser.add_argument("--node", type=Path)
    parser.add_argument("--typescript", type=Path, help="TypeScript's typescript.js with its installed dependencies")
    parser.add_argument("--git", type=Path, help="Git executable for worktrees and master comparisons")
    parser.add_argument("--codex", type=Path, help="Codex executable for the sidebar's local chat picker")
    parser.add_argument("--codex-home", type=Path, help="Codex profile used by the sidebar's local chat picker")
    parser.add_argument(
        "--skip-untracked-under", type=Path,
        help="Absolute top-level directory to scan only when tracked in its own checkout",
    )
    parser.add_argument(
        "--respect-git-ignore-for", type=Path,
        help="Apply Git ignore rules to untracked graph inputs for this absolute checkout",
    )
    args = parser.parse_args()

    try:
        runtime = existing(args.python)
        runner = existing(args.source / "atlas-mcp" / "run_atlas.py")
        for asset in ("atlas-ui/viewer.js", "atlas-ui/viewer.css", "atlas-ui/mcp-app.js"):
            existing(args.source / asset)
        project = existing(args.project, directory=True) if args.project else None
        cache = shared_cache_root(args.cache)
        output = args.out.resolve()
        if project and cache.is_relative_to(project):
            raise ValueError("Choose an Atlas cache outside the selected project.")
        if project and output.is_relative_to(project):
            raise ValueError("Stage the local marketplace outside the selected project.")
        if bool(args.node) != bool(args.typescript):
            raise ValueError("Supply both --node and --typescript for TypeScript scanning.")
        if min(args.max_files, args.max_file_bytes) < 1:
            raise ValueError("Atlas scan limits must be positive.")
        launch = [
            "-E", "-B", "-s", str(runner),
            *(["--project", str(project)] if project else ["--session-project"]),
            "--cache", str(cache),
            "--max-files", str(args.max_files), "--max-file-bytes", str(args.max_file_bytes),
            "--mcp-app", "codex",
        ]
        if args.node:
            launch.extend(["--node", str(existing(args.node)), "--typescript", str(existing(args.typescript))])
        if args.git:
            launch.extend(["--git", str(existing(args.git))])
        if (args.codex or args.codex_home) and project:
            raise ValueError("--codex and --codex-home require --session-project.")
        for flag, directory in (
            ("--skip-untracked-under", args.skip_untracked_under),
            ("--respect-git-ignore-for", args.respect_git_ignore_for),
        ):
            if directory:
                if project or not directory.is_absolute():
                    raise ValueError(f"{flag} requires --session-project and an absolute directory.")
                launch.extend([flag, str(directory.resolve())])
        codex = args.codex or (shutil.which("codex") if args.session_project else None)
        environment = {}
        if codex:
            launch.extend(["--codex", str(existing(Path(codex)))])
            codex_home = args.codex_home or os.environ.get("CODEX_HOME") or Path.home() / ".codex"
            environment["CODEX_HOME"] = str(Path(codex_home).resolve())
        elif args.codex_home:
            raise ValueError("--codex-home requires a Codex executable.")
        output.mkdir()
    except (OSError, ValueError) as error:
        parser.error(str(error))

    package = output / "plugins" / PLUGIN_NAME
    overlay = package / ".codex-plugin"
    overlay.mkdir(parents=True)
    shared_skills_root = Path(__file__).resolve().parent.parent / "shared" / "skills"
    for skill_name in ("atlas-annotate", "atlas-annotate-all"):
        shared_skill = existing(shared_skills_root / skill_name / "SKILL.md")
        skill_dest = package / "skills" / skill_name
        skill_dest.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(shared_skill, skill_dest / "SKILL.md")

    manifest = json.loads((Path(__file__).with_name(".codex-plugin") / "plugin.json").read_text(encoding="utf-8"))
    manifest["skills"] = "./skills/"
    if args.session_project:
        manifest["description"] = "Open Git worktree graphs from the Codex sidebar or a chat content tab."
    save_json(overlay / "plugin.json", manifest)

    server = {"type": "stdio", "command": str(runtime), "args": launch}
    if environment:
        server["env"] = environment
    save_json(package / ".mcp.json", {"mcpServers": {SERVER_NAME: server}})
    market = output / ".agents" / "plugins"
    market.mkdir(parents=True)
    save_json(market / "marketplace.json", {
        "name": MARKETPLACE_NAME,
        "interface": {"displayName": "Modot Atlas 本机插件"},
        "plugins": [{
            "name": PLUGIN_NAME,
            "source": {"source": "local", "path": f"./plugins/{PLUGIN_NAME}"},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
            "category": "Productivity",
        }],
    })
    print(output)


if __name__ == "__main__":
    main()
