// 解析工作间的项目和实际检出目录，按资料范围版本确认打开结果。
import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, loadJSON, saveJSON } from "./client";
import type { ConversationScope, Project, WorkroomContext, WorkroomOpened } from "./generated";
import type { WorkroomFileTarget } from "./WorkroomChangeLink";

export type WorkroomBindingRequest = Pick<WorkroomFileTarget, "conversationId" | "resourceId" | "scopeRevision" | "kind">;

export function useProjectWorkroomBinding(
  conversationId: string,
  visible: boolean,
  bindingRequest: WorkroomBindingRequest | undefined,
  onClearBindingRequest: () => void,
) {
  const queryClient = useQueryClient();
  const [selection, setSelection] = useState(() => loadJSON<string>("workroom-selection", "follow"));
  const [roots, setRoots] = useState(() => loadJSON<Record<string, string>>("workroom-project-roots", {}));
  const [opened, setOpened] = useState<{ key: string; value: WorkroomOpened }>();
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => { saveJSON("workroom-selection", selection); }, [selection]);

  const source: Record<string, string> = bindingRequest ? { conversationId: bindingRequest.conversationId }
    : selection === "follow" ? (conversationId ? { conversationId } : {}) : { projectId: selection };
  const sourceKey = JSON.stringify(source);
  const projects = useQuery<{ projects: Project[] }>({
    queryKey: ["workroom-projects"], queryFn: () => api("/api/v2/projects"), enabled: visible,
  });
  const view = useQuery<WorkroomContext>({
    queryKey: ["workroom-context", sourceKey, bindingRequest?.scopeRevision],
    queryFn: () => api("/api/v2/workroom?" + new URLSearchParams(source).toString()),
    enabled: visible, refetchInterval: visible ? 2500 : false,
  });
  const context = view.data;
  const chatSource = { conversationId };
  const pinned = visible && !!source.projectId && !!conversationId;
  const chatView = useQuery<WorkroomContext>({
    queryKey: ["workroom-context", JSON.stringify(chatSource), undefined],
    queryFn: () => api("/api/v2/workroom?" + new URLSearchParams(chatSource).toString()),
    enabled: pinned, refetchInterval: pinned ? 2500 : false,
  });
  const liveChat = source.conversationId ? context : pinned && !chatView.error ? chatView.data : undefined;
  useEffect(() => {
    if (!visible || !liveChat?.conversationId) return;
    const queryKey = ["scope", liveChat.conversationId];
    const cached = queryClient.getQueryData<ConversationScope>(queryKey);
    if (cached && cached.revision !== liveChat.scopeRevision)
      void queryClient.invalidateQueries({ queryKey, exact: true });
  }, [visible, liveChat?.conversationId, liveChat?.scopeRevision, queryClient]);

  const rootPreferenceKey = sourceKey + ":" + JSON.stringify(context?.importLocation ?? null);
  const requestScopeMatches = !bindingRequest?.scopeRevision || bindingRequest.scopeRevision === context?.scopeRevision;
  const selectedRoot = bindingRequest
    ? (requestScopeMatches && context?.conversationId === bindingRequest.conversationId
        ? context.roots.find(root => root.resourceId === bindingRequest.resourceId) : undefined)
    : context?.roots.find(root => root.originResourceId === roots[rootPreferenceKey]) ||
      context?.roots.find(root => root.resourceId === context.importLocation?.resourceId) ||
      context?.roots.find(root => root.originResourceId === roots[context.project?.id || ""]) || context?.roots[0];
  const chatRoot = pinned && liveChat?.status === "ready" && liveChat.conversationId === conversationId && liveChat.project?.id === source.projectId
    ? liveChat.roots.find(item => item.originResourceId === selectedRoot?.originResourceId) : undefined;
  const root = chatRoot ?? selectedRoot;
  const bindingContext = chatRoot ? liveChat : context;
  const bindingSource = chatRoot ? chatSource : source;
  const locationUnavailable = !!bindingRequest && !!context && !root;
  const key = JSON.stringify(bindingSource) + ":" + (bindingContext?.scopeRevision || "") + ":" + (root?.resourceId || "");
  useEffect(() => {
    let live = true;
    if (!visible || !bindingContext || bindingContext.status !== "ready" || !root || opened?.key === key && !error) return;
    setError("");
    api<WorkroomOpened>("/api/v2/workroom/open", { ...bindingSource, resourceId: root.resourceId, scopeRevision: bindingContext.scopeRevision })
      .then(value => { if (live) setOpened({ key, value }); })
      .catch(reason => { if (live) setError(reason instanceof Error ? reason.message : String(reason)); });
    return () => { live = false; };
  }, [key, visible, retry]);
  const readyBinding = !view.error && !error && context?.status === "ready" && opened?.key === key &&
    opened.value.resourceId === root?.resourceId && bindingContext ? { opened: opened.value, context: bindingContext } : undefined;

  function selectProject(value: string) {
    onClearBindingRequest();
    setError("");
    setSelection(value);
  }

  function selectRoot(id: string) {
    if (bindingRequest) {
      setSelection("follow");
      onClearBindingRequest();
    }
    const value = { ...roots, [rootPreferenceKey]: id };
    setRoots(value);
    saveJSON("workroom-project-roots", value);
  }

  function followConversation() {
    onClearBindingRequest();
    setSelection("follow");
  }

  function refreshBinding() {
    setError("");
    setOpened(undefined);
    setRetry(value => value + 1);
    void view.refetch();
    void projects.refetch();
  }

  async function attachRepository(conversation: string, scopeRevision: string) {
    try {
      const path = await window.workbench.chooseProject();
      if (!path) return false;
      await api<{ resourceId: string }>("/api/v2/workroom/attach-repository", {
        conversationId: conversation, path, scopeRevision, confirm: true,
      });
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["scope", conversation], exact: true }),
        view.refetch(),
      ]);
      return true;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
      return false;
    }
  }

  function createConversationFolder() {
    void api("/api/v2/workroom/folders", { conversationId }).then(() => view.refetch()).catch(error => setError(error.message));
  }

  return {
    selection, projects: projects.data?.projects, context, root, readyBinding, locationUnavailable,
    bindingError: view.error || error ? error || (view.error instanceof Error ? view.error.message : "无法读取项目范围。") : undefined,
    selectProject, selectRoot, followConversation, refreshBinding, attachRepository, createConversationFolder,
  };
}
