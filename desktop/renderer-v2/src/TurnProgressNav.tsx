// 以精简清晰的步骤清单展示本轮工具动作，默认收起重复思考与内部调度项，点击即可定位并关闭浮窗。
// 主要引用方包括 `AgentHome.tsx`。

import { useMemo, useState } from "react";
import { projectConversation, roleLabel, type ConversationItem } from "./conversationProjection";
import type { EventRow } from "./generated";
import { callResult, groupToolActivity, timelineToolCall } from "./toolActivityGroups";
import { UiIcon } from "./UiIcon";
import { useUiLanguage } from "./UiLanguage";
import "./turn-progress.css";

type ActivityGroup = {
  label?: string;
  items: ConversationItem[];
};

/** 判断是否为高频内部噪音项（纯思考占位行或内部工具分组加载），默认折叠以保持清单精简。 */
function isInternalStep(group: ActivityGroup) {
  const first = group.items[0];
  if (!first) return true;
  if (first.thoughtOnly) return true;
  if (first.event.tool === "use_tool_group") return true;
  return false;
}

function groupToneState(items: readonly ConversationItem[]): string {
  if (items.some(item => item.event.state === "running")) return "running";
  if (items.some(item => item.event.state === "waiting_approval")) return "waiting_approval";
  if (items.some(item => item.event.state === "failed" || item.event.state === "error")) return "failed";
  return items[0]?.event.state ? String(items[0].event.state) : "completed";
}

export function TurnProgressNav({
  events,
  onJump,
  onInspectEvidence,
  onClose,
}: {
  events: EventRow[];
  onJump: (id: string) => void;
  onInspectEvidence: (actionId: string, runId: string) => void;
  onClose: () => void;
}) {
  const { t } = useUiLanguage();
  const [showInternal, setShowInternal] = useState(false);

  const { primary, internal, totalSteps } = useMemo(() => {
    const all = groupToolActivity(projectConversation(events), timelineToolCall)
      .filter(group => group.items[0]?.kind === "activity");
    const main: ActivityGroup[] = [];
    const hidden: ActivityGroup[] = [];
    for (const group of all) {
      if (isInternalStep(group)) hidden.push(group);
      else main.push(group);
    }
    const count = main.reduce((sum, g) => sum + g.items.length, 0);
    return { primary: main, internal: hidden, totalSteps: count };
  }, [events]);

  // 若本轮只有思考/内部项而无工具调用，自动展示避免空列表。
  const effectiveShowInternal = showInternal || (primary.length === 0 && internal.length > 0);
  const displayedGroups = effectiveShowInternal ? [...primary, ...internal] : primary;

  function handleJump(id: string) {
    onClose();
    onJump(id);
  }

  return (
    <nav className="turn-progress-nav" aria-label="对话进度定位">
      <div className="turn-progress-nav-head">
        <span className="turn-progress-nav-title">
          {totalSteps > 0
            ? t("关键步骤 · {n} 步", { n: totalSteps })
            : t("执行步骤")}
        </span>
        {internal.length > 0 && primary.length > 0 && (
          <button
            type="button"
            className="turn-progress-filter-toggle"
            aria-pressed={showInternal}
            onClick={() => setShowInternal(old => !old)}
          >
            {showInternal
              ? t("隐藏思考与内部步骤")
              : t("含 {n} 条思考/内部步骤", { n: internal.length })}
          </button>
        )}
      </div>

      {displayedGroups.length === 0 ? (
        <p className="turn-progress-empty">{t("暂无可定位的执行步骤。")}</p>
      ) : (
        <div className="turn-progress-list">
          {displayedGroups.map(group => {
            const first = group.items[0];
            const subtle = isInternalStep(group);
            const state = groupToneState(group.items);
            if (group.items.length === 1) {
              return (
                <button
                  type="button"
                  className="node turn-progress-step"
                  data-subtle={subtle || undefined}
                  key={first.id}
                  title={first.text}
                  onClick={() => handleJump(first.id)}
                >
                  <span className="turn-progress-step-dot" data-state={state} aria-hidden="true" />
                  <span className="turn-progress-step-label">{first.text}</span>
                  {typeof first.event.t === "string" && (
                    <span className="turn-progress-step-meta">{first.event.t}</span>
                  )}
                  <UiIcon name="chevron-right" size="sm" className="turn-progress-step-arrow" />
                </button>
              );
            }
            const resultText = callResult(first.event.state);
            const showRole = first.role !== "executor";
            return (
              <details
                className="progress-tool-group"
                data-tool-group={first.event.tool}
                key={first.id}
              >
                <summary>
                  <span className="turn-progress-step-dot" data-state={state} aria-hidden="true" />
                  <span className="turn-progress-step-label">
                    {showRole ? `${roleLabel(first.role)} · ` : ""}
                    {group.label}
                  </span>
                  <span className="turn-progress-group-count">×{group.items.length}</span>
                  {resultText && (
                    <span className="turn-progress-group-state" data-state={state}>
                      {resultText}
                    </span>
                  )}
                  <UiIcon name="chevron-right" size="sm" className="turn-progress-step-arrow" />
                </summary>
                <div className="turn-progress-group-body">
                  {group.items.map((item, index) => (
                    <button
                      type="button"
                      className="node turn-progress-substep"
                      key={item.id}
                      onClick={() => {
                        handleJump(item.id);
                        if (item.event.action_id) {
                          onInspectEvidence(item.event.action_id, item.event.run_id ?? "");
                        }
                      }}
                    >
                      <span>{t("第 {n} 次", { n: index + 1 })}</span>
                      {typeof item.event.t === "string" && (
                        <span className="turn-progress-step-meta">{item.event.t}</span>
                      )}
                    </button>
                  ))}
                </div>
              </details>
            );
          })}
        </div>
      )}
    </nav>
  );
}
