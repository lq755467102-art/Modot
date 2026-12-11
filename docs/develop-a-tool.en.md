# Ship a first Modot tool

[简体中文](develop-a-tool.md)

The [review-notes example](../examples/plugin-catalog/studio-v1/) is a complete, read-only MCP service. It runs locally and uses only standard Python to answer requests on stdin. Modot handles package installation, connections, permissions and tool results in chat. Start by checking the service's replies, then connect the same package directory to the desktop app.

## 1. Inspect the three files

| File | Purpose |
| --- | --- |
| [plugin.json](../examples/plugin-catalog/studio-v1/plugin.json) | Defines the package name, version and catalog contributions, such as pages. |
| [mcp.json](../examples/plugin-catalog/studio-v1/mcp.json) | Names the `notes` service and launches it with `python ./notes.py` inside the package directory. |
| [notes.py](../examples/plugin-catalog/studio-v1/notes.py) | Defines the `read_note` tool, its input schema and the text returned on a call. |

## 2. Exercise the protocol

Run this in PowerShell from the repository root with Python on PATH. The replies with IDs 1, 2 and 3 show the negotiated protocol, the tool declaration and the note itself. The initialization notification has no reply.

```powershell
@(
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"notes-demo","version":"1"}}}'
  '{"jsonrpc":"2.0","method":"notifications/initialized"}'
  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"read_note","arguments":{}}}'
) | python -B examples/plugin-catalog/studio-v1/notes.py
```

The last reply contains `"content":[{"type":"text","text":"Review note from studio v1."}]`. To test input validation, replace the empty `arguments` object with `{"extra":1}`. The service should return JSON-RPC error `-32602`.

## 3. Make it yours

Copy the package to a new directory. In `notes.py`, change the tool name and description in `TOOL`, then change the text in the `tools/call` response. Repeat the call with the new name and check the text. To distribute the package, give it its own name and package key. If you keep the sample page, update the package key in its [page declaration](../examples/plugin-catalog/studio-v1/data-pages/overview.json) as well.

## 4. Connect it to a conversation

1. In **Plugins**, select the local package directory, review its contributions, install it and enable its MCP service. On Windows, the example runs in Modot's isolated runtime.
2. In a project chat, ask the agent to read the review note. Open the tool receipt and check the text it returned. The manifest validator checks the declarations during installation. The live call verifies the service can run.
3. Disable the service and send a fresh request to check that the tool is unavailable. The read-only hint describes the tool's intended use. Modot enforces the permissions.

Choose an extension based on what you want to deliver. For a workflow written in plain language, see the [Skill example](../examples/plugin-catalog/legacy-skill/skills/outline/SKILL.md). For a worker that takes on a subtask and returns evidence to its parent, see the [scout example](../examples/worker-scout/example.json) and the [worker contract](worker-plugin-contract.en.md).
