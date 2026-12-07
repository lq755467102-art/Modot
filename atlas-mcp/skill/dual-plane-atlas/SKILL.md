---
name: dual-plane-atlas
description: Update a Dual-Plane Project Atlas after investigating unfamiliar application behavior, changing module boundaries, or completing a real verification run.
---

# Dual-Plane Project Atlas

Use one Atlas run ID for the current task. Use tool discovery to confirm the six Atlas tools are connected to the intended project.

1. Get the structure with `atlas_scan_delta`. Give `baseRevision` when comparing against a specific Git tree. After editing, supply the complete list of changed project-relative files since your last scan. Request a full scan if the list is uncertain.
2. After exploring an unfamiliar object, use `atlas_record_binding` to record its observed name or endpoint, its meaning, the proposed linkage, and the references you consulted. For a business step, use `atlas_record_behavior` with the symbol IDs, project-relative paths, line ranges and SHA-256 values from the current Atlas scan. Keep unresolved links explicit. Treat measured structure and your proposed linkage as distinct evidence.
3. Run the actual check. If the configured host exports the result, use `atlas_attach_receipt` with its evidence reference and the step ID. A step without a host receipt is planned. Use the result returned by the tool when reporting verified, failed, or stale status.
4. After a boundary change or a check, call `atlas_check_consistency`. Review the returned alert anchors, stale evidence and unresolved calls. Report these as observed, with static limitations where relevant. Use `atlas_open_view` when the user wants to inspect the run in the browser.
