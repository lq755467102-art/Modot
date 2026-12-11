// Use the versioned Workbench routes for the current session and checkout.
import { APIError, api } from "./client";
import type { AtlasSharedProject, EventRow, EvidenceAction, NativeAtlasBaseline, NativeAtlasPage, NativeAtlasSidecarActivity, NativeAtlasSidecarStatus } from "./generated";
import type { AtlasAnnotationTarget } from "../../../atlas-ui/viewer.js";

export type AtlasOwner = { conversationId: string; resourceId: string; scopeRevision: string };
export type AtlasOpenTarget = AtlasOwner & { path?: string };
export type AtlasFocusRequest = AtlasOpenTarget & { serial: number };
export type AtlasActivity = {
  owner: string;
  latest: string;
  revisions: Readonly<Record<string, string>>;
  runs: readonly { id: string; started?: number }[];
};

const changingTools = new Set([
  "edit_project_file", "write_project_file", "create_project_file", "delete_project_file",
  "download_project_file", "run_project_check", "run_project_shell", "project_process",
  "restore_project_file", "undo_own_project_write",
  "atlas_annotate", "atlas_pin_baseline", "atlas_record_turn",
]);

export function readAtlasActivity(
  owner: string, generation: string, events: readonly EventRow[],
): AtlasActivity {
  const runs = new Map<string, { id: string; started?: number }>();
  const revisions: Record<string, string> = Object.create(null);
  let latest = "";
  for (const event of [...events].reverse()) {
    const run = event.run_id;
    if (!run) continue;
    const runRecord = runs.get(run) ?? { id: run };
    if (event.act === "user" && typeof event.at === "number" && Number.isFinite(event.at))
      runRecord.started = event.at;
    runs.set(run, runRecord);
    if (event.act !== "end" && !(event.act === "action" &&
        typeof event.tool === "string" && changingTools.has(event.tool) &&
        (event.state === "completed" || event.state === "failed" || event.state === "unknown"))) continue;
    const revision = JSON.stringify([generation, event.seq, event.sourceOffset, event.action_id]);
    if (!latest) latest = revision;
    revisions[run] ??= revision;
  }
  return { owner, latest, revisions, runs: [...runs.values()] };
}

// The existing IPC bridge refuses literal double dots. Encode query values, preserving
// a valid project-relative filename with two adjacent dots through the bridge.
export function atlasPart(value: string) {
  return encodeURIComponent(value).replaceAll(".", "%2E");
}

export function atlasThreadPath(conversationId: string) {
  return "/api/v2/conversations/threads/" + atlasPart(conversationId);
}

export function atlasQuery(owner: AtlasOwner, extra: Record<string, string>) {
  return Object.entries({ resourceId: owner.resourceId, scopeRevision: owner.scopeRevision, ...extra })
    .map(([name, value]) => name + "=" + atlasPart(value)).join("&");
}

export function atlasPreviewPath(owner: AtlasOwner, query: Record<string, string>) {
  return atlasThreadPath(owner.conversationId) + "/atlas-preview?" + atlasQuery(owner, query);
}

export function loadAtlasSection<T>(owner: AtlasOwner, query: Record<string, string>, signal: AbortSignal) {
  return readAtlasPages<T>(page => atlasPreviewPath(owner, { ...query, ...page }), signal);
}

export function pinAtlasBaseline(owner: AtlasOwner, title?: string) {
  return api<NativeAtlasBaseline>(atlasThreadPath(owner.conversationId) + "/atlas-preview/baseline", {
    resourceId: owner.resourceId, scopeRevision: owner.scopeRevision, title,
  }, true);
}

export const ATLAS_SIDECAR_CHANGED_EVENT = "modot-atlas-sidecar-changed";

export function readAtlasSidecarActivity() {
  return api<NativeAtlasSidecarActivity>("/api/v2/atlas/sidecar/activity");
}

export function readAtlasSidecar(owner: AtlasOwner) {
  return api<NativeAtlasSidecarStatus>(atlasThreadPath(owner.conversationId) + "/atlas-preview/sidecar?" + atlasQuery(owner, {}));
}

export async function updateAtlasSidecar(owner: AtlasOwner,
  action: { action: "refresh" | "cancel" } | { action: "annotate"; target: AtlasAnnotationTarget }) {
  const result = await api<NativeAtlasSidecarStatus>(atlasThreadPath(owner.conversationId) + "/atlas-preview/sidecar", {
    resourceId: owner.resourceId, scopeRevision: owner.scopeRevision, ...action,
  }, true);
  window.dispatchEvent(new Event(ATLAS_SIDECAR_CHANGED_EVENT));
  return result;
}

export async function readAtlasPages<T>(partPath: (query: Record<string, string>) => string, signal: AbortSignal) {
  let cursor: number | null = 0;
  let pageRevision = "";
  const chunks: string[] = [];
  do {
    signal.throwIfAborted();
    const query: Record<string, string> = cursor > 0 ? { offset: String(cursor), pageRevision } : {};
    const page: NativeAtlasPage = await api(partPath(query));
    signal.throwIfAborted();
    if (page.offset !== cursor || (pageRevision && page.pageRevision !== pageRevision) ||
        (page.nextOffset !== null && page.nextOffset <= cursor)) {
      throw new APIError(409, "atlas_changed", "图谱续读位置或版本已变化，请重新读取。");
    }
    chunks.push(page.chunk);
    pageRevision = page.pageRevision;
    cursor = page.nextOffset;
  } while (cursor !== null);
  return JSON.parse(chunks.join("")) as T;
}

export const sharedAtlasPath = "/api/v2/atlas/shared-projects";

export function readSharedAtlasPage<T>(project: AtlasSharedProject, section: "overview" | "symbols", signal: AbortSignal) {
  return readAtlasPages<T>(cursor => sharedAtlasPath + "/" + project.id + "?" +
    new URLSearchParams({ section, revision: project.revision, ...cursor }), signal);
}

export function refreshSharedAtlas(owner: AtlasOwner) {
  return api(atlasThreadPath(owner.conversationId) + "/atlas-preview/publish", {
    resourceId: owner.resourceId, scopeRevision: owner.scopeRevision,
  }, true);
}

export async function verifyAtlasCheckReceipt(
  conversationId: string, evidenceRef: string, operationId: string, runId: string | null | undefined, signal: AbortSignal,
) {
  signal.throwIfAborted();
  const action = await api<EvidenceAction & { review?: { restricted: boolean } }>(
    atlasThreadPath(conversationId) + "/evidence/" + atlasPart(evidenceRef) + "?fileOffset=0",
  );
  signal.throwIfAborted();
  if (action.review?.restricted) throw new APIError(403, "resource_denied", "原检查回执已不在当前读取范围。");
  if (action.identityKind !== "action" || action.id !== evidenceRef || action.conversationId !== conversationId ||
      !action.runId || (runId && action.runId !== runId) || action.impact?.operationId !== operationId) {
    throw Error("此动作与图谱保留的实测回执不一致。");
  }
  return action.runId;
}
