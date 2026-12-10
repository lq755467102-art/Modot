---
name: atlas-annotate
description: Populate or refresh beginner-friendly 1D-4D architectural annotations and cross-module relation descriptions in Modot Atlas using the user's conversation language.
---

# Atlas Four-Layer Architectural Annotation Workflow

Atlas models every repository across four explicit layers: **Functional Layer (功能层 / 4D modules)** → **Structural Layer (结构层 / 3D submodules)** → **Code Layer (代码层 / 2D files)** → **Function Layer (函数层 / 1D symbols)**.

Use this procedure whenever the user asks to annotate/explain a repository in Atlas, or when `atlas_show_graph` reports missing `annotationCoverage`.

## Golden Rules

- **User's language**: Write every `name`, `summary`, `capabilities`, `detail`, and relation label in the user's active conversation language.
- **Zero fabrication**: Every description must come from files you actually inspected. Do not guess what unread code does.
- **Tiered scope (avoid token explosion & canvas clutter)**:
  - **Repo onboarding / overview pass**: Annotate **all production Functional Layer modules**, **all primary cross-module relations**, and **Structural Layer submodules** of large modules.
  - **Incremental / on-demand pass**: Annotate **Code Layer files** (`targetType: "file"`), **key intra-container file relations** (`fileA->fileB`), and **Function Layer symbols** (`targetType: "symbol"`, target `"<path>#<symbol>"`) ONLY for files/functions touched by recent changes or specifically requested by the user.
  - **Function-level call relations (`path#fnA->path#fnB`)**: Annotate via `targetType: "relation"` on demand when explaining a critical call edge or cross-file traceback link.

## Step-by-Step Procedure

1. **Inspect coverage**:
   - Call `atlas_show_graph` (if not already open in this chat) and read `annotationCoverage` (`unannotatedModules`, `unannotatedRelations`) and `modules`.
2. **Read concise ground truth per 4D module**:
   - For each unannotated 4D module, inspect its `package.json` / `pyproject.toml` / `README.md` (if present) and 1–2 entrypoint files (`main`, `app`, `server`, `cli`, `index`, `__init__`).
   - Identify what the module owns in plain terms that even a newcomer can understand, plus 2–4 short capability tags.
3. **Identify real cross-module relations ("A relies on B to ...")**:
   - For each pair in `unannotatedRelations` (e.g., `desktop->loop`), write a concrete one-line explanation of *why* `A` calls `B`.
   - If two 4D modules communicate across languages over runtime IPC/HTTP/MCP (e.g., `atlas-ui->atlas-mcp`), add a `relation` annotation between them so Atlas renders a distinct dashed protocol bridge.
4. **Refine 3D submodules (optional for large modules)**:
   - For large modules with >7 files, inspect key subdirectories/files and pass `targetType: "submodule"` (with readable `name`, `summary`, `paths`, and `isHub: true` for shared utilities) if pure-code clustering names are cryptic.
5. **Apply in 1–2 batched calls**:
   - Call `atlas_annotate` with a single batched `annotations` array combining `module`, `relation`, `submodule`, and (only when relevant) `file` / `symbol` entries.
   - Verify the returned counts (`updated`, `moduleAnnotations`, `relationAnnotations`, `symbolAnnotations`).
