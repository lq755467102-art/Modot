// 挂起在输入框正上方的紧凑后台任务小窗：集中展示进行中的子 Agent、后台命令、联网下载、桌面操作与等待状态。
// 主要引用方包括 `AgentHome.tsx`。
import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, queryString } from "./client";
import { parentEvent } from "./conversationProjection";
import type { EventRow, SubtaskOverviewItem } from "./generated";
import { toolTitle } from "./toolActivityGroups";
import { Badge, Button, UiIcon, useToast, type SemanticTone, type UiIconName } from "./ui";
import { useUiLanguage } from "./UiLanguage";
import type { UiMessage } from "./uiMessages";
import "./background-tasks-dock.css";

type DesktopWaitRecord = {
  id: string;
  toolName?: string;
  targetId?: string;
  until?: string;
  watchPath?: string;
  reason?: string;
  resumeHint?: string;
  state?: string;
  createdAt?: number;
  source?: { actionId?: string; runId?: string };
};

type DesktopMetaLike = {
  tool?: string;
  targetId?: string;
  title?: string;
  app?: string;
  executionBackend?: string;
  isolatedInput?: boolean;
  inputOccupied?: boolean;
  status?: string;
  operationId?: string;
  until?: string;
  mode?: string;
  reason?: string;
  resumeHint?: string;
  highlightLabel?: string;
  watchPath?: string;
};

