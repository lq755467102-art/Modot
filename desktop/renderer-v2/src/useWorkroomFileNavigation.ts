// 管理检出目录内的文件标签和阅读位置。异步读盘完成后，只有最新选择能激活标签。
import { useEffect, useRef, useState, type RefObject } from "react";
import type { ReactCodeMirrorRef } from "@uiw/react-codemirror";
import { api, APIError, loadJSON, queryString, saveJSON } from "./client";
import type { UIAction, UIState } from "./domain";
import type { EditorPosition } from "./EditorView";
import type { FileContent, WorkroomContext } from "./generated";
import { useUiLanguage } from "./UiLanguage";
import type { WorkroomFileRequest } from "./WorkroomChangeLink";
import type { WorkroomFile } from "./WorkroomFileTabs";
import { useWorkspaceState } from "./WorkroomWorkspaceState";
import { windowTabs } from "./workroomWindowDrafts";

export function needsFileReader(error: unknown) {
  return error instanceof APIError && ["large_file", "binary", "encoding"].includes(error.code);
}

type FileNavigationOptions = {
  owner: string;
  workspace?: string;
  base: string;
  primary: boolean;
  ui: UIState;
  current: RefObject<UIState>;
  container: RefObject<HTMLDivElement | null>;
  fileRequest?: WorkroomFileRequest;
  dispatch: (action: UIAction) => void;
  setFolder: (path: string) => void;
  closeQuickOpen: () => void;
  setError: (message: string) => void;
  onFileRemoved: (instance: string) => void;
};

type FileJump = { request: WorkroomFileRequest; active: () => boolean };

export function useWorkroomFileNavigation({
  owner, workspace, base, primary, ui, current, container, fileRequest,
  dispatch, setFolder, closeQuickOpen, setError, onFileRemoved,
}: FileNavigationOptions) {
  const { t } = useUiLanguage();
  const [tabs, updateTabs] = useWorkspaceState<WorkroomFile[]>(owner, "tabs", () =>
    windowTabs(owner, primary).map(file => ({ ...file, instance: crypto.randomUUID() })));
  const tabsRef = useRef(tabs);
  tabsRef.current = tabs;
  const [positions, setPositions] = useWorkspaceState<Record<string, EditorPosition>>(owner, "positions", () =>
    loadJSON("workroom-positions:" + owner, {}));
  const editor = useRef<ReactCodeMirrorRef>(null);
  const fileChoice = useRef(0);
  const [fileJump, setFileJump] = useState<{ path: string; line: number; serial: number }>();
  const [locationNote, setLocationNote] = useState<{ path: string; message: string }>();
  const active = tabs.find(file => file.workspaceId + ":" + file.path === ui.activeFile);
  const openFiles = tabs.filter(file => file.workspaceId === ui.workspaceId);

  useEffect(() => { saveJSON("workroom-positions:" + owner, positions); }, [positions, owner]);
  useEffect(() => {
    const view = editor.current?.view;
    if (view && active?.line && !positions[active.path]) {
      const line = view.state.doc.line(Math.max(1, Math.min(active.line, view.state.doc.lines)));
      view.dispatch({ selection: { anchor: line.from }, scrollIntoView: true });
    }
  }, [active?.path, active?.line]);

  function clearLocationNote() {
    setLocationNote(undefined);
  }

  function setTabs(update: (old: WorkroomFile[]) => WorkroomFile[]) {
    updateTabs(old => {
      const next = update(old);
      tabsRef.current = next;
      return next;
    });
  }

  function rememberPosition(path: string, position: EditorPosition) {
    setPositions(old => {
      const previous = old[path];
      return previous && Object.keys(position).every(key => previous[key as keyof EditorPosition] === position[key as keyof EditorPosition])
        ? old : { ...old, [path]: position };
    });
  }

  function selectFile(key: string) {
    fileChoice.current++;
    dispatch({ type: "file", key });
  }

  function removeFile(file: WorkroomFile) {
    const index = tabsRef.current.findIndex(item => item.instance === file.instance);
    if (index < 0) return;
    const remaining = tabsRef.current.filter(item => item.instance !== file.instance);
    const key = file.workspaceId + ":" + file.path;
    const next = current.current.activeFile === key ? remaining[Math.min(index, remaining.length - 1)]
      : remaining.find(item => item.workspaceId + ":" + item.path === current.current.activeFile);
    const nextKey = next ? next.workspaceId + ":" + next.path : "";
    setTabs(() => remaining);
    if (current.current.activeFile === key) selectFile(nextKey);
    onFileRemoved(file.instance);
    requestAnimationFrame(() => {
      const root = container.current;
      if (!root || root.closest("[hidden],[inert]")) return;
      const target = Array.from(root.querySelectorAll<HTMLButtonElement>("[data-file-select]")).find(item => item.dataset.fileSelect === nextKey)
        || root.closest(".project-workroom")?.querySelector<HTMLButtonElement>("[data-workroom-quick-open]");
      target?.focus();
    });
  }

  async function openFile(path: string, line?: number, jump?: FileJump) {
    if (!workspace) return false;
    const choice = ++fileChoice.current;
    const key = workspace + ":" + path;
    try {
      const opened = tabsRef.current.some(tab => tab.workspaceId + ":" + tab.path === key);
      let file: WorkroomFile | undefined;
      if (jump || !opened) {
        const tab = { path, workspaceId: workspace, instance: crypto.randomUUID() };
        try {
          const content = await api<FileContent>(base + "/file?path=" + queryString(path).replaceAll("..", "%2E%2E"));
          file = { ...content, ...tab, draft: content.text };
        } catch (error) {
          if (!needsFileReader(error)) throw error;
          file = { ...tab, readOnly: true };
        }
      }
      if (jump && (!jump.active() || choice !== fileChoice.current)) return false;
      const exists = tabsRef.current.find(tab => tab.workspaceId + ":" + tab.path === key);
      if (jump && file) {
        const modified = !!exists && !exists.readOnly && exists.draft !== exists.text;
        const matchesRecord = !file.readOnly && file.revision === jump.request.revision;
        line = !modified && matchesRecord ? jump.request.line : undefined;
        const message = modified ? "已打开未保存的文件草稿。历史行号可在代码审查中查看。"
          : file.readOnly ? "已分页只读打开。历史行号可在代码审查中查看。"
          : !matchesRecord ? "文件已更新，已打开磁盘上的版本。历史行号可在代码审查中查看。" : "";
        const git = jump.request.gitComparison;
        const gitNote = git && !git.matches
          ? git.localHead
            ? t("当前检出与 PR 提交不同，已打开本地文件。") + " " + git.localHead.slice(0, 8) + " / " + git.prHead.slice(0, 8)
            : t("未能核对本地 Git 提交，已打开本地文件。")
          : "";
        setLocationNote(message || gitNote ? { path, message: [gitNote, message].filter(Boolean).join(" ") } : undefined);
        setFileJump(line ? { path, line, serial: jump.request.serial } : undefined);
        if (ui.layout === "review") dispatch({ type: "layout", layout: "develop" });
        dispatch({ type: "navigation", navigation: "files" });
        setFolder(path.split("/").slice(0, -1).join("/"));
        if (exists && !modified) {
          const refreshed: WorkroomFile = { ...file, instance: exists.instance, line };
          setTabs(old => old.map(tab => tab.instance === exists.instance ? refreshed : tab));
        }
      } else if (!jump && choice === fileChoice.current) {
        setLocationNote(undefined);
        setFileJump(undefined);
      }
      if (line !== undefined) setPositions(old => {
        const next = { ...old };
        delete next[path];
        return next;
      });
      if (exists && line !== undefined && line !== exists.line)
        setTabs(old => old.map(tab => tab === exists ? { ...tab, line } : tab));
      if (!exists && file) {
        const openedFile = { ...file, line };
        setTabs(old => old.some(tab => tab.workspaceId + ":" + tab.path === key) ? old : [...old, openedFile]);
      }
      if (current.current.workspaceId === workspace && choice === fileChoice.current) {
        dispatch({ type: "file", key });
        closeQuickOpen();
      }
      return true;
    } catch (error) {
      if (!jump || jump.active()) setError(error instanceof Error ? error.message : String(error));
      return false;
    }
  }

  const lineJump = fileJump?.serial === fileRequest?.serial && fileJump?.path === active?.path ? fileJump : undefined;
  return {
    active, tabs, openFiles, tabsRef, setTabs, positions, rememberPosition, editor, lineJump,
    locationNote, clearLocationNote, openFile, selectFile, removeFile,
  };
}

