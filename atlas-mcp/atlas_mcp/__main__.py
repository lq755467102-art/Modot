"""Standalone stdio entry point for the Atlas MCP App."""

import argparse
import os
from pathlib import Path
from shutil import which
import sys


ROOT = Path(__file__).resolve().parents[2]
# Modot ships the same graph engine for the native canvas and the standalone app.
sys.path.insert(0, str(ROOT))

from atlas_preview_core.engine import AtlasEngine, ScanLimits
from atlas_preview_core.shared_projects import SharedProjects, shared_cache_root
from atlas_preview_core.ts_extractor import TypeScriptExtractor

from .antigravity_catalog import AntigravityCatalog
from .app import AtlasApp
from .codex_catalog import CodexCatalog
from .protocol import Protocol, serve_stdio
from .session import AtlasSessions


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--project", type=Path, help="Single project directory for the MCP App")
    scope.add_argument("--session-project", action="store_true", help="Follow the host chat's active Git worktree")
    parser.add_argument("--cache", type=Path, help="Override the shared Atlas cache directory")
    parser.add_argument("--max-files", type=int, required=True)
    parser.add_argument("--max-file-bytes", type=int, required=True)
    parser.add_argument("--node", default=os.environ.get("MODOT_ATLAS_NODE"))
    parser.add_argument("--typescript", default=os.environ.get("MODOT_ATLAS_COMPILER"))
    parser.add_argument("--git", default=os.environ.get("HARNESS_GIT"))
    parser.add_argument("--codex", help="Codex executable for the sidebar's local chat picker")
    parser.add_argument("--agy", help="Antigravity CLI executable for the sidebar's local chat picker")
    parser.add_argument(
        "--workspace-repository", action="append", nargs=2, type=Path, default=[],
        metavar=("WORKSPACE", "CHECKOUT"),
        help="Explicit Git checkout choice for an Antigravity folder workspace",
    )
    parser.add_argument(
        "--skip-untracked-under", type=Path,
        help="Absolute top-level directory to scan only when tracked in its own checkout",
    )
    parser.add_argument(
        "--respect-git-ignore-for", type=Path,
        help="Apply Git ignore rules to untracked graph inputs for this absolute checkout",
    )
    parser.add_argument("--mcp-app", choices=("antigravity", "codex"), default="codex")
    args = parser.parse_args(argv)

    if args.codex and (not args.session_project or args.mcp_app != "codex"):
        parser.error("--codex requires the Codex session-project app.")
    if args.agy and (not args.session_project or args.mcp_app != "antigravity"):
        parser.error("--agy requires the Antigravity session-project app.")
    if args.workspace_repository and (
        not args.agy or any(not path.is_absolute() for pair in args.workspace_repository for path in pair)
    ):
        parser.error("--workspace-repository requires --agy and absolute workspace and Git checkout paths.")
    for flag, directory in (
        ("--skip-untracked-under", args.skip_untracked_under),
        ("--respect-git-ignore-for", args.respect_git_ignore_for),
    ):
        if directory and (not args.session_project or not directory.is_absolute()):
            parser.error(f"{flag} requires --session-project and an absolute directory.")
    if bool(args.node) != bool(args.typescript):
        parser.error("Provide both --node and --typescript to enable the TypeScript extractor.")

    try:
        limits = ScanLimits(args.max_file_bytes, args.max_files)
        extractor = TypeScriptExtractor(args.node, args.typescript) if args.node else None
        cache = shared_cache_root(args.cache)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    catalog = None
    sessions = None

    def make_engine(project):
        return AtlasEngine(project, cache, limits, typescript=extractor, code_only=True)

    try:
        ui_root = ROOT / "atlas-ui"
        git = args.git or which("git")
        if args.session_project and not git:
            parser.error("Provide --git to open a chat worktree.")
        bindings = cache / "worktree-bindings" if (args.session_project and args.mcp_app == "antigravity") else None
        workspace_repositories = {}
        for workspace, checkout in args.workspace_repository:
            workspace_repositories.setdefault(workspace, []).append(checkout)
        sessions = AtlasSessions(
            make_engine,
            project=args.project,
            git=git,
            bindings=bindings,
            workspace_repositories=workspace_repositories,
            skip_untracked_under=args.skip_untracked_under.resolve() if args.skip_untracked_under else None,
            respect_git_ignore_for=args.respect_git_ignore_for.resolve() if args.respect_git_ignore_for else None,
            shared_projects=SharedProjects(cache),
            shared_host={"codex": "Codex", "antigravity": "Antigravity"}[args.mcp_app],
        )
        catalog_options = {}
        if args.codex:
            catalog = CodexCatalog(args.codex, git)
            catalog_options["codex_catalog"] = catalog
        elif args.agy:
            catalog = AntigravityCatalog(
                args.agy, git,
                workspace_repositories=workspace_repositories,
                annotations=Path.home() / ".gemini" / "antigravity" / "annotations",
                bindings=bindings,
            )
            catalog_options["antigravity_catalog"] = catalog
        app = AtlasApp(sessions, ui_root, args.mcp_app, **catalog_options)
        serve_stdio(Protocol(app))
        return 0
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as error:
        parser.error(str(error))
    finally:
        if catalog is not None:
            catalog.close()
        if sessions is not None:
            sessions.close()
        if extractor is not None:
            extractor.close()


if __name__ == "__main__":
    raise SystemExit(main())
