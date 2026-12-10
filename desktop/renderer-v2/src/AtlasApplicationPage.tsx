// 独立的 Modot 全屏「图谱」内置应用：依托现有项目目录授权，以活体架构/逻辑推演/Vibe走向呈现整个工程。
import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "./client";
import type { Conversation, WorkroomContext } from "./generated";
import { ProjectWorkroom } from "./ProjectWorkroom";
import { useUiLanguage } from "./UiLanguage";
import { WorkroomAtlas } from "./WorkroomAtlas";
import { SharedAtlasProjects } from "./SharedAtlasProjects";
import type { AtlasSharedOpened } from "./generated";
import type { WorkroomFileTarget } from "./WorkroomChangeLink";
import type { AtlasActivity, AtlasFocusRequest } from "./workroomAtlasData";

function AtlasEmptyGuide({
  reasonTitle, reasonBody, projectThreads, onPickThread, onOpenConversation, onCreateFolder,
}: {
  reasonTitle: string;
  reasonBody: string;
  projectThreads: Conversation[];
  onPickThread: (thread: Conversation) => void;
  onOpenConversation?: () => void;
  onCreateFolder?: () => void;
}) {
  const { t } = useUiLanguage();
  return (
    <div className="atlas-application-body atlas-empty-body" data-atlas-empty-guide>
      <div className="atlas-empty-card">
        <div className="atlas-empty-head">
          <span className="atlas-empty-mark" aria-hidden="true">图</span>
          <div>
            <h2>{reasonTitle}</h2>
            <p>{reasonBody}</p>
          </div>
        </div>
        {projectThreads.length > 0 ? (
          <div className="atlas-empty-projects">
            <div className="atlas-empty-section-title">{t("直接点选已有项目打开图谱")}</div>
            <div className="atlas-empty-grid">
              {projectThreads.map(thread => (
                <button
                  key={thread.id}
                  type="button"
                  className="atlas-empty-project-btn"
                  data-atlas-pick-project={thread.projectId || thread.id}
                  onClick={() => onPickThread(thread)}
                >
                  <span className="atlas-empty-project-name">{thread.projectName || t("未命名项目")}</span>
                  <span className="atlas-empty-project-meta">{t("会话")} · {thread.title || thread.id}</span>
                  <span className="atlas-empty-project-go">{t("立即加载图谱")} →</span>
                </button>
              ))}
            </div>
          </div>
        ) : (
          <p className="atlas-empty-hint">{t("当前还没有绑定代码目录的项目会话。回到对话页关联本地代码目录后，这里会自动展示项目列表。")}</p>
        )}
        <div className="atlas-empty-actions">
          {onOpenConversation && (
            <button type="button" className="atlas-empty-primary" data-atlas-go-chat onClick={onOpenConversation}>
              {t("前往对话页关联目录")}
            </button>
          )}
          {onCreateFolder && (
            <button type="button" className="atlas-empty-secondary" onClick={onCreateFolder}>
              {t("为当前会话创建工作文件夹")}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

function AtlasAppBody({
  visible, ownerConversation, resourceId, scopeRevision, projectName, projectId,
  atlasActivity, focusRequest, projectThreads, onAutoBindThread, onPickThread,
  onFocusApplied, onOpenFile, onAtlasWatch, onOpenConversation,
}: {
  visible: boolean;
  ownerConversation: string;
  resourceId: string;
  scopeRevision: string;
  projectName: string;
  projectId: string | null;
  atlasActivity?: AtlasActivity;
  focusRequest?: AtlasFocusRequest;
  projectThreads: Conversation[];
  onAutoBindThread: (thread: Conversation) => void;
  onPickThread: (thread: Conversation) => void;
  onFocusApplied: (serial: number) => void;
  onOpenFile: (target: WorkroomFileTarget) => void;
  onAtlasWatch: (owner: string) => void;
  onOpenConversation?: () => void;
}) {
  const { t } = useUiLanguage();
  const watchOwner = visible && ownerConversation ? ownerConversation : "";
  useEffect(() => {
    if (!watchOwner) return;
    onAtlasWatch(watchOwner);
    return () => onAtlasWatch("");
  }, [watchOwner, onAtlasWatch]);

  const fallbackThread = useMemo(
    () => (projectId ? projectThreads.find(item => item.projectId === projectId) : undefined),
    [projectId, projectThreads],
  );

  useEffect(() => {
    if (!visible || ownerConversation || !fallbackThread) return;
    onAutoBindThread(fallbackThread);
  }, [visible, ownerConversation, fallbackThread, onAutoBindThread]);

  if (!ownerConversation) {
    if (fallbackThread) {
      return (
        <div className="atlas-application-body atlas-empty-body">
          <p className="workroom-atlas-message" role="status">{t("正在切换到该项目的授权会话以加载图谱…")}</p>
        </div>
      );
    }
    return (
      <AtlasEmptyGuide
        reasonTitle={t("当前项目暂无可用的授权会话")}
        reasonBody={t("Modot 的图谱按「已授权代码目录的会话」核验读权限并记录本轮改动。项目「{name}」暂未关联活跃会话，请先在对话页为该项目发起会话，或直接点选下方其他已有项目。", { name: projectName })}
        projectThreads={projectThreads}
        onPickThread={onPickThread}
        onOpenConversation={onOpenConversation}
      />
    );
  }

  return (
    <div className="atlas-application-body" data-atlas-app-body>
      <WorkroomAtlas
        key={JSON.stringify([ownerConversation, resourceId, scopeRevision])}
        owner={{ conversationId: ownerConversation, resourceId, scopeRevision }}
        activity={atlasActivity}
        fileRevision={atlasActivity?.owner === ownerConversation ? atlasActivity.latest : ""}
        visible={visible}
        focusRequest={focusRequest}
        onFocusApplied={onFocusApplied}
        onOpenFile={onOpenFile}
      />
    </div>
  );
}

export default function AtlasApplicationPage({
  conversationId, visible, atlasActivity, focusRequest, onClearFocusRequest, onFocusApplied,
  onOpenFile, onAtlasWatch, onSelectConversation, onOpenConversation, onOpenSharedProject,
}: {
  conversationId: string;
  visible: boolean;
  atlasActivity?: AtlasActivity;
  focusRequest?: AtlasFocusRequest;
  onClearFocusRequest: () => void;
  onFocusApplied: (serial: number) => void;
  onOpenFile: (target: WorkroomFileTarget) => void;
  onAtlasWatch: (owner: string) => void;
  onSelectConversation?: (id: string) => void;
  onOpenConversation?: () => void;
  onOpenSharedProject: (target: AtlasSharedOpened) => void;
}) {
  const { t } = useUiLanguage();
  const [pickedConversationId, setPickedConversationId] = useState("");
  const [showShared, setShowShared] = useState(false);
  useEffect(() => {
    if (focusRequest) setShowShared(false);
  }, [focusRequest]);
  useEffect(() => { setPickedConversationId(""); }, [conversationId, focusRequest?.serial]);

  const threadsQuery = useQuery<{ threads: Conversation[] }>({
    queryKey: ["atlas-project-threads"],
    queryFn: () => api("/api/v2/conversations/threads"),
    enabled: visible,
    staleTime: 10_000,
  });

  // Deduplicate to the most recent eligible conversation per project for clean 1-click switching.
  const projectThreads = useMemo(() => {
    const rows = (threadsQuery.data?.threads || [])
      .filter(item => item.projectId && !item.archived && !item.readonlyEvidence && !item.subtaskOf)
      .slice()
      .sort((a, b) => (b.created || 0) - (a.created || 0));
    const byProject = new Map<string, Conversation>();
    for (const row of rows) {
      if (row.projectId && !byProject.has(row.projectId)) byProject.set(row.projectId, row);
    }
    return [...byProject.values()];
  }, [threadsQuery.data]);

  const effectiveConversationId = pickedConversationId || conversationId;

  function pickThread(thread: Conversation, followConversation: () => void) {
    setPickedConversationId(thread.id);
    followConversation();
    onSelectConversation?.(thread.id);
  }

  function reasonFor(context: WorkroomContext) {
    if (context.status === "no_code") {
      return {
        title: t("当前会话所属项目还没有可读的代码目录"),
        body: t("图谱只能扫描已授权读取权限的代码目录。你可以直接在下方切换其他已有代码目录的项目，或回到对话页为当前项目添加代码目录。"),
      };
    }
    if (context.status === "readonly") {
      return {
        title: t("当前处于只读历史/委托视图"),
        body: t("只读审查视图不直接加载活体图谱。你可以直接在下方点选任一活跃项目打开图谱，或返回对话页切换会话。"),
      };
    }
    return {
      title: t("选择一个项目即可查看活体架构图谱"),
      body: t("图谱按已授权的代码目录与对应会话生成。你当前停留的聊天会话未绑定代码目录，直接点选下方任意已有项目即可立即加载（无需先切回聊天窗口）。"),
    };
  }

  return (
    <div className="atlas-application-surface" data-atlas-app>
      <div className="workroom-atlas-controls">
        <button type="button" data-atlas-shared-projects aria-pressed={showShared}
          onClick={() => setShowShared(value => !value)}>{t("共享项目")}</button>
      </div>
      {showShared ? <SharedAtlasProjects visible={visible} onOpen={onOpenSharedProject} /> : <ProjectWorkroom
        conversationId={effectiveConversationId}
        visible={visible}
        bindingRequest={focusRequest}
        onClearBindingRequest={onClearFocusRequest}
        renderUnavailable={({ context, createConversationFolder, followConversation }) => {
          const copy = reasonFor(context);
          return (
            <AtlasEmptyGuide
              reasonTitle={copy.title}
              reasonBody={copy.body}
              projectThreads={projectThreads}
              onPickThread={thread => pickThread(thread, followConversation)}
              onOpenConversation={onOpenConversation}
              onCreateFolder={context.status === "no_project" && effectiveConversationId ? createConversationFolder : undefined}
            />
          );
        }}
      >
        {(binding, context, followConversation) => (
          <AtlasAppBody
            visible={visible}
            ownerConversation={context.conversationId || ""}
            resourceId={binding.resourceId}
            scopeRevision={binding.scopeRevision}
            projectName={context.project?.name || t("图谱")}
            projectId={context.project?.id || null}
            atlasActivity={atlasActivity}
            focusRequest={focusRequest}
            projectThreads={projectThreads}
            onAutoBindThread={thread => {
              setPickedConversationId(thread.id);
              followConversation();
            }}
            onPickThread={thread => pickThread(thread, followConversation)}
            onFocusApplied={onFocusApplied}
            onOpenFile={onOpenFile}
            onAtlasWatch={onAtlasWatch}
            onOpenConversation={onOpenConversation}
          />
        )}
      </ProjectWorkroom>}
    </div>
  );
}
