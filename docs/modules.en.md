# Modules, Design Trade-offs, and Source Entry Points

[简体中文](modules.md)

Default L0 can read files, call tools and deliver results on its own. Projects, chats and host permissions define the boundaries shared by these modules. Users can configure the built-in presets, and developers can add capabilities through the modules’ public extension points and protocols. [Product terminology](../GLOSSARY.md)

## Workrooms and Chat

A project groups chats and code roots. When the Code Workroom follows a chat, it uses that chat’s active project directory or separate worktree and the file services for that directory. The right-hand panel hosts the original chat’s timeline, composer and approval controls. When a user attaches a file or selection from the editor, the reference records the path, line range, saved version and draft state. Changes shown in the chat can also take you back to the corresponding location in the file. [Project scope](../loop/projects.py) · [Workroom binding](../loop/project_workroom.py) · [Chat side panel](../desktop/renderer-v2/src/WorkroomConversation.tsx) · [File references](../desktop/renderer-v2/src/WorkroomPage.tsx)

The GitHub Workroom uses the same chat side panel. It binds the repository from the Git checkout the chat can actually read, and you can navigate the web view independently. When you send a message, Modot records which repository owns the current PR and the version of the active tab. The agent can review the PR’s checks and commits, open **Files changed**, or navigate to a specific check. Changing tabs or repositories, or revoking access, invalidates the original request. Local files open in the Code Workroom, which checks the commit in the active checkout. Website accounts are saved per Modot profile. When the agent reads a private repository, Modot verifies both the repository binding and the GitHub App permissions. [GitHub Workroom](../desktop/renderer-v2/src/GitHubWorkroom.tsx) · [Repository and PR API](../loop/github_workroom.py) · [Isolated website sign-in](../desktop/browser-view.cjs)

## Task Cores and Delegation

Default L0 can work independently. A child agent uses the parent core’s main model. A task core uses a specialist model selected by the user. The host checks the identity, model configuration and readable resources for each delegation, and keeps a separate history and structured results. The Vision Core is the first built-in preset. It can read or review images for the parent core, which verifies the results and owns the delivery. The plugin’s delegation entry point covers both child agents and task cores. Both use the `modot.worker/1-draft` preview contract in their declarations. [Model roles](../loop/task_core_models.py) · [Public contract](worker-plugin-contract.en.md) · [Vision Core quickstart](../examples/worker-vision/README.en.md)

## Memory Settings and Providers

- **Choose content and scope.** The default memory tree supports chat, project and habit scopes. You can edit entries, adjust their weights or disable them. Project memory is read according to the project’s permissions and the permissions on the source material. Users can adopt habits for use across projects. Inspect a past request to verify whether it actually included a particular memory. [Memory page](../desktop/renderer-v2/src/MemoryTreePage.tsx) · [Selection and permissions](../loop/memory_service.py)
- **Choose how much memory to include and which provider to use.** Each chat can include full or lean memory, or turn memory inclusion off. Under **Memory provider**, you can use the default tree, switch to installed chat notes, or turn off all memory. Each provider keeps its data when you switch. A newly enabled provider takes effect on the next turn, and revoking access takes effect immediately. [Memory provider settings](../desktop/renderer-v2/src/MemoryProviderControl.tsx) · [Chat notes example](../examples/memory-notes/README.en.md)
- **Connect through an adapter.** A preview package uses `memoryProvider` in its manifest to select the data-only `session-notes` provider. Host code can register a trusted implementation with `register_adapter`. The adapter declares its read and write capabilities. The host checks chat permissions and binds the selected provider to the current request. [Adapter registration](../loop/memory_providers.py) · [Memory in model requests](../loop/memory_runtime.py)

```mermaid
flowchart LR
  U[Chat] --> B[Electron bridge]
  W[Code Workroom] --> B
  G[GitHub Workroom] --> B
  B --> H[Local HTTP service]
  H --> S[Project directories and chat scope]
  H --> L[L0 and logical tasks]
  L --> C[Build model request for the current scope]
  M[Selected memory provider] --> C
  C --> P[Model service]
  P --> L
  L --> T[Tools, checks and delegation]
  T --> E[Events and operation receipts]
  T --> K[Child agent or specialist task core]
  K --> E
  E --> C
  E --> U
  E --> W
  E --> G
```

## Configuration and Extension Points by Module

| Module | Configuration and extension points | Contracts and implementation |
| --- | --- | --- |
| Chats, tasks and recovery | Choose the project and resources for each chat, set execution limits for the next turn, and resume the original task. Logical tasks, runs and tool operations each retain their own identifiers. | [Native entry point](../loop/native_entry.py) · [Session](../loop/session.py) · [Check sessions](../loop/check_sessions.py) |
| Models and context | Configure the service URL, model and context window, and choose which materials to include. Use the request archive to see what the model actually received. | [Model configuration](../loop/models.py) · [Provider adapter](../loop/provider.py) · [Context projection](../loop/context_view.py) |
| Tools, approvals and evidence | Choose permissions and the execution mode. Enable Skills and MCP tools as needed. The host validates operations and the evidence they return. | [Tool registry](../loop/tools.py) · [Execution policy](../loop/execution_policy.py) · [Evidence](../loop/evidence.py) |
| Workrooms, Git and projects | Use a plain folder, a Git checkout or a worktree for a project. You can register multiple code roots, turn editor language services on or off, and add formatting and testing through extension slots. | [Projects](../loop/projects.py) · [Workroom](../loop/project_workroom.py) · [Language services](../loop/workroom_language.py) · [Formatting](../loop/app_formatting.py) · [Testing](../loop/app_testing.py) |
| Runners and schedules | Choose an environment preset, schedule, permissions and turn limits. Each schedule is bound to one chat, and each execution keeps its own result. | [Run configuration](../loop/workbench.py) · [Schedule configuration](../loop/scheduled_tasks.py) · [Run scheduling](../loop/scheduled_execution.py) |
| Files, attachments and media | Choose which materials can be read and what actually goes into the request, such as selected worksheet rows or frames from a specific time. The readers preserve each format’s return types and receipts. | [Attachment entry point](../loop/attachments.py) · [Spreadsheets and documents](../loop/documents.py) · [Video frame extraction](../loop/video_frames.py) · [Image receipts](../loop/image_evidence.py) |
| Memory and Skills | Adjust memory scope, entry weights and inclusion mode, and choose a memory provider. Use a Skill to describe how your team works. | [Memory adapters](../loop/memory_providers.py) · [Skill discovery](../loop/skills.py) · [Chat notes example](../examples/memory-notes/plugin.json) |
| Plugins and MCP | Plugin packages can add capabilities such as data pages, Skills and MCP services. Users can manage which packages and individual capabilities are enabled. | [Package discovery and installation](../loop/plugin_packages.py) · [MCP](../loop/plugin_mcp.py) · [Page schema](contracts/plugin-data-page-v1.schema.json) |
| Delegation and task cores | Declare inputs, capabilities and outputs, then choose the method and permissions for each task. Select a specialist model for a task core. The parent chat collects and checks its results. | [Delegation implementation](../loop/subtasks.py) · [Delegation contract](../loop/worker_contract.py) · [Scout example](../examples/worker-scout/plugin.json) |

Start with the smallest working example. Edit the `outline` Markdown to write a workflow, use the notes MCP service to build a tool, or try the read-only Scout to build a child agent. [Skill source](../examples/plugin-catalog/legacy-skill/skills/outline/SKILL.md) · [MCP service and manifest](../examples/plugin-catalog/studio-v1/) · [Interface protocols](protocols.en.md)
