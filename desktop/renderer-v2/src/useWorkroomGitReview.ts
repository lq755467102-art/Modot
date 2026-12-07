// 变更页按快照翻页，审查意见按实际看到的差异版本保存。
import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, queryString } from "./client";
import type { GitChangesPage, GitHead } from "./domain";
import { toolExcerpt } from "./ToolHandoff";
import { useUiLanguage } from "./UiLanguage";
import { useWorkspaceState } from "./WorkroomWorkspaceState";

type GitReviewOptions = {
  owner: string;
  workspaceId: string;
  workspace?: string;
  base: string;
  visible: boolean;
  viewingChanges: boolean;
  refresh: () => Promise<void>;
  fail: (error: unknown) => void;
};

type Finding = {
  id: string;
  revision: string;
  path: string | null;
  line: number | null;
  text: string;
  state?: string;
  resolution?: string;
};

type WorkroomDiff = { text: string; revision: string | null; truncated: boolean };

export function useWorkroomGitReview({
  owner, workspaceId, workspace, base, visible, viewingChanges, refresh, fail,
}: GitReviewOptions) {
  const { t } = useUiLanguage();
  const [diffFile, setDiffFile] = useWorkspaceState(owner, "diffFile", "");
  const [staged, setStaged] = useWorkspaceState(owner, "staged", false);
  const [commitMessage, setCommitMessage] = useWorkspaceState(owner, "commitMessage", "");
  const [reviewText, setReviewText] = useWorkspaceState(owner, "reviewText", "");
  const [reviewLine, setReviewLine] = useWorkspaceState(owner, "reviewLine", 1);
  const [changeCursor, setChangeCursor] = useState({ after: 0, snapshot: "" });

  const gitHead = useQuery<GitHead>({
    queryKey: ["git-head", workspace],
    queryFn: () => api(base + "/git?view=head"),
    enabled: visible && !!workspace,
    refetchInterval: visible ? 5000 : false,
  });
  const showingChanges = visible && !!workspace && viewingChanges;
  const changes = useQuery<GitChangesPage>({
    queryKey: ["git-changes", workspace, changeCursor.after, changeCursor.snapshot],
    queryFn: () => api(base + "/git?view=changes&after=" + changeCursor.after +
      (changeCursor.snapshot ? "&snapshot=" + queryString(changeCursor.snapshot) : "")),
    enabled: showingChanges,
    retry: false,
  });
  const git = showingChanges ? changes.data?.git : undefined;
  const previewOnly = !!git?.available && !git.revision;
  const reviews = useQuery<{ reviews: Finding[] }>({
    queryKey: ["reviews", workspace],
    queryFn: () => api(base + "/reviews"),
    enabled: showingChanges,
  });
  const diff = useQuery<WorkroomDiff>({
    queryKey: ["diff", workspace, diffFile, staged, git?.revision ?? changes.data?.snapshot],
    queryFn: () => api(base + "/diff?path=" + queryString(diffFile) +
      "&staged=" + (staged ? "1" : "0") + (previewOnly ? "&view=preview" : "")),
    enabled: showingChanges && !!git?.available && (!previewOnly || !!diffFile),
    retry: false,
  });

  useEffect(() => {
    setDiffFile("");
    setChangeCursor({ after: 0, snapshot: "" });
  }, [workspaceId]);

  function selectChangePage(after: number, snapshot: string) {
    setDiffFile("");
    setChangeCursor({ after, snapshot });
  }

  function refreshChanges() {
    if (changeCursor.after) {
      selectChangePage(0, "");
    } else {
      setDiffFile("");
      void changes.refetch();
    }
  }

  function revisionLabel(revision: string) {
    return git?.revision ? (revision === git.revision ? "当前版本" : "历史版本") : t("记录版本");
  }

  // 暂存补丁时使用差异版本，其他 Git 操作使用变更列表的版本。
  async function gitAction(action: string, paths: string[] = [], extra: object = {}) {
    if (!git?.revision) return;
    try {
      await api(base + "/git", { action, paths, expectedRevision: git.revision, ...extra });
      await refresh();
    } catch (error) {
      fail(error);
    }
  }

  async function addReview() {
    if (!diff.data?.revision || !reviewText.trim()) return;
    try {
      await api(base + "/reviews", {
        path: diffFile,
        line: reviewLine,
        text: reviewText,
        expectedRevision: diff.data.revision,
      });
      setReviewText("");
      await refresh();
    } catch (error) {
      fail(error);
    }
  }

  async function resolveReview(finding: Finding, reason: string) {
    if (!git?.revision) return;
    try {
      await api(base + "/reviews", {
        id: finding.id,
        state: finding.state === "resolved" ? "open" : "resolved",
        reason,
        expectedRevision: git.revision,
      });
      await refresh();
    } catch (error) {
      fail(error);
    }
  }

  function diffReference() {
    if (!diff.data) return;
    return toolExcerpt("代码差异：" + (diffFile || "全部文件"), {
      workspace,
      path: diffFile || null,
      revision: diff.data.revision,
      layer: staged ? "staged" : "working",
    }, diff.data.text, diff.data.truncated);
  }

  return {
    gitHead, git, diffFile, diffReference, revisionLabel,
    changeList: {
      git, changes, staged, commitMessage,
      hasPreviousPage: changeCursor.after > 0,
      onSelectFile: setDiffFile,
      onNextPage: selectChangePage,
      onRefresh: refreshChanges,
      onStagedChange: setStaged,
      onCommitMessageChange: setCommitMessage,
      onGitAction: gitAction,
    },
    versionReview: {
      diff, diffFile, staged, gitAction, reviews, reviewText, setReviewText, reviewLine, setReviewLine,
      revisionLabel, addReview, resolveReview, canResolve: !!git?.revision,
    },
  };
}
