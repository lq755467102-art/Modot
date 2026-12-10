// 展示当前检出目录的变更列表，并把翻页和写操作交给工作间处理。
import { APIError } from "./client";
import type { GitChangesPage, GitState } from "./domain";
import { PullRequestPane } from "./PullRequestPane";
import { useUiLanguage } from "./UiLanguage";

interface WorkroomChangesProps {
  workspaceId: string;
  git: GitState | undefined;
  changes: {
    data: GitChangesPage | undefined;
    isError: boolean;
    error: unknown;
    isPending: boolean;
  };
  staged: boolean;
  commitMessage: string;
  canWrite: boolean;
  prepareRevision: () => Promise<string>;
  hasPreviousPage: boolean;
  onSelectFile: (path: string) => void;
  onNextPage: (after: number, snapshot: string) => void;
  onRefresh: () => void;
  onStagedChange: (staged: boolean) => void;
  onCommitMessageChange: (message: string) => void;
  onGitAction: (action: string, paths: string[], extra?: object) => void;
  onError: (error: unknown) => void;
}

export function WorkroomChanges({
  workspaceId, git, changes, staged, commitMessage, canWrite, prepareRevision, hasPreviousPage,
  onSelectFile, onNextPage, onRefresh, onStagedChange, onCommitMessageChange, onGitAction, onError,
}: WorkroomChangesProps) {
  const { t } = useUiLanguage();
  return (
    <>
      <div className="section-title">
        代码变更{" "}
        <button onClick={() => onStagedChange(!staged)}>
          {staged ? "已暂存" : "未暂存"}
        </button>
        <button onClick={onRefresh}>{t("刷新")}</button>
      </div>
      {changes.isError ? (
        <p role="alert">{changes.error instanceof APIError && changes.error.code === "git_changes_changed"
          ? t("变更列表已变化，请从开头刷新") : t("Git 变更读取失败，请刷新。")}</p>
      ) : changes.isPending ? (
        <p role="status">{t("正在读取 Git 变更…")}</p>
      ) : !git?.available ? (
        <p>{git?.reason}</p>
      ) : (
        <>
          {git.revision && <small>revision {git.revision.slice(0, 10)}</small>}
          {!git.revision && <p className="muted">{t("共 {count} 项变更。点选文件查看差异。", {count: changes.data!.changeCount})}</p>}
          {git.files.map((f) => (
            <div className="change-row" key={f.path}>
              <button onClick={() => onSelectFile(f.path)}>
                <b>{f.status}</b> {f.path}
              </button>
              {canWrite && <><button
                title="暂存此文件"
                onClick={() => onGitAction("stage", [f.path])}
              >
                ＋
              </button>
              <button
                title="取消暂存"
                onClick={() => onGitAction("unstage", [f.path])}
              >
                −
              </button></>}
            </div>
          ))}
          {hasPreviousPage && <button onClick={onRefresh}>{t("从开头刷新")}</button>}
          {changes.data?.nextOffset != null && <button onClick={() => onNextPage(changes.data!.nextOffset!, changes.data!.snapshot)}>{t("下一批变更")}</button>}
          {canWrite ? <>
            <input
              aria-label="提交说明"
              placeholder="提交说明"
              value={commitMessage}
              onChange={(e) => onCommitMessageChange(e.target.value)}
            />
            <button
              disabled={git.protected}
              onClick={() =>
                onGitAction("commit", [], { message: commitMessage })
              }
            >
              提交已暂存内容
            </button>
            <button
              disabled={git.protected}
              onClick={() => {
                if (confirm("推送当前功能分支到 origin？"))
                  onGitAction("push", [], { confirm: true });
              }}
            >
              推送功能分支
            </button>
            <PullRequestPane
              key={workspaceId}
              workspaceId={workspaceId}
              git={git}
              prepareRevision={prepareRevision}
              onError={onError}
            />
            <button
              onClick={() => {
                const branch = prompt(
                  "新功能分支名称",
                  "agent/task-" + Date.now(),
                );
                if (branch) onGitAction("branch", [], { branch });
              }}
            >
              当前工作区新建功能分支
            </button>
          </> : <small className="muted">{t("暂存和提交需要核对完整版本。")}</small>}
        </>
      )}
    </>
  );
}
