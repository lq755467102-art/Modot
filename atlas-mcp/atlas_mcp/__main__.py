"""Standalone entry point for a project-scoped Atlas server."""

import argparse
import json
import os
from pathlib import Path
import sys
from threading import Event


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "atlas-core"))

from atlas_core.engine import AtlasEngine, ScanLimits
from atlas_core.ts_extractor import TypeScriptExtractor

from .http_viewer import LocalServer
from .protocol import Protocol, serve_stdio
from .service import AtlasService


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--max-files", type=int, required=True)
    parser.add_argument("--max-file-bytes", type=int, required=True)
    parser.add_argument("--node", default=os.environ.get("MODOT_ATLAS_NODE"))
    parser.add_argument("--typescript", default=os.environ.get("MODOT_ATLAS_COMPILER"))
    parser.add_argument("--git", default=os.environ.get("HARNESS_GIT"))
    parser.add_argument("--receipts", type=Path)
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args(argv)
    if bool(args.node) != bool(args.typescript):
        parser.error("Provide both --node and --typescript to enable the TypeScript extractor.")
    try:
        limits = ScanLimits(args.max_file_bytes, args.max_files)
        extractor = TypeScriptExtractor(args.node, args.typescript) if args.node else None
    except (OSError, ValueError) as error:
        parser.error(str(error))
    viewer = None
    try:
        service = AtlasService(AtlasEngine(args.project, args.cache, limits, typescript=extractor),
                               git=args.git, receipts=args.receipts)
        protocol = Protocol(service)
        viewer = LocalServer(service.view_data, service.source_data, ui_root=ROOT / "atlas-ui",
                             protocol=protocol if args.transport == "http" else None, port=args.port)
        service.viewer = viewer
        if args.transport == "stdio":
            serve_stdio(protocol)
        else:
            viewer.start()
            print(json.dumps({"url": viewer.mcp_url, "token": viewer.mcp_token}), flush=True)
            Event().wait()
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as error:
        parser.error(str(error))
    finally:
        if viewer is not None:
            viewer.close()
        if extractor is not None:
            extractor.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
