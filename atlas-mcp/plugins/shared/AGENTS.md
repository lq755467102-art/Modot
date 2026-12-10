# Modot Atlas — Architecture & Vibe Coding Review Rules

When the `modot-atlas-graph` MCP tools (`atlas_show_graph`, `atlas_annotate`, `atlas_annotation_plan`, `atlas_pin_baseline`, `atlas_record_turn`) are available:

1. **Match the user's conversation language**: Write every `atlas_annotate`, `atlas_pin_baseline`, and `atlas_record_turn` field (`title`, `name`, `summary`, `capabilities`, `beforeAfter`, `flows`, `risks`, relation labels) in the same language the user is using in this chat (e.g., Chinese if the user writes in Chinese, English if English). Keep wording clear and accessible even to non-expert readers.
2. **Pin a clean Vibe baseline on request**: Whenever the user explicitly asks to treat the current state or this turn as a fresh starting baseline (e.g., "以这轮为基线开始跑" / "先封存当前状态为基线"), call `atlas_pin_baseline` first (without running `git commit`) so subsequent edits and turns diff cleanly against that checkpoint instead of messy uncommitted Git history.
3. **Record code-editing turns automatically**: Whenever you finish substantive source-code edits in a turn, call `atlas_record_turn` once before ending your reply:
   - Set `kind` orthogonally: `behavior` (business/UX behavior change), `fix` (bug fix), or `architecture` (structural refactor / module change).
   - Provide `beforeAfter` whenever observable behavior changed, plus concise `flows` and any non-obvious `risks`.
   - Group follow-up turns on the same task using the existing `topicId` or a consistent `topicTitle`.
4. **Annotate the 4 layers incrementally (or full-repo on explicit request)**:
   - Atlas organizes architecture into 4 explicit layers: **Functional Layer (功能层 / 4D modules)** → **Structural Layer (结构层 / 3D submodules)** → **Code Layer (代码层 / 2D files)** → **Function Layer (函数层 / 1D symbols)**.
   - On initial repo comprehension (or when `atlas_show_graph` reports unannotated Functional Layer modules / primary relations), use the `atlas-annotate` skill to populate **Functional Layer modules + primary cross-module relations ("A relies on B to ...") + Structural Layer submodules**.
   - During normal coding turns, only annotate **newly added or modified Code Layer files and key Function Layer symbols** (`targetType: "file"` / `"symbol"`), plus any stale higher-layer or relation notes touched by your edit.
   - Whenever the user explicitly invokes `/atlas-annotate-all` or asks to annotate the **entire repository from 4D down to 1D**, follow the `atlas-annotate-all` skill using `atlas_annotation_plan` (default `includeTests: true`, `symbolScope: "core"`) in resumable batches.
