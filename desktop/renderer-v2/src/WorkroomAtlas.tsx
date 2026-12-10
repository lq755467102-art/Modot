import { lazy, Suspense, useEffect, useState } from "react";
import { CodeReviewDrawer } from "./CodeReviewDrawer";
import { EvidenceInspector } from "./EvidenceInspector";
import type { ReviewLocation } from "./InlineCodeChanges";
import { useUiLanguage } from "./UiLanguage";
import type { WorkroomFileTarget } from "./WorkroomChangeLink";
import type { AtlasActivity, AtlasFocusRequest, AtlasOpenTarget, AtlasOwner } from "./workroomAtlasData";
import "./workroom-atlas.css";

const AtlasCanvas = lazy(() => import("./AtlasCanvas"));

type Reader = { kind: "diff"; location: ReviewLocation; runId: string }
  | { kind: "evidence"; action: string | null; runId: string; operationId?: string };

export function WorkroomAtlas({
  owner, activity, currentRun, fileRevision, onOpenFile,
  visible = true, focusRequest, onFocusApplied, onOpenFullAtlas,
}: {
  owner: AtlasOwner; activity?: AtlasActivity; currentRun?: string;
  fileRevision: number | string; onOpenFile: (target: WorkroomFileTarget) => void;
  visible?: boolean;
  focusRequest?: AtlasFocusRequest; onFocusApplied?: (serial: number) => void;
  onOpenFullAtlas?: (target: AtlasOpenTarget) => void;
}) {
  const { t, locale } = useUiLanguage();
  const [reader, setReader] = useState<Reader>();
  const observed = activity?.owner === owner.conversationId ? activity : undefined;
  const history = observed?.runs ?? [];
  const runs = Array.from(new Set([currentRun ?? "", ...history.map(run => run.id)].filter(Boolean)));
  const runStarts = new Map(history.map(run => [run.id, run.started]));
  const dateFormat = new Intl.DateTimeFormat(locale, { dateStyle: "short", timeStyle: "medium" });
  const checks = runs.map(id => {
    const started = runStarts.get(id);
    const date = started === undefined ? undefined : new Date(started * 1000);
    const label = date && Number.isFinite(date.getTime()) ? dateFormat.format(date) : id;
    return { id, label: (id === currentRun ? t("当前运行") + " · " : "") + label, revision: observed?.revisions[id] };
  });

  useEffect(() => {
    if (focusRequest?.path) setReader(undefined);
  }, [focusRequest]);

  return <section className="workroom-atlas" data-workroom-atlas aria-label={t("图谱")}>
    {onOpenFullAtlas && <div className="workroom-atlas-controls">
      <button type="button" className="workroom-atlas-app-btn" data-atlas-open-app onClick={() => onOpenFullAtlas(owner)}>
        {t("全屏活体图谱")} ↗
      </button>
    </div>}
    {visible && <Suspense fallback={<p role="status">{t("正在读取图谱…")}</p>}>
      <AtlasCanvas owner={owner} fileRevision={fileRevision} onOpenFile={onOpenFile}
        focusRequest={focusRequest} onFocusApplied={onFocusApplied} runs={checks}
        onOpenCheck={(runId, operationId) => setReader({ kind: "evidence", action: null, runId, operationId })} />
    </Suspense>}
    {visible && reader && <div className="workroom-atlas-inspect legacy-conversation restored-legacy" data-atlas-reader>
      {reader.kind === "diff"
        ? <CodeReviewDrawer key={reader.location.changeId + ":" + reader.location.fileIndex} activation={1}
            conversationId={owner.conversationId} runId={reader.runId} initial={reader.location}
            onClose={() => setReader(undefined)} onEvidence={(conversationId, action, runId) => {
              if (conversationId === owner.conversationId && action) {
                setReader({ kind: "evidence", action, runId: runId || reader.runId });
              }
            }} />
        : <EvidenceInspector key={reader.operationId || "action"} conversationId={owner.conversationId} selected={reader.action}
            initialRun={reader.runId} initialGap={reader.operationId ? { kind: "check", id: reader.operationId } : undefined}
            openCheckDirectly={!!reader.operationId}
            onSelect={action => setReader({ kind: "evidence", action, runId: reader.runId })}
            onClose={() => setReader(undefined)}
            onReview={location => setReader({ kind: "diff", location, runId: reader.runId })} />}
    </div>}
  </section>;
}
