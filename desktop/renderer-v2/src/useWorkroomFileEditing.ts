// 编辑和保存按标签实例结算。保存期间的新输入及冲突中的磁盘版本分别保留。
import { useEffect, type RefObject } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, APIError, queryString, wsPath } from "./client";
import type { FileContent } from "./generated";
import type { WorkroomFile } from "./WorkroomFileTabs";
import { needsFileReader } from "./useWorkroomFileNavigation";
import { useWorkspaceState } from "./WorkroomWorkspaceState";

type FileState = { pending: boolean; message: string; failed?: boolean };
type CreateFile = { path: string; pending: boolean; error: string };
type Conflict = { key: string; instance: string; disk: FileContent; draft: string };

type FileEditingOptions = {
  owner: string;
  workspace: string;
  base: string;
  folder: string;
  visible: boolean;
  active?: WorkroomFile;
  tabsRef: RefObject<WorkroomFile[]>;
  setTabs: (update: (old: WorkroomFile[]) => WorkroomFile[]) => void;
  openFile: (path: string) => Promise<boolean>;
  removeFile: (file: WorkroomFile) => void;
  refresh: () => Promise<unknown>;
  onSaved?: () => void;
  fail: (error: unknown) => void;
};

export function useWorkroomFileEditing({
  owner, workspace, base, folder, visible, active, tabsRef, setTabs, openFile, removeFile, refresh, onSaved, fail,
}: FileEditingOptions) {
  const [fileStates, setFileStates] = useWorkspaceState<Record<string, FileState>>(owner, "fileStates", {});
  const [fileLocks] = useWorkspaceState(owner, "fileLocks", () => new Set<string>());
  const [creating, setCreating] = useWorkspaceState<CreateFile | null>(owner, "creating", null);
  const [closing, setClosing] = useWorkspaceState<WorkroomFile | null>(owner, "closing", null);
  const [conflict, setConflict] = useWorkspaceState<Conflict | null>(owner, "conflict", null);

  const disk = useQuery<FileContent>({
    queryKey: ["disk", active?.workspaceId, active?.path],
    queryFn: () => api(wsPath(active!.workspaceId, "file") + "?path=" + queryString(active!.path)),
    enabled: visible && !!active && !active.readOnly && active.workspaceId === workspace,
    retry: (count, error) => !needsFileReader(error) && count < 3,
    refetchInterval: visible ? 5000 : false,
  });
  const diskNeedsReader = needsFileReader(disk.error);
  const largeOnDisk = disk.error instanceof APIError && disk.error.code === "large_file";
  useEffect(() => {
    if (!visible || !diskNeedsReader || !active || active.readOnly || active.draft !== active.text ||
        fileLocks.has(active.instance)) return;
    setTabs(old => old.map(file => {
      if (file.instance !== active.instance || file.readOnly || file.draft !== file.text) return file;
      const { instance, workspaceId, path, line } = file;
      return { instance, workspaceId, path, line, readOnly: true };
    }));
  }, [visible, disk.error, active]);

  function editDraft(target: WorkroomFile, text: string) {
    setTabs(old => old.map(file => !file.readOnly && file.workspaceId === target.workspaceId && file.path === target.path
      ? { ...file, draft: text } : file));
  }

  function clearFileState(instance: string) {
    setFileStates(old => {
      const next = { ...old };
      delete next[instance];
      return next;
    });
  }

  function fileState(target: WorkroomFile, value: FileState) {
    if (tabsRef.current.some(file => file.instance === target.instance))
      setFileStates(old => ({ ...old, [target.instance]: value }));
  }

  function newFile() {
    setCreating({ path: folder ? folder + "/" : "", pending: false, error: "" });
  }

  function changeCreatePath(path: string) {
    if (creating) setCreating({ ...creating, path, error: "" });
  }

  function cancelCreate() {
    if (!creating?.pending) setCreating(null);
  }

  async function createFile() {
    if (!creating || fileLocks.has("create")) return;
    const target = creating, path = target.path;
    if (!path.trim()) {
      setCreating({ ...target, error: "请输入文件相对路径。" });
      return;
    }
    fileLocks.add("create");
    setCreating({ ...target, pending: true, error: "" });
    try {
      await api(base + "/file", { path, text: "", create: true });
      setCreating(null);
      onSaved?.();
      void refresh();
      await openFile(path);
    } catch (error) {
      setCreating({ ...target, path, pending: false, error: error instanceof Error ? error.message : String(error) });
    } finally {
      fileLocks.delete("create");
    }
  }

  async function saveTarget(file: WorkroomFile) {
    const target = tabsRef.current.find(item => item.instance === file.instance);
    if (!target || target.readOnly || fileLocks.has(target.instance)) return false;
    if (target.draft === target.text) return true;
    const expected = target.draft;
    fileLocks.add(target.instance);
    fileState(target, { pending: true, message: "正在保存…" });
    try {
      const saved = await api<FileContent>(wsPath(target.workspaceId, "file"), {
        path: target.path, text: expected, expectedRevision: target.revision,
      });
      setTabs(old => old.map(current =>
        current.instance === target.instance && !current.readOnly && current.revision === target.revision
          ? { ...current, ...saved, draft: current.draft === expected ? saved.text : current.draft }
          : current));
      const latest = tabsRef.current.find(item => item.instance === target.instance);
      const clean = !!latest && !latest.readOnly && latest.draft === saved.text && latest.revision === saved.revision;
      fileState(target, { pending: false, message: clean ? "已保存" : "已保存提交版本，后续编辑仍未保存。" });
      onSaved?.();
      void refresh();
      return clean;
    } catch (error) {
      let message = error instanceof Error ? error.message : String(error);
      if (error instanceof APIError && error.code === "revision_conflict" &&
          tabsRef.current.some(file => file.instance === target.instance)) {
        try {
          const disk = await api<FileContent>(wsPath(target.workspaceId, "file") + "?path=" + queryString(target.path));
          const latest = tabsRef.current.find(file => file.instance === target.instance);
          if (latest && !latest.readOnly)
            setConflict({ key: target.workspaceId + ":" + target.path, instance: target.instance, disk, draft: latest.draft });
        } catch (readError) {
          message += "；磁盘版本读取失败：" + (readError instanceof Error ? readError.message : String(readError));
        }
      }
      fileState(target, { pending: false, message, failed: true });
      return false;
    } finally {
      fileLocks.delete(target.instance);
    }
  }

  function saveFile() {
    return active ? saveTarget(active) : Promise.resolve(false);
  }

  function closeFile(file: WorkroomFile) {
    const latest = tabsRef.current.find(item => item.instance === file.instance);
    if (!latest) return;
    if (!latest.readOnly && (latest.draft !== latest.text || fileLocks.has(file.instance))) setClosing(latest);
    else removeFile(latest);
  }

  async function saveAndClose() {
    if (closing && await saveTarget(closing)) {
      setClosing(null);
      removeFile(closing);
    }
  }

  function discardAndClose() {
    if (!closing) return;
    setClosing(null);
    removeFile(closing);
  }

  function cancelClose() {
    if (closing && !fileStates[closing.instance]?.pending) setClosing(null);
  }

  async function compareDisk() {
    if (!active || active.readOnly) return;
    try {
      const disk = await api<FileContent>(wsPath(active.workspaceId, "file") + "?path=" + queryString(active.path));
      setConflict({ key: active.workspaceId + ":" + active.path, instance: active.instance, disk, draft: active.draft });
    } catch (error) {
      fail(error);
    }
  }

  function resolveConflict(keepDraft: boolean) {
    if (!conflict) return;
    const { instance, disk } = conflict;
    setTabs(old => old.map(file => file.instance === instance && !file.readOnly
      ? { ...file, ...disk, draft: keepDraft ? file.draft : disk.text } : file));
    clearFileState(instance);
    setConflict(null);
  }

  function closeConflict() {
    setConflict(null);
  }

  return {
    disk, diskNeedsReader, largeOnDisk, fileStates, clearFileState, editDraft, saveFile,
    creating, newFile, changeCreatePath, createFile, cancelCreate,
    closing, closeFile, cancelClose, saveAndClose, discardAndClose,
    conflict, compareDisk, resolveConflict, closeConflict,
  };
}
