// Use the versioned Workbench routes for the current session and checkout.
import { APIError, api } from "./client";
import type { EventRow, NativeAtlasPage, NativeAtlasSource, NativeAtlasView, SourceRange } from "./generated";
import type { ReviewLocation } from "./InlineCodeChanges";
import { valid } from "./validate";

export type AtlasOwner = { conversationId: string; resourceId: string; scopeRevision: string };
export type AtlasScope = "workspace" | "task" | "run";
export type AtlasActivity = {
  owner: string;
  latest: string;
  revisions: Readonly<Record<string, string>>;
  runs: readonly { id: string; started?: number }[];
};

const changingTools = new Set([
  "edit_project_file", "write_project_file", "create_project_file", "delete_project_file",
  "download_project_file", "run_project_check", "run_project_shell", "project_process",
  "restore_project_file", "undo_own_project_write", "record_atlas_observation",
]);

export function readAtlasActivity(owner: string, generation: string, events: readonly EventRow[]): AtlasActivity {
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

function atlasQuery(owner: AtlasOwner, extra: Record<string, string>) {
  return Object.entries({ resourceId: owner.resourceId, scopeRevision: owner.scopeRevision, ...extra })
    .map(([name, value]) => name + "=" + atlasPart(value)).join("&");
}

export type AtlasRead = { view: NativeAtlasView; pageRevision: string };

export async function loadAtlasView(
  owner: AtlasOwner, scope: AtlasScope, runId: string, signal: AbortSignal, previous?: AtlasRead,
): Promise<AtlasRead> {
  const path = atlasThreadPath(owner.conversationId) + "/atlas?";
  const selection = { scope, ...(scope === "run" && { runId }) };
  let cursor: number | null = 0;
  let pageRevision = "";
  const chunks: string[] = [];
  do {
    signal.throwIfAborted();
    const request = atlasQuery(owner, {
      ...selection, ...(cursor > 0 && { offset: String(cursor), pageRevision }),
    });
    const page: NativeAtlasPage = await api(path + request);
    signal.throwIfAborted();
    if (!/^[0-9a-f]{64}$/.test(page.pageRevision) || page.offset !== cursor ||
        (pageRevision && page.pageRevision !== pageRevision) ||
        (page.nextOffset !== null && (!Number.isSafeInteger(page.nextOffset) || page.nextOffset <= cursor))) {
      throw new APIError(409, "atlas_changed", "图谱续读位置或版本已变化，请重新读取。");
    }
    if (cursor === 0 && previous?.pageRevision === page.pageRevision) return previous;
    chunks.push(page.chunk);
    pageRevision = page.pageRevision;
    cursor = page.nextOffset;
  } while (cursor !== null);
  const document: unknown = JSON.parse(chunks.join(""));
  if (!valid("NativeAtlasView", document)) throw new APIError(502, "protocol", "项目图谱数据与共享协议不一致。");
  return { view: document as NativeAtlasView, pageRevision };
}

export async function loadAtlasSource(owner: AtlasOwner, revision: string, frameId: string, symbolId: string, signal: AbortSignal) {
  signal.throwIfAborted();
  const source = await api<NativeAtlasSource>(atlasThreadPath(owner.conversationId) + "/atlas-source?" +
    atlasQuery(owner, { revision, frameId, symbolId }));
  signal.throwIfAborted();
  return source;
}

export async function atlasLocationDiff({
  owner, scope, runId, view, path, line, before, fingerprint, signal,
}: {
  owner: AtlasOwner; scope: AtlasScope; runId: string; view: NativeAtlasView; path: string; line: number;
  before: boolean; fingerprint?: string; signal: AbortSignal;
}): Promise<ReviewLocation> {
  const base = atlasThreadPath(owner.conversationId) + "/change-ranges";
  const retained = view.range;
  if (scope !== "workspace" && !retained?.paths.includes(path))
    throw Error("此代码节点没有对应的累计差异。");
  const pinned = retained ? base + "/" + atlasPart(retained.id) : undefined;
  let range = await api<SourceRange>(pinned ?? base + "?resourceId=" + atlasPart(owner.resourceId) + "&scope=workspace");
  const id = range.id, revision = range.revision;
  while (true) {
    signal.throwIfAborted();
    if (range.conversationId !== owner.conversationId || range.resourceId !== owner.resourceId ||
        range.scope !== scope || (scope === "run" && range.runId !== runId) ||
        range.id !== id || range.revision !== revision || (retained && retained.revision !== revision)) {
      throw Error("累计差异已变化，请从图谱重新打开。");
    }
    const match = range.files.findIndex(file => file.path === path);
    if (match !== -1) {
      const file = range.files[match];
      // A removed symbol may belong to a file which still exists at the head.
      // The graph's file fingerprint belongs to the head whenever such a file exists.
      const bytes = file.after.kind === "absent" ? file.before : file.after;
      if (fingerprint && fingerprint !== bytes.hash) throw Error("累计差异与图谱的文件版本不一致。");
      return {
        conversationId: owner.conversationId, resourceId: owner.resourceId, changeId: id,
        revision, fileIndex: range.fileOffset + match, anchor: { side: before ? "before" : "after", line },
        kind: "range", scope, ...(scope === "run" && { runId }),
      };
    }
    if (!range.hasMoreFiles || !range.files.length) throw Error("此代码节点没有对应的累计差异。");
    const offset = range.fileOffset + range.files.length;
    range = await api<SourceRange>(base + "/" + atlasPart(id) + "?fileOffset=" + offset);
    if (range.fileOffset !== offset) throw Error("累计差异位置已变化，请从图谱重新打开。");
  }
}
