// 挂起在输入框正上方的紧凑后台任务小窗：集中展示进行中的子 Agent、后台命令、联网下载与等待状态。
// 主要引用方包括 `AgentHome.tsx`。
import { useEffect, useMemo, useState } from "react";
import { api, queryString } from "./client";
import { parentEvent } from "./conversationProjection";
import type { EventRow, SubtaskOverviewItem } from "./generated";
import { toolTitle } from "./toolActivityGroups";
import { Badge, Button, UiIcon, useToast, type SemanticTone, type UiIconName } from "./ui";
import { useUiLanguage } from "./UiLanguage";
import type { UiMessage } from "./uiMessages";
import "./background-tasks-dock.css";

type BackgroundItem = {
  id: string;
  kind: "subagent" | "command" | "network" | "wait";
  icon: UiIconName;
  title: string;
  detail?: string;
  statusLabel: UiMessage;
  tone: SemanticTone;
  startedAt?: number;
  subtask?: SubtaskOverviewItem;
  actionId?: string;
  runId?: string;
  operationId?: string;
};

const activeSubtaskStates = new Set(["queued", "preparing", "running", "stopping", "unknown"]);
const subtaskStateLabels: Record<string, UiMessage> = {
  queued: "排队中",
  preparing: "准备中",
  running: "进行中",
  stopping: "正在停止",
  unknown: "待核对",
};

