// 管理当前会话的草稿、独立的临时产物和已写回的版本。
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "./client";
import { RetainedDialog } from "./RetainedDialog";

type Change = {
  id: string; taskId: string; projectPath: string; branch?: string; paths: string[];
  pathCount: number; active: boolean; uncertain: boolean; reverted?: boolean; updated: number;
};
type Output = {
  id: string; taskId: string; directory: string; names: string[]; hasMore: boolean; updated: number;
};
type ProjectFiles = { drafts: Change[]; rollbacks: Change[]; outputs: Output[] };
type Action = { kind: keyof ProjectFiles; id: string; action: "writeback" | "discard" | "rollback" | "clear" };

const actionLabels = { writeback: "写回草稿", discard: "丢弃草稿", rollback: "回滚改动", clear: "清理临时产物" };
const confirmation = {
  writeback: "将这批草稿写回项目。写回前会保留可回滚的原版。",
  discard: "丢弃这批未写回的草稿？项目原文件不受影响。",
  rollback: "把这批改动恢复到写回前的版本？",
  clear: "清理这个任务的临时产物？已写回的文件和草稿不受影响。",
};
const done = { writeback: "已写回，可回滚。", discard: "草稿已丢弃。", rollback: "已回滚这批改动。", clear: "临时产物已清理。" };

export function ProjectWork({ conversationId }: { conversationId: string }) {
  const [open, setOpen] = useState(false);
  const [choice, setChoice] = useState<Action>();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [failure, setFailure] = useState("");
  const path = "/api/v2/conversations/threads/" + encodeURIComponent(conversationId) + "/project-work";
  const query = useQuery({
    queryKey: [path], queryFn: () => api<ProjectFiles>(path),
    enabled: open, refetchInterval: open ? 3500 : false, retry: false,
  });

  async function execute(action: Action) {
    setBusy(true);
    setFailure("");
    setNotice("");
    try {
      await api(path + "/" + action.kind + "/" + action.id, {
        action: action.action, confirm: true,
      }, true);
      setNotice(done[action.action]);
    } catch (error) {
      setFailure((error as Error).message);
    } finally {
      setChoice(undefined);
      setBusy(false);
      void query.refetch();
    }
  }

  async function openOutput(id: string) {
    setFailure("");
    try {
      await window.workbench.openProjectOutput({ conversationId, id });
    } catch (error) {
      setFailure((error as Error).message);
    }
  }

  function change(row: Change, kind: "drafts" | "rollbacks") {
    const details = row.branch ? row.projectPath + " · " + row.branch : row.projectPath;
    const disabled = busy || row.active || row.uncertain;
    return <li key={row.id}>
      <div className="project-work-location" title={details}>{details}</div>
      <small>任务 {row.taskId.slice(0, 8)} · {new Date(row.updated * 1000).toLocaleString()}</small>
      <details><summary>{row.pathCount} 个文件或目录</summary>
        <ul>{row.paths.map(name => <li key={name}>{name}</li>)}</ul>
        {row.pathCount > row.paths.length && <small>还有 {row.pathCount - row.paths.length} 项</small>}
      </details>
      {row.active && <small>运行中</small>}
      {row.uncertain && <small>写回状态待核对</small>}
      <div className="project-work-actions">
        {kind === "drafts" ? <>
          <button disabled={disabled} onClick={() => setChoice({kind, id: row.id, action: "writeback"})}>写回</button>
          <button disabled={disabled} onClick={() => setChoice({kind, id: row.id, action: "discard"})}>丢弃草稿</button>
        </> : row.reverted ? <small>已回滚</small> :
          <button disabled={disabled} onClick={() => setChoice({kind, id: row.id, action: "rollback"})}>回滚</button>}
      </div>
    </li>;
  }

  return <>
    <button type="button" className="project-activity-trigger" onClick={() => { setOpen(true); setFailure(""); setNotice(""); }}>
      草稿与产物
    </button>
    <RetainedDialog open={open} label="草稿与产物" onClose={() => { setOpen(false); setChoice(undefined); }}>
      <div className="project-work">
        {query.isPending && <p role="status">正在读取</p>}
        {(failure || query.error) && <p role="alert">{failure || query.error?.message}</p>}
        {notice && <p role="status">{notice}</p>}
        {choice && <div className="project-work-confirm">
          <p>{confirmation[choice.action]}</p>
          <div className="project-work-actions">
            <button type="button" disabled={busy} onClick={() => setChoice(undefined)}>取消</button>
            <button type="button" disabled={busy} onClick={() => void execute(choice)}>{actionLabels[choice.action]}</button>
          </div>
        </div>}
        {query.data && <>
          <section aria-label="未写回的草稿"><h3>未写回的草稿</h3>
            {query.data.drafts.length ? <ul>{query.data.drafts.map(row => change(row, "drafts"))}</ul> : <p>暂无草稿</p>}
          </section>
          <section aria-label="临时产物"><h3>临时产物</h3>
            {query.data.outputs.length ? <ul>{query.data.outputs.map(row => <li key={row.id}>
              <div className="project-work-location" title={row.directory}>{row.directory}</div>
              <small>任务 {row.taskId.slice(0, 8)} · {new Date(row.updated * 1000).toLocaleString()}</small>
              <details><summary>文件与目录</summary><ul>{row.names.map(name => <li key={name}>{name}</li>)}</ul>
                {row.hasMore && <small>打开文件夹查看其余项目</small>}
              </details>
              <div className="project-work-actions">
                <button type="button" disabled={busy} onClick={() => void openOutput(row.id)}>打开文件夹</button>
                <button type="button" disabled={busy} onClick={() => setChoice({kind: "outputs", id: row.id, action: "clear"})}>清理</button>
              </div>
            </li>)}</ul> : <p>暂无临时产物</p>}
          </section>
          <section aria-label="已写回的改动"><h3>已写回的改动</h3>
            {query.data.rollbacks.length ? <ul>{query.data.rollbacks.map(row => change(row, "rollbacks"))}</ul> : <p>暂无可回滚的改动</p>}
          </section>
        </>}
      </div>
    </RetainedDialog>
  </>;
}
