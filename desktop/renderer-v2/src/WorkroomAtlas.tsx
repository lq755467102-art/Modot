// Mount the shared viewer under the current Workroom authority; use existing readers for jumps.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { mountAtlasViewer, type AtlasViewer, type AtlasViewerLocation, type AtlasViewerOptions } from "../../../atlas-ui/atlas.js";
import atlasHTML from "../../../atlas-ui/index.html?raw";
import atlasCSS from "../../../atlas-ui/styles.css?raw";
import { api, APIError } from "./client";
import { CodeReviewDrawer } from "./CodeReviewDrawer";
import { EvidenceInspector } from "./EvidenceInspector";
import type { EvidenceAction, NativeAtlasView } from "./generated";
import type { ReviewLocation } from "./InlineCodeChanges";
import { useUiLanguage } from "./UiLanguage";
import type { WorkroomFileTarget } from "./WorkroomChangeLink";
import {
  atlasLocationDiff, atlasPart, atlasThreadPath, loadAtlasSource, loadAtlasView,
  type AtlasActivity, type AtlasOwner, type AtlasRead, type AtlasScope,
} from "./workroomAtlasData";
import "./workroom-atlas.css";

type Options = Pick<AtlasViewerOptions, "loadSource" | "onOpenSource" | "onOpenDiff" | "canOpenDiff" | "onOpenReceipt">;
type Selection = { key: string; data?: AtlasRead; error?: string };
type Reader = { kind: "diff"; location: ReviewLocation }
  | { kind: "evidence"; action: string | null; runId: string; operationId?: string };

function AtlasGraph({ view, projectName, conversationId, options }: {
  view: NativeAtlasView; projectName: string; conversationId: string; options: Options;
}) {
  const host = useRef<HTMLDivElement>(null);
  const viewer = useRef<AtlasViewer | undefined>(undefined);
  const callbacks = useRef(options);
  callbacks.current = options;
  useLayoutEffect(() => {
    const node = host.current;
    if (!node) return;
    const root = node.shadowRoot ?? node.attachShadow({ mode: "open" });
    const instance = mountAtlasViewer({
      root, html: atlasHTML, css: atlasCSS,
      loadSource: args => callbacks.current.loadSource!(args),
      onOpenSource: args => callbacks.current.onOpenSource?.(args),
      onOpenDiff: args => callbacks.current.onOpenDiff?.(args),
      canOpenDiff: args => callbacks.current.canOpenDiff?.(args) === true,
      onOpenReceipt: args => callbacks.current.onOpenReceipt?.(args),
    });
    viewer.current = instance;
    return () => {
      viewer.current = undefined;
      instance.destroy();
    };
  }, []);
  useLayoutEffect(() => {
    viewer.current?.setView({
      runId: conversationId, projectName, timeline: view.frames, activeId: view.activeId, notice: view.notice,
    });
  }, [view, projectName, conversationId]);
  return <div className="workroom-atlas-viewer" data-workroom-atlas-viewer ref={host} />;
}