type BackgroundItem = {
  id: string;
  kind: "subagent" | "command" | "network" | "desktop" | "wait";
  icon: UiIconName;
  title: string;
  detail?: string;
  statusLabel: UiMessage;
  tone: SemanticTone;
  inputBadge?: { label: UiMessage; tone: SemanticTone };
  startedAt?: number;
  subtask?: SubtaskOverviewItem;
  actionId?: string;
  runId?: string;
  operationId?: string;
  desktopWait?: { operationId: string; isHumanStep: boolean };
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

function desktopInputBadge(meta: DesktopMetaLike | undefined, targetId?: string): { label: UiMessage; tone: SemanticTone } {
  if (meta?.inputOccupied) {
    return { label: "真实键鼠 · 动鼠/Esc收回", tone: "warning" };
  }
  if (meta?.isolatedInput || (targetId && targetId.startsWith("tab:"))) {
    return { label: "独立键鼠 · 0干扰", tone: "success" };
  }
  return { label: "未占用键鼠", tone: "neutral" };
}

function summarizeDesktopWaitDetail(wait: DesktopWaitRecord): string | undefined {
  if (wait.until === "user_resumed") {
    return wait.reason || wait.resumeHint || "请完成当前窗口步骤，完成后点右侧按钮继续";
  }
  if (wait.until === "file_ready" && wait.watchPath) {
    return `等待文件就绪 · ${wait.watchPath}`;
  }
  if (wait.until === "dialog_closed") return "等待目标弹窗关闭";
  if (wait.until === "control_changed") return "等待窗口控件状态变化";
  return wait.reason || wait.targetId;
}

function collectBackgroundTasks(
  events: readonly EventRow[],
  subtasks: readonly SubtaskOverviewItem[] | undefined,
  desktopWaits: readonly DesktopWaitRecord[] | undefined,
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

  // 2. Active desktop waits from authoritative backend state (/api/v2/desktop/waits)
  const seenDesktopOps = new Set<string>();
  const desktopTitlesByTarget = new Map<string, string>();
  for (const e of events) {
    if (!parentEvent(e)) continue;
    const meta = e.desktopMeta as DesktopMetaLike | undefined;
    if (meta?.targetId && meta.title) desktopTitlesByTarget.set(meta.targetId, meta.title);
  }
  for (const wait of desktopWaits ?? []) {
    if (wait.state !== "running" || !wait.id) continue;
    seenDesktopOps.add(wait.id);
    const isHuman = wait.until === "user_resumed";
    const label = (wait.targetId && desktopTitlesByTarget.get(wait.targetId)) || wait.targetId || "桌面目标";
    items.push({
      id: "desktop-wait:" + wait.id,
      kind: "desktop",
      icon: isHuman ? "hand" : wait.targetId?.startsWith("tab:") ? "browser" : "activity",
      title: isHuman ? `等待你接手 · ${label}` : `桌面等待 · ${label}`,
      detail: summarizeDesktopWaitDetail(wait),
      statusLabel: isHuman ? "等待你操作" : "等待桌面条件",
      tone: isHuman ? "warning" : "accent",
      inputBadge: isHuman ? { label: "未占用键鼠", tone: "neutral" } : desktopInputBadge(undefined, wait.targetId),
      startedAt: typeof wait.createdAt === "number" ? wait.createdAt : undefined,
      actionId: wait.source?.actionId,
      runId: wait.source?.runId || runId,
      desktopWait: { operationId: wait.id, isHumanStep: isHuman },
    });
  }

  // 3. Active background shell commands, live desktop tools & downloads from event log
  const commandsByOp = new Map<string, { event: EventRow; startedAt?: number }>();
  const networksByAction = new Map<string, { event: EventRow; startedAt?: number }>();
  const desktopsByAction = new Map<string, { event: EventRow; startedAt?: number }>();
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
      if (actionKey && typeof e.tool === "string" && e.tool.startsWith("desktop_")) {
        const prev = desktopsByAction.get(actionKey);
        const startedAt = prev?.startedAt ?? (typeof e.startedAt === "number" ? e.startedAt : typeof e.at === "number" ? e.at : undefined);
        desktopsByAction.set(actionKey, { event: { ...prev?.event, ...e }, startedAt });
      }
      const net = extractNetworkInfo(e);
      if (actionKey && (e.tool === "download_project_file" || net)) {
        const prev = networksByAction.get(actionKey);
        const startedAt = prev?.startedAt ?? (typeof e.at === "number" ? e.at : undefined);
        networksByAction.set(actionKey, { event: e, startedAt });
      }
    }
  }

  for (const [actionId, { event, startedAt }] of desktopsByAction) {
    const isRunning = event.state === "running" || event.state === "waiting_approval";
    if (!isRunning) continue;
    const meta = (event.desktopMeta || {}) as DesktopMetaLike;
    const args = (event.args || {}) as Record<string, unknown>;
    const opId = typeof event.operationId === "string" ? event.operationId : meta.operationId;
    if (opId && seenDesktopOps.has(opId)) continue;
    const targetId = meta.targetId || (typeof args.target_id === "string" ? args.target_id : undefined);
    const targetLabel = meta.title || (targetId && desktopTitlesByTarget.get(targetId)) || targetId || "桌面";
    const isHumanWait = event.tool === "desktop_request_input" && (meta.mode === "human_step" || args.mode === "human_step");
    const stepHint = meta.highlightLabel || (typeof args.highlight_label === "string" ? args.highlight_label : undefined)
      || meta.reason || (typeof event.summary === "string" ? event.summary : undefined);
    items.push({
      id: "desktop:" + actionId,
      kind: "desktop",
      icon: isHumanWait ? "hand" : targetId?.startsWith("tab:") ? "browser" : "activity",
      title: `${toolTitle(String(event.tool || ""))} · ${targetLabel}`,
      detail: stepHint,
      statusLabel: event.state === "waiting_approval" ? "等待批准" : isHumanWait ? "等待你操作" : "进行中",
      tone: event.state === "waiting_approval" || isHumanWait || meta.inputOccupied ? "warning" : "accent",
      inputBadge: desktopInputBadge(meta, targetId),
      startedAt,
      actionId,
      runId: event.run_id ?? undefined,
      desktopWait: opId ? { operationId: opId, isHumanStep: isHumanWait || meta.until === "user_resumed" } : undefined,
    });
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
  const [resumingOps, setResumingOps] = useState<Record<string, boolean>>({});
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000);

  const hasDesktopActivity = useMemo(
    () => events.some(e => typeof e.tool === "string" && e.tool.startsWith("desktop_")),
    [events],
  );
  const desktopWaitsQuery = useQuery<{ ok: boolean; waits: DesktopWaitRecord[] }>({
    queryKey: ["desktop-waits", conversationId],
    queryFn: () => api(`/api/v2/desktop/waits?conversationId=${queryString(conversationId)}`),
    enabled: !!conversationId && (active || hasDesktopActivity),
    refetchInterval: active ? 1200 : false,
  });

  const tasks = useMemo(
    () => collectBackgroundTasks(events, subtasks, desktopWaitsQuery.data?.waits, runId, active),
    [events, subtasks, desktopWaitsQuery.data?.waits, runId, active],
  );

  useEffect(() => {
    if (!tasks.length) return;
    setNowSec(Date.now() / 1000);
    const id = window.setInterval(() => setNowSec(Date.now() / 1000), 1000);
    return () => window.clearInterval(id);
  }, [tasks.length]);

  if (!tasks.length) return null;

  async function resumeDesktopWait(opId: string) {
    if (resumingOps[opId]) return;
    setResumingOps(old => ({ ...old, [opId]: true }));
    try {
      await api("/api/v2/desktop/resume", { conversationId, operationId: opId });
      toast({ id: `resume-desktop:${opId}`, title: t("已交回控制权，Modot 正在继续任务"), tone: "success", durationMs: 2400 });
      void desktopWaitsQuery.refetch();
    } catch (failure) {
      toast({
        id: `resume-desktop-err:${opId}`,
        title: t("继续桌面任务失败"),
        description: failure instanceof Error ? failure.message : String(failure),
        tone: "danger",
        durationMs: 3600,
      });
    } finally {
      setResumingOps(old => ({ ...old, [opId]: false }));
    }
  }

  async function stopDesktopWait(opId: string) {
    if (stoppingOps[opId]) return;
    setStoppingOps(old => ({ ...old, [opId]: true }));
    try {
      await api("/api/v2/desktop/stop", { conversationId, operationId: opId });
      toast({ id: `stop-desktop:${opId}`, title: t("已请求停止桌面任务"), tone: "info", durationMs: 2400 });
      void desktopWaitsQuery.refetch();
    } catch (failure) {
      toast({
        id: `stop-desktop-err:${opId}`,
        title: t("停止桌面任务失败"),
        description: failure instanceof Error ? failure.message : String(failure),
        tone: "danger",
        durationMs: 3600,
      });
    } finally {
      setStoppingOps(old => ({ ...old, [opId]: false }));
    }
  }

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
              {item.inputBadge && (
                <Badge tone={item.inputBadge.tone}>{t(item.inputBadge.label)}</Badge>
              )}
              <Badge tone={item.tone}>{t(item.statusLabel)}</Badge>
              <div className="bg-tasks-dock-actions">
                {item.desktopWait?.isHumanStep && (
                  <Button
                    variant="primary"
                    size="sm"
                    disabled={!!resumingOps[item.desktopWait.operationId]}
                    loading={!!resumingOps[item.desktopWait.operationId]}
                    onClick={() => void resumeDesktopWait(item.desktopWait!.operationId)}
                  >
                    {t(resumingOps[item.desktopWait.operationId] ? "正在继续…" : "我操作完了，继续")}
                  </Button>
                )}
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
                {item.desktopWait && (
                  <Button
                    variant="danger"
                    size="sm"
                    disabled={!!stoppingOps[item.desktopWait.operationId]}
                    loading={!!stoppingOps[item.desktopWait.operationId]}
                    onClick={() => void stopDesktopWait(item.desktopWait!.operationId)}
                  >
                    {t("停止")}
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