type FileRequestOptions = {
  visible: boolean;
  workspace?: string;
  resourceId: string;
  conversationId: WorkroomContext["conversationId"];
  fileRequest?: WorkroomFileRequest;
  activePath?: string;
  openFile: (path: string, line?: number, jump?: FileJump) => Promise<boolean>;
  clearLocationNote: () => void;
  setError: (message: string) => void;
};

// 接收带有会话与检出目录归属的文件请求，标签提交后再发回执。
export function useWorkroomFileRequest({
  visible, workspace, resourceId, conversationId, fileRequest, activePath,
  openFile, clearLocationNote, setError,
}: FileRequestOptions) {
  const fileHandled = useRef(0);
  const [agentFileResult, setAgentFileResult] = useState<{ serial: number; opened: boolean }>();
  useEffect(() => {
    if (!visible || !workspace || !fileRequest || fileRequest.serial === fileHandled.current ||
      fileRequest.resourceId !== resourceId || fileRequest.conversationId !== conversationId) return;
    let live = true;
    clearLocationNote();
    setError("");
    void openFile(fileRequest.path, undefined, { request: fileRequest, active: () => live }).then(opened => {
      if (!live) return;
      fileHandled.current = fileRequest.serial;
      if (fileRequest.agentRequestId) setAgentFileResult({ serial: fileRequest.serial, opened });
    });
    return () => { live = false; };
  }, [visible, workspace, fileRequest, resourceId, conversationId]);

  // 当前标签页提交到界面后才回报已打开。
  useEffect(() => {
    if (!visible || !fileRequest?.agentRequestId || agentFileResult?.serial !== fileRequest.serial) return;
    if (agentFileResult.opened && activePath !== fileRequest.path) return;
    void api("/api/v2/workroom/file-open-response", {
      conversationId: fileRequest.conversationId, id: fileRequest.agentRequestId,
      state: agentFileResult.opened ? "opened" : "failed",
    }).catch(() => { /* 原工具可能已停止等待。 */ });
    setAgentFileResult(undefined);
  }, [visible, fileRequest, agentFileResult, activePath]);
}
