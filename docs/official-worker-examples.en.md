# Delegation examples and the Vision Core preset

[简体中文](official-worker-examples.md)

Planner and Scout are independently installable example child agents that use the parent core's main model configuration. On the Plugins page, choose the plugin package directory, review the preview, and install the package. Then enable its child agent contributions on the package details page. Third-party packages follow the same installation process.

Vision Core is a built-in task core preset. On the Models page in Settings, select a specialist model and enable the preset. The authorization takes effect on the next parent run. [Task core model selection](adr/0004-task-cores-use-user-selected-models.en.md)

| Example | Input for delegation | What the child instance submits |
| --- | --- | --- |
| [Planner](../examples/worker-planner/README.en.md) | A reference to the original objective, the current phase, planning boundaries, and any known facts. Source resources are optional. | Possible steps, the rationale and dependencies for each, and unresolved questions |
| [Scout](../examples/worker-scout/README.en.md) | A specific question, investigation scope, existing evidence and prior attempts, and the resources it may read | Observations with their source and the revision examined, avenues ruled out, and unverified findings |
| [Vision Core](../examples/worker-vision/README.en.md) | The source file in an authorized directory and the transcription goal | The rationale for image selection, plain transcription, receipts for the views used, and easily confused characters |

## How a delegation runs

1. The parent agent calls `use_tool_group({"group":"plugins"})` when it needs help, then calls `inspect_worker_plugins({})` to get the worker identifiers and schemas available for the current run. If it can read the directory contents, it may choose to do the work itself. The plugin's method instructions are loaded in the child instance that takes the delegation.
2. The parent agent uses the shape of `input` in the package's `example.json` and fills in the details for this delegation. It calls `delegate_plugin_worker` with the discovered `worker`, a `request_key` that stays stable within the run, `kind:"report"`, and the `resource_ids` the child needs. The success receipt returns `delegation_id` and `operation_id`. The parent can then continue independent work such as editing or reading code. All three examples in the table delegate read-only reporting.
3. The child instance works within its own history and permissions, then calls `submit_worker_result({"submission_key":"report-1","data":…})` with a result that matches the package's `outputSchema`. Each observation should state which revision the child examined. `demand_revision` identifies the revision of the requirements. The `revision` in a code-read receipt identifies the file contents. Check each independently. If evidence is incomplete, record the gap in the result.
4. The parent receives the saved result ID on a later request within its run. It calls `manage_plugin_worker` with `result` to read the actual `data`, then uses `receipt` to record `accepted`, `partial`, `deferred`, or `rejected`. For example, an observation about an older revision can serve as a historical reference. If the implementation has since changed, the parent can decline to use it for the current revision. Disposition, edits, and checks each have their own action records.

The following operations all use `manage_plugin_worker`. Replace the angle-bracket placeholders with the values from the corresponding receipts.

```jsonl
{"action":"message","delegation_id":"<delegation_id>","request_key":"material-1","text":"Add one verified piece of evidence and its source."}
{"action":"resume","delegation_id":"<delegation_id>","request_key":"continue-1","text":"Continue the investigation using the additional material."}
{"action":"result","delegation_id":"<delegation_id>","result_id":"<result_id>"}
{"action":"receipt","delegation_id":"<delegation_id>","result_id":"<result_id>","request_key":"decision-1","disposition":"partial"}
{"action":"cancel","delegation_id":"<delegation_id>"}
```

Use `message` while a delegation is active. Use `resume` for a delegation that has exited, has history, and can resume within the same parent run. After `cancel`, use `query` to check the actual final state. Disable or uninstall the package from the Plugins page. The host checks authorization again before subsequent execution.

## Errors and retries

| Observation | How to respond |
| --- | --- |
| `worker_data` | Check the fields against the package's `inputSchema` or `outputSchema` before deciding whether to retry. |
| The same key and input arrive more than once | Reuse the original delegation or result ID. Reusing the key with changed input returns `request_changed`. |
| Access was denied or the resource falls outside the delegation | Keep the evidence and unresolved questions. The parent agent can narrow the question or provide other authorized material. |
| The child run is `failed` and `results` is empty | Report the actual failure. The parent can finish independently. Record a result as received or adopted only when one exists. |
| A `result_id` exists and the parent has yet to record a disposition | Continue with other work if appropriate. When the result is needed, retrieve the relevant revision and decide how to use it. |

To implement a new package, copy the Planner or Scout directory and replace the names, method instructions, and schemas. Update an input and output example. Preview and enable the new package through the standard plugin installer, then test a normal result, a rejected result, and disabling the package. The host provides L0 execution, authorization, history, and result storage. To retrieve results across runs, set the parent conversation's run preferences to resume manually or wake on new results. [Task cores and delegation](modules.en.md#task-cores-and-delegation)

See the public draft for contract fields and limits. The package and schema tests and the background Electron acceptance test are available to reuse. [Worker plugin contract](worker-plugin-contract.en.md) · [Package and schema tests](../tools/test_worker_examples.py) · [Background Electron acceptance test](../tools/accept_worker_examples.cjs)