export function WorkroomAtlas({ owner, projectName, activity, currentRun, fileRevision, onOpenFile }: {
  owner: AtlasOwner; projectName: string; activity?: AtlasActivity; currentRun?: string;
  fileRevision: number; onOpenFile: (target: WorkroomFileTarget) => void;
}) {
  const { t, locale } = useUiLanguage();
  const [scope, setScope] = useState<AtlasScope>("workspace");
  const [runChoice, setRunChoice] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [selection, setSelection] = useState<Selection>();
  const [reader, setReader] = useState<Reader>();
  const [loading, setLoading] = useState(false);
  const [actionError, setActionError] = useState("");
  const controller = useRef<AbortController | undefined>(undefined);
  const observed = activity?.owner === owner.conversationId ? activity : undefined;
  const history = observed?.runs ?? [];
  const runs = Array.from(new Set([currentRun ?? "", ...history.map(run => run.id)].filter(Boolean)));
  const runStarts = new Map(history.map(run => [run.id, run.started]));
  const formatRun = (id: string) => {
    const started = runStarts.get(id);
    const date = started === undefined ? undefined : new Date(started * 1000);
    return date && Number.isFinite(date.getTime())
      ? new Intl.DateTimeFormat(locale, { dateStyle: "short", timeStyle: "medium" }).format(date)
      : id;
  };
  const runId = scope === "run" ? runChoice || runs[0] || "" : "";
  const key = scope + ":" + runId;
  const current = selection?.key === key ? selection : undefined;
  const latest = useRef(current);
  latest.current = current;
  const currentView = current?.data?.view;
  const activeView = useRef(currentView);
  activeView.current = currentView;
  const eventRevision = scope === "run" ? observed?.revisions[runId] : observed?.latest;
  const localRevision = scope === "workspace" ? fileRevision : 0;

  useEffect(() => {
    if (scope === "run" && !runId) {
      setLoading(false);
      return;
    }
    const request = new AbortController();
    setLoading(true);
    const previous = latest.current?.key === key ? latest.current.data : undefined;
    void loadAtlasView(owner, scope, runId, request.signal, previous).then(data => {
      if (!request.signal.aborted) {
        setSelection(prior => prior?.key === key && prior.data === data ? prior : { key, data });
      }
    }).catch((error: unknown) => {
      if (!request.signal.aborted) setSelection({ key, error: error instanceof Error ? error.message : String(error) });
    }).finally(() => { if (!request.signal.aborted) setLoading(false); });
    return () => request.abort();
  }, [owner.conversationId, owner.resourceId, owner.scopeRevision, key, eventRevision, localRevision, refresh]);

  useLayoutEffect(() => () => controller.current?.abort(), [key]);

  function selectScope(value: AtlasScope) {
    controller.current?.abort();
    setReader(undefined);
    setActionError("");
    if (value === "run" && !runChoice && runs[0]) setRunChoice(runs[0]);
    setScope(value);
  }

  function chooseRun(value: string) {
    controller.current?.abort();
    setReader(undefined);
    setActionError("");
    setRunChoice(value);
  }

  function canShowDiff(view: NativeAtlasView | undefined, location: AtlasViewerLocation) {
    if (!view) return false;
    return scope === "workspace"
      ? view.coverage === "workspace-git" && view.frames.some(frame => frame.id === location.frameId &&
          frame.document.codeGraph.files?.some(file => file.path === location.path && file.change !== "unchanged"))
      : view.range?.paths.includes(location.path) === true;
  }

  async function act(work: (view: NativeAtlasView, signal: AbortSignal) => Promise<void>) {
    const snapshot = activeView.current;
    if (!snapshot) return;
    controller.current?.abort();
    const reading = new AbortController();
    controller.current = reading;
    setActionError("");
    try {
      await work(snapshot, reading.signal);
    } catch (error) {
      if (reading.signal.aborted) return;
      if (error instanceof APIError && ["resource_denied", "workroom_changed", "resource_moved"].includes(error.code)) {
        setReader(undefined);
        setSelection({ key, error: error.message });
      } else setActionError(error instanceof Error ? error.message : String(error));
    }
  }

  const options: Options = {
    loadSource(location) {
      const view = activeView.current;
      if (!view) return Promise.reject(Error("图谱范围已变化，请重新读取。"));
      return loadAtlasSource(owner, view.revision, location.frameId, location.symbolId, location.signal);
    },
    onOpenSource(location) {
      return act(async (view, signal) => {
        const checked = await loadAtlasSource(owner, view.revision, location.frameId, location.symbolId, signal);
        if (view.revision !== activeView.current?.revision) return;
        if (checked.path !== location.path || checked.startLine !== location.line) throw Error("源码定位已变化，请重新读取图谱。");
        if (!location.sha256 || location.change === "removed") throw Error("请在图谱详情查看此符号的保留源码。");
        onOpenFile({ ...owner, path: checked.path, line: checked.startLine, revision: location.sha256 });
      });
    },
    canOpenDiff(location) { return canShowDiff(activeView.current, location); },
    onOpenDiff(location) {
      return act(async (view, signal) => {
        if (!canShowDiff(view, location)) throw Error("此代码节点没有对应的累计差异。");
        const checked = await loadAtlasSource(owner, view.revision, location.frameId, location.symbolId, signal);
        if (checked.path !== location.path) throw Error("差异文件位置已变化，请重新读取图谱。");
        const review = await atlasLocationDiff({
          owner, scope, runId, view, path: checked.path, line: checked.startLine, before: location.change === "removed",
          fingerprint: location.sha256, signal,
        });
        if (!signal.aborted && view.revision === activeView.current?.revision) setReader({ kind: "diff", location: review });
      });
    },
    onOpenReceipt({ frameId, receipt }) {
      return act(async (view, signal) => {
        const action = await api<EvidenceAction & { review?: { restricted: boolean } }>(
          atlasThreadPath(owner.conversationId) + "/evidence/" + atlasPart(receipt.evidenceRef) + "?fileOffset=0",
        );
        signal.throwIfAborted();
        const frameRun = view.frames.find(frame => frame.id === frameId)?.document.scope.runId;
        if (action.review?.restricted) throw new APIError(403, "resource_denied", "原检查回执已不在当前读取范围。");
        if (action.identityKind !== "action" || action.id !== receipt.evidenceRef ||
            action.conversationId !== owner.conversationId || !action.runId || (frameRun && action.runId !== frameRun) ||
            action.impact?.operationId !== receipt.id) throw Error("此动作与图谱保留的实测回执不一致。");
        if (view.revision === activeView.current?.revision)
          setReader({ kind: "evidence", action: null, runId: action.runId, operationId: receipt.id });
      });
    },
  };

  function switchToEvidence(conversationId: string, action: string | null, run = "") {
    if (conversationId === owner.conversationId && action) setReader({ kind: "evidence", action, runId: run });
  }

  return <section className="workroom-atlas" data-workroom-atlas aria-label={t("图谱")}>
    <div className="workroom-atlas-controls">
      <label>{t("图谱范围")}<select data-atlas-scope value={scope}
        onChange={event => selectScope(event.currentTarget.value as AtlasScope)}>
        <option value="workspace">{t("工作区")}</option>
        <option value="task">{t("会话累计")}</option>
        <option value="run">{t("指定运行")}</option>
      </select></label>
      {scope === "run" && <label>{t("运行")}<select data-atlas-run value={runId}
        onChange={event => chooseRun(event.currentTarget.value)}>
        {!runs.length && <option value="">{t("暂无可用运行")}</option>}
        {runId && !runs.includes(runId) && <option value={runId}>{runId}</option>}
        {runs.map(id => <option key={id} value={id}>{id === currentRun ? t("当前运行") + " · " : ""}{id}</option>)}
      </select></label>}
      <button type="button" data-atlas-refresh disabled={scope === "run" && !runId} onClick={() => setRefresh(value => value + 1)}>
        {t("刷新图谱")}
      </button>
      {loading && <span role="status">{t("正在读取图谱…")}</span>}
    </div>
    {runs.length > 0 && <nav className="workroom-atlas-history" aria-label={t("运行时间轴")}>
      <span>{t("运行时间轴")}</span>
      {runs.map(id => <button key={id} type="button" data-atlas-history-run={id}
        title={id} aria-pressed={scope === "run" && runId === id}
        onClick={() => { selectScope("run"); chooseRun(id); }}>
        {id === currentRun ? t("当前运行") + " · " : ""}{formatRun(id)}
      </button>)}
    </nav>}
    {currentView?.notice && <p className="workroom-atlas-message" role="status" data-atlas-coverage={currentView.coverage}>
      {currentView.notice}
    </p>}
    {current?.error && <p className="workroom-atlas-message" role="alert">{current.error}</p>}
    {actionError && <p className="workroom-atlas-message" role="alert">{actionError}</p>}
    {scope === "run" && !runId && <p className="workroom-atlas-message" role="status">{t("本会话暂没有可查看的运行。")}</p>}
    {currentView && <AtlasGraph view={currentView} projectName={projectName} conversationId={owner.conversationId} options={options} />}
    {reader && currentView && <div className="workroom-atlas-inspect legacy-conversation restored-legacy" data-atlas-reader>
      {reader.kind === "diff"
        ? <CodeReviewDrawer key={reader.location.changeId + ":" + reader.location.fileIndex} activation={1}
            conversationId={owner.conversationId} runId={runId || currentRun} initial={reader.location}
            onClose={() => setReader(undefined)} onEvidence={switchToEvidence} />
        : <EvidenceInspector key={reader.operationId || "action"} conversationId={owner.conversationId} selected={reader.action}
          initialRun={reader.runId} initialGap={reader.operationId ? { kind: "check", id: reader.operationId } : undefined}
          openCheckDirectly={!!reader.operationId}
          onSelect={action => setReader({ kind: "evidence", action, runId: reader.runId })}
          onClose={() => setReader(undefined)} onReview={location => setReader({ kind: "diff", location })} />}
    </div>}
  </section>;
}
