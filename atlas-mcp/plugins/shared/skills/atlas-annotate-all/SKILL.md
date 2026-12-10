---
name: atlas-annotate-all
description: Run a resumable full-repository 4-layer Atlas annotation pass (Functional Layer -> Structural Layer -> Code Layer -> core Function Layer, including tests and helper scripts) in the user's conversation language. Triggered via /atlas-annotate-all or when the user asks to explain and annotate the entire project from 4D down to 1D.
---

# Modot Atlas — Full-Repo 4-Layer Annotation (`/atlas-annotate-all`)

Use this skill when the user wants **all 4 layers** of the active project explained and written into Atlas in one resumable pass:
**Functional Layer (功能层)** → **Structural Layer (结构层)** → **Code Layer (代码层)** → **Function Layer (函数层)**.

## Default Scope (Unless the User Overrides)

- **Coverage (`includeTests: true`)**: Cover the **entire repository**, including test directories (`tests/`) and helper/utility scripts.
- **Function Layer granularity (`symbolScope: "core"`)**: Focus on **exported / externally-referenced / entrypoint / modified functions & classes** and **core call relations**, skipping throwaway private internal helpers to save time and tokens. (If the user explicitly asks for *every* private symbol, pass `symbolScope: "all"`.)
- **Language & Style**: Write every `name`, `summary`, `capabilities`, and relation label in the **same language the user is using in this conversation** (e.g., beginner-friendly Chinese if the user writes in Chinese). Always read real files before describing them — never invent behavior.
- **Resumable by design**: Always drive work from `atlas_annotation_plan` (`onlyMissing: true`), which automatically skips already-fresh annotations and returns exact verified Atlas target IDs (zero guessed `symbolId` errors).

## 4-Stage Execution Procedure

Pass the same `runId` / `projectPath` (if given by the user or Atlas UI prompt) to every `atlas_annotation_plan` and `atlas_annotate` call.

### Stage 0 — Inspect Plan & Scale
1. Call `atlas_annotation_plan` with:
   `{ "layer": "all", "includeTests": true, "symbolScope": "core", "onlyMissing": true, "limit": 80 }`
2. Read `progress`, `totalRemaining`, and `modulesSummary`.
3. If `totalRemaining == 0`, tell the user all 4 layers are already complete and up to date!

### Stage 1 — Functional Layer (功能层 / 4D)
1. Inspect key manifest/entry files for any missing/stale modules in `functional.modules.items` (including test/helper modules).
2. Batch-call `atlas_annotate` with:
   - `targetType: "module"`: concise human-readable `name`, 1-sentence beginner-friendly `summary`, and 2–4 `capabilities` tags;
   - `targetType: "relation"`: for every item in `functional.relations.items`, write concrete **"A relies on B to ..."** (`A 靠 B 完成……`) labels.

### Stage 2 — Structural Layer (结构层 / 3D)
1. For every module having missing/stale items in `structural.submodules.items` or `structural.relations.items`:
   - Inspect representative files (`samplePaths`) of each submodule.
   - Batch-call `atlas_annotate` with `targetType: "submodule"` (giving readable `name` and 1-sentence `summary` while preserving valid module file partitions) and `targetType: "relation"` for `structural.relations.items`.

### Stage 3 & Stage 4 — Code Layer (代码层 / 2D) & Core Function Layer (函数层 / 1D)
Save progress **incrementally after every batch** (20–40 annotation entries per `atlas_annotate` call) so the Atlas canvas updates live and interrupted runs can resume cleanly:

- **Small / Medium Repo** (sum of `missingFiles` across `modulesSummary` ≤ 40):
  - Work module by module. For each module:
    1. Fetch `atlas_annotation_plan({ layer: "code", moduleId, includeTests: true, onlyMissing: true, limit: 120 })` and `atlas_annotation_plan({ layer: "function", moduleId, includeTests: true, symbolScope: "core", onlyMissing: true, limit: 120 })` (paginate via `nextOffset` while `hasMore` is true).
    2. Read the module's source files in small groups (10–15 files at a time), then immediately batch-call `atlas_annotate` with:
       - `targetType: "file"` for each file (1-sentence plain-language role);
       - `targetType: "relation"` for each item in `code.relations.items` (short `≤12`-char-friendly core phrase, e.g., `"靠校验器检查参数"` / `"validates order payload"`);
       - `targetType: "symbol"` for each item in `function.symbols.items` (exact `path#symbol` target, 1 concise sentence);
       - `targetType: "relation"` for each item in `function.relations.items` (exact `src#fn->dst#fn` target explaining concretely what the caller relies on the callee to do).

- **Large Repo** (sum of `missingFiles` > 40):
  - Partition work cleanly by `moduleId` from `modulesSummary` (modules with `missingFiles > 0` or `missingSymbols > 0` or `missingRelations > 0`).
  - If your host supports parallel subagents (e.g., `invoke_subagent` / `run_workflow` with MCP access), dispatch **per-module worker subagents** in parallel (batching tiny modules together so you run 3–6 concurrent workers rather than dozens). Give each worker its exact `moduleId`, `runId`/`projectPath`, and user conversation language so it runs `atlas_annotation_plan(moduleId=...)` → reads files → batch-calls `atlas_annotate`.
  - If subagents are unavailable (or lack MCP tool access), process modules sequentially in order from largest production modules to test/helper modules, persisting every 20–40 entries via `atlas_annotate`.

### Stage 5 — Final Verification & Progress Report
1. Call `atlas_annotation_plan({ layer: "all", includeTests: true, symbolScope: "core", onlyMissing: true, limit: 1 })`.
2. Report a crisp 4-layer completion table (`功能层 / 结构层 / 代码层 / 核心函数层` + `关系语义`) showing `annotated / total`.
3. Remind the user they can click **刷新 (Refresh)** in Atlas to see all new annotations immediately; if anything remains due to time/context limits, note that running `/atlas-annotate-all` again automatically resumes from the remaining items.