function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}m ${String(rem).padStart(2, "0")}s`;
}

function summarizeCommand(event: EventRow): string {
  const raw =
    (typeof event.command === "string" && event.command) ||
    (typeof event.text === "string" && event.text) ||
    "";
  const single = raw.replace(/\s+/g, " ").trim();
  return single ? (single.length > 72 ? single.slice(0, 71) + "…" : single) : "后台命令";
}

function extractNetworkInfo(event: EventRow) {
  const nested = event.observedNetwork as { kind?: string; host?: string; state?: string; bytes?: number } | undefined;
  if (nested && typeof nested === "object") return nested;
  if (typeof event.networkHost === "string" || event.act === "network_activity") {
    return {
      kind: typeof event.networkKind === "string" ? event.networkKind : undefined,
      host: typeof event.networkHost === "string" ? event.networkHost : undefined,
      state: typeof event.networkState === "string" ? event.networkState : undefined,
      bytes: typeof event.bytesReceived === "number" ? event.bytesReceived : undefined,
    };
  }
  return undefined;
}

function collectBackgroundTasks(
  events: readonly EventRow[],
  subtasks: readonly SubtaskOverviewItem[] | undefined,
  runId: string | undefined,
  active: boolean,
): BackgroundItem[] {
  const items: BackgroundItem[] = [];

  // 1. Active subagents (can run independently across parent turns)
  for (const task of subtasks ?? []) {
    if (!activeSubtaskStates.has(task.state)) continue;
    const tone: SemanticTone =
      task.state === "running" || task.state === "preparing"
        ? "accent"
        : task.state === "stopping" || task.state === "queued"
          ? "warning"
          : "neutral";
    items.push({
      id: "subtask:" + task.id,
      kind: "subagent",
      icon: "agents",
      title: `${task.nickname} · ${task.title}`,
      detail: task.summary || undefined,
      statusLabel: subtaskStateLabels[task.state] ?? "待核对",
      tone,
      subtask: task,
      runId: task.runId,
    });
  }

  // 2. Active background shell commands & live downloads / running tools from event log
  const commandsByOp = new Map<string, { event: EventRow; startedAt?: number }>();
  const networksByAction = new Map<string, { event: EventRow; startedAt?: number }>();
  let waitingBackground: { at?: number; runId?: string } | undefined;

  for (const e of events) {
    if (!parentEvent(e)) continue;
    if (e.tool === "run_project_shell" && typeof e.operationId === "string") {
      const prev = commandsByOp.get(e.operationId);
      const published = e.backgroundProcess === true && e.backgroundPending !== true;
      // A final receipt must still win if history replays a launch acknowledgement later.
      const lateLaunch = prev?.event.backgroundProcess === true;
      if (published || (e.backgroundPending === true && !lateLaunch)) {
        const startedAt = prev?.startedAt ?? (typeof e.at === "number" ? e.at : undefined);
        commandsByOp.set(e.operationId, { event: e, startedAt });
      }
    }
    if (active && runId && e.run_id === runId) {
      if (e.act === "background_wait") {
        waitingBackground = e.state === "waiting" ? { at: typeof e.at === "number" ? e.at : undefined, runId: e.run_id } : undefined;
      } else if (e.act === "end" || e.act === "say") {
        waitingBackground = undefined;
      }
      const actionKey = typeof e.action_id === "string" && e.action_id ? e.action_id : undefined;
      const net = extractNetworkInfo(e);
      if (actionKey && (e.tool === "download_project_file" || net)) {
        const prev = networksByAction.get(actionKey);
        const startedAt = prev?.startedAt ?? (typeof e.at === "number" ? e.at : undefined);
        networksByAction.set(actionKey, { event: e, startedAt });
      }
    }
  }

  for (const [opId, { event, startedAt }] of commandsByOp) {
    if (event.state !== "running") continue;
    items.push({
      id: "cmd:" + opId,
      kind: "command",
      icon: "terminal",
      title: summarizeCommand(event),
      statusLabel: "进行中",
      tone: "accent",
      startedAt,
      operationId: opId,
      actionId: typeof event.action_id === "string" ? event.action_id : undefined,
      runId: event.run_id ?? undefined,
    });
  }

  for (const [actionId, { event, startedAt }] of networksByAction) {
    const net = extractNetworkInfo(event);
    const isRunning =
      event.state === "running" ||
      event.state === "waiting_approval" ||
      net?.state === "connecting" ||
      net?.state === "response";
    if (!isRunning) continue;
    const isDownload = net?.kind === "download" || event.tool === "download_project_file";
    items.push({
      id: "net:" + actionId,
      kind: "network",
      icon: "browser",
      title: net?.host ? `${isDownload ? "下载" : "联网"} · ${net.host}` : toolTitle(String(event.tool || "")),
      detail: typeof net?.bytes === "number" && net.bytes > 0 ? `${net.bytes.toLocaleString()} B` : undefined,
      statusLabel: event.state === "waiting_approval" ? "等待批准" : isDownload ? "联网下载" : "进行中",
      tone: event.state === "waiting_approval" ? "warning" : "accent",
      startedAt,
      actionId,
      runId: event.run_id ?? undefined,
    });
  }

  if (waitingBackground && items.length === 0) {
    items.push({
      id: "wait:" + (waitingBackground.runId || "active"),
      kind: "wait",
      icon: "activity",
      title: "等待后台结果",
      statusLabel: "进行中",
      tone: "warning",
      startedAt: waitingBackground.at,
      runId: waitingBackground.runId,
    });
  }

  return items;
}

export function BackgroundTasksDock({
  conversationId,
  events,
  subtasks,
  runId,
  active,
  onOpenSubtask,
  onInspectEvidence,
}: {
  conversationId: string;
  events: readonly EventRow[];
  subtasks?: readonly SubtaskOverviewItem[];
  runId?: string;
  active: boolean;
  onOpenSubtask?: (task: SubtaskOverviewItem) => void;
  onInspectEvidence?: (actionId: string | null, runId?: string) => void;
}) {
  const { t } = useUiLanguage();
  const { toast } = useToast();
  const [expanded, setExpanded] = useState(true);
  const [stoppingOps, setStoppingOps] = useState<Record<string, boolean>>({});
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000);

  const tasks = useMemo(
    () => collectBackgroundTasks(events, subtasks, runId, active),
    [events, subtasks, runId, active],
  );

  useEffect(() => {
    if (!tasks.length) return;
    setNowSec(Date.now() / 1000);
    const id = window.setInterval(() => setNowSec(Date.now() / 1000), 1000);
    return () => window.clearInterval(id);
  }, [tasks.length]);

  if (!tasks.length) return null;

  async function stopCommand(opId: string) {
    if (stoppingOps[opId]) return;
    setStoppingOps(old => ({ ...old, [opId]: true }));
    try {
      await api(
        `/api/v2/conversations/threads/${queryString(conversationId)}/project-processes/${queryString(opId)}/stop`,
        {},
      );
      toast({ id: `stop-bg:${opId}`, title: t("已请求停止后台命令"), tone: "info", durationMs: 2400 });
    } catch (failure) {
      toast({
        id: `stop-bg-err:${opId}`,
        title: t("停止后台命令失败"),
        description: failure instanceof Error ? failure.message : String(failure),
        tone: "danger",
        durationMs: 3600,
      });
    } finally {
      setStoppingOps(old => ({ ...old, [opId]: false }));
    }
  }

  const primary = tasks[0];

  return (
    <section
      className="bg-tasks-dock"
      aria-label={t("后台任务")}
      data-expanded={expanded || undefined}
    >
      <button
        type="button"
        className="bg-tasks-dock-header"
        aria-expanded={expanded}
        onClick={() => setExpanded(v => !v)}
      >
        <span className="bg-tasks-dock-pulse" aria-hidden="true" />
        <strong className="bg-tasks-dock-title">{t("后台任务")}</strong>
        <Badge tone="accent">{t("{n} 项运行中", { n: tasks.length })}</Badge>
        {!expanded && (
          <span className="bg-tasks-dock-preview" title={primary.title}>
            {primary.title}
            {primary.startedAt ? ` · ${formatElapsed(nowSec - primary.startedAt)}` : ""}
          </span>
        )}
        <span className="bg-tasks-dock-toggle" aria-hidden="true">
          <UiIcon name={expanded ? "chevron-down" : "chevron-up"} size="sm" />
        </span>
      </button>
      {expanded && (
        <ul className="bg-tasks-dock-list">
          {tasks.map(item => (
            <li key={item.id} className="bg-tasks-dock-row" data-kind={item.kind}>
              <span className="bg-tasks-dock-icon" aria-hidden="true">
                <UiIcon name={item.icon} size="sm" />
              </span>
              <div className="bg-tasks-dock-info">
                <span className="bg-tasks-dock-name" title={item.title}>{item.title}</span>
                {item.detail && <small className="bg-tasks-dock-detail">{item.detail}</small>}
              </div>
              {item.startedAt !== undefined && (
                <span className="bg-tasks-dock-elapsed">{formatElapsed(nowSec - item.startedAt)}</span>
              )}
              <Badge tone={item.tone}>{t(item.statusLabel)}</Badge>
              <div className="bg-tasks-dock-actions">
                {item.subtask && onOpenSubtask && (
                  <Button variant="ghost" size="sm" onClick={() => onOpenSubtask(item.subtask!)}>
                    {t("查看")}
                  </Button>
                )}
                {item.actionId && onInspectEvidence && (
                  <Button variant="ghost" size="sm" onClick={() => onInspectEvidence(item.actionId!, item.runId)}>
                    {t("查看")}
                  </Button>
                )}
                {item.operationId && (
                  <Button
                    variant="danger"
                    size="sm"
                    disabled={!!stoppingOps[item.operationId]}
                    loading={!!stoppingOps[item.operationId]}
                    onClick={() => void stopCommand(item.operationId!)}
                  >
                    {t("停止")}
                  </Button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
