"""Stage the local Antigravity plugin for the checkout of each chat."""

import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "atlas-core"))
from atlas_core.shared_projects import shared_cache_root


SERVER_KEY = "atlas"
RUNNER = "atlas-mcp/run_atlas.py"
HOOK = "atlas-mcp/atlas_mcp/antigravity_hook.py"
TOOLS = (
    "atlas_show_graph",
    "atlas_annotate",
    "atlas_annotation_plan",
    "atlas_pin_baseline",
    "atlas_record_turn",
    "atlas_read_graph",
    "atlas_read_graph_page",
    "atlas_select_scope",
    "atlas_refresh_graph",
    "atlas_poll_job",
    "atlas_search",
    "atlas_update_worktree",
    "atlas_compare_master",
    "atlas_home",
    "atlas_list_shared_projects",
    "atlas_open_shared_project",
    "atlas_read_shared_project_page",
    "atlas_search_shared_project",
)


def existing_file(path):
    resolved = path.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f"Expected a file: {path}")
    return resolved


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def hook_command(python, server, cache):
    hook = f"source/{HOOK}"
    if os.name == "nt":
        return f'"{python.as_posix()}" -E -B -s "{hook}" --server {server} --cache "{cache.as_posix()}"'
    return shlex.join([str(python), "-E", "-B", "-s", hook, "--server", server, "--cache", str(cache)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Atlas source root")
    parser.add_argument("--python", type=Path, required=True, help="Python executable")
    parser.add_argument("--cache", type=Path, help="Override the shared Atlas cache directory")
    parser.add_argument("--out", type=Path, required=True, help="New directory for the Antigravity plugin")
    parser.add_argument("--max-files", type=int, required=True)
    parser.add_argument("--max-file-bytes", type=int, required=True)
    parser.add_argument("--git", type=Path, help="Git executable, or use Git from PATH")
    parser.add_argument("--node", type=Path)
    parser.add_argument("--typescript", type=Path, help="TypeScript's typescript.js with its installed dependencies")
    parser.add_argument("--skip-untracked-under", type=Path)
    parser.add_argument("--respect-git-ignore-for", type=Path)
    parser.add_argument("--agy", type=Path, help="Trusted Antigravity CLI for local chat discovery")
    parser.add_argument(
        "--workspace-repository", action="append", nargs=2, type=Path, default=[],
        metavar=("WORKSPACE", "CHECKOUT"),
    )
    args = parser.parse_args()

    try:
        source = args.source.resolve(strict=True)
        cache = shared_cache_root(args.cache)
        package = args.out.resolve()
        python = existing_file(args.python)
        if bool(args.node) != bool(args.typescript):
            raise ValueError("Supply both --node and --typescript for TypeScript scanning.")
        if min(args.max_files, args.max_file_bytes) < 1:
            raise ValueError("Atlas scan limits must be positive.")
        launch = [
            "-E", "-B", "-s", f"${{PLUGIN_ROOT}}/source/{RUNNER}",
            "--session-project", "--mcp-app", "antigravity", "--cache", str(cache),
            "--max-files", str(args.max_files), "--max-file-bytes", str(args.max_file_bytes),
        ]
        if args.git:
            launch.extend(["--git", str(existing_file(args.git))])
        enabled = TOOLS
        if args.agy:
            launch.extend(["--agy", str(existing_file(args.agy))])
            enabled += ("atlas_list_chats", "atlas_list_worktrees", "atlas_open_worktree")
        if args.workspace_repository and not args.agy:
            raise ValueError("--workspace-repository requires --agy.")
        for workspace, checkout in args.workspace_repository:
            launch.extend([
                "--workspace-repository",
                str(workspace.resolve(strict=True)),
                str(checkout.resolve(strict=True)),
            ])
        if args.node:
            launch.extend([
                "--node", str(existing_file(args.node)),
                "--typescript", str(existing_file(args.typescript)),
            ])
        for flag, path in (
            ("--skip-untracked-under", args.skip_untracked_under),
            ("--respect-git-ignore-for", args.respect_git_ignore_for),
        ):
            if path is not None:
                launch.extend([flag, str(path.resolve())])
        assets = (RUNNER, "atlas-ui/viewer.js", "atlas-ui/viewer.css", "atlas-ui/mcp-app.js", "LICENSE")
        for asset in (*assets, HOOK):
            existing_file(source / asset)
        shared_dir = Path(__file__).resolve().parent.parent / "shared"
        shared_rule = existing_file(shared_dir / "AGENTS.md")
        shared_skills = [
            ("atlas-annotate", existing_file(shared_dir / "skills" / "atlas-annotate" / "SKILL.md")),
            ("atlas-annotate-all", existing_file(shared_dir / "skills" / "atlas-annotate-all" / "SKILL.md")),
        ]
        package.mkdir(parents=True)

        bundled_source = package / "source"
        for directory in ("atlas-core/atlas_core", "atlas-mcp/atlas_mcp"):
            shutil.copytree(
                source / directory,
                bundled_source / directory,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
        for asset in assets:
            destination = bundled_source / asset
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / asset, destination)

        (package / "rules").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(shared_rule, package / "rules" / "AGENTS.md")
        for skill_name, skill_src in shared_skills:
            skill_dest = package / "skills" / skill_name
            skill_dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(skill_src, skill_dest / "SKILL.md")

        template = Path(__file__).parent
        manifest = json.loads((template / "plugin.json").read_text(encoding="utf-8"))
        server = f"{manifest['name']}_{SERVER_KEY}"
        cmd = hook_command(python, server, cache)
        save_json(package / "plugin.json", manifest)
        save_json(package / "mcp_config.json", {"mcpServers": {SERVER_KEY: {
            "command": str(python), "args": launch, "enabledTools": list(enabled),
        }}})
        save_json(package / "hooks.json", {
            "atlas-lifecycle": {
                "PreToolUse": [{
                    "matcher": (
                        f"^(call_mcp_tool|mcp_{server}_"
                        "(atlas_show_graph|atlas_annotate|atlas_annotation_plan|atlas_pin_baseline|atlas_record_turn))$"
                    ),
                    "hooks": [{"type": "command", "command": cmd, "timeout": 10}],
                }],
                "PostToolUse": [{
                    "matcher": (
                        "^(edit_file|write_file|replace_file_content|multi_replace_file_content|"
                        f"write_to_file|apply_patch|call_mcp_tool|mcp_{server}_atlas_record_turn)$"
                    ),
                    "hooks": [{"type": "command", "command": cmd, "timeout": 10}],
                }],
                "Stop": [{"type": "command", "command": cmd, "timeout": 10}],
            }
        })
        shutil.copyfile(template / "README.md", package / "README.md")
    except (OSError, ValueError) as error:
        parser.error(str(error))

    print(package)


if __name__ == "__main__":
    main()
