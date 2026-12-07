// 展示当前会话的资料、任务与运行记录。草稿和会话操作由聊天页持有。
import { ApplicationPane } from "./ApplicationPane";
import { ArtifactPane } from "./ArtifactPane";
import { CodeActivity } from "./CodeActivity";
import { CorrectionQueue } from "./Corrections";
import { DebugEvidence } from "./DebugEvidence";
import { DelegationControl } from "./DelegationControl";
import { DeliveryReview } from "./DeliveryReview";
import { DiscussionContext } from "./DiscussionContext";
import type { Conversation, ConversationScope, Delegation, RestorationPlan } from "./generated";
import { IntegrationPane } from "./IntegrationPane";
import { RuntimeModelBadge } from "./LegacyRunStatus";
import { ProjectScope } from "./ProjectScope";
import { RestorationHistory } from "./RestorationControl";
import { SubtaskPane } from "./SubtaskPane";
import { useUiLanguage } from "./UiLanguage";

const panes = [["materials", "资料与成果"], ["task", "任务与验收"], ["records", "运行记录"]] as const;
export type ConversationWorkflowPane = (typeof panes)[number][0];

interface ConversationWorkflowSettingsProps {
  conversationId: string;
  thread?: Conversation;
  scope?: ConversationScope;
  pane: ConversationWorkflowPane;
  settingsVisible: boolean;
  artifactFocus?: { id: string; version: string };
  modelsUnavailable: boolean;
  executionError: Error | null;
  onPane: (pane: ConversationWorkflowPane) => void;
  onScopeChanged: () => void;
  onScopeBusy: (busy: boolean) => void;
  onError: (error: unknown) => void;
  onAppendDraft: (text: string) => void;
  onSelectConversation: (id: string) => void;
  onDraftDelegation: (job: Delegation) => Promise<void>;
  onInspect: (id: string) => void;
  onResumeCorrections: () => Promise<void>;
  onDelegateRestoration: (plan: RestorationPlan) => Promise<void>;
  onOpenAgents: () => void;
  onOpenSettings: () => void;
  onWorkbench: () => void;
}

export function ConversationWorkflowSettings({
  conversationId, thread, scope, pane, settingsVisible, artifactFocus, modelsUnavailable, executionError,
  onPane, onScopeChanged, onScopeBusy, onError, onAppendDraft, onSelectConversation, onDraftDelegation,
  onInspect, onResumeCorrections, onDelegateRestoration, onOpenAgents, onOpenSettings, onWorkbench,
}: ConversationWorkflowSettingsProps) {
  const { t } = useUiLanguage();
  const canManage = !thread?.readonlyEvidence && !thread?.subtaskOf;
  const runActive = !!thread?.runtime?.active;
  return <>
    <nav className="workflow-nav" aria-label={t("会话资料与任务")}>
      {panes.map(([id, title]) =>
        <button key={id} data-workflow-target={id} aria-pressed={pane === id}
          onClick={() => onPane(id)}>{t(title)}</button>)}
    </nav>
    <section className="workflow-options" data-workflow-pane="materials" hidden={pane !== "materials"}>
      <div className="settings-card" data-setting-item="project-scope">
        <ProjectScope key={"scope:" + conversationId} conversationId={conversationId}
          onChange={onScopeChanged} onError={onError} onBusyChange={onScopeBusy}/>
      </div>
      <ArtifactPane key={"artifacts:" + conversationId} conversationId={conversationId}
        focus={artifactFocus} onError={onError} onAsk={onAppendDraft}/>
    </section>
    <section className="workflow-options" data-workflow-pane="task" hidden={pane !== "task"}>
      {!thread?.subtaskOf &&
        <IntegrationPane key={"integrations:" + conversationId} conversationId={conversationId}
          onSelect={onSelectConversation} onDelegate={onAppendDraft}/>}
      {canManage && <>
        <DelegationControl key={"delegation:" + conversationId} conversationId={conversationId}
          visible={settingsVisible && pane === "task"} runActive={runActive}
          onDraft={onDraftDelegation} onInspect={onInspect}/>
        <CorrectionQueue key={"corrections:" + conversationId} conversationId={conversationId}
          active={runActive} onInspect={onInspect} onResume={onResumeCorrections}/>
        <DeliveryReview key={"delivery:" + conversationId} conversationId={conversationId}
          scope={scope} onInspect={onInspect}/>
        <RestorationHistory key={"restore-history:" + conversationId} conversationId={conversationId}
          onDelegate={onDelegateRestoration}/>
      </>}
      <SubtaskPane key={conversationId} conversationId={conversationId} thread={thread}
        onSelect={onSelectConversation} onOpenTask={onOpenAgents} onDelegate={onAppendDraft}/>
    </section>
    <section className="workflow-options" data-workflow-pane="records" hidden={pane !== "records"}>
      <RuntimeModelBadge id={conversationId} runId={thread?.runtime?.run_id}/>
      {thread?.discussionOf &&
        <DiscussionContext key={"context:" + conversationId} conversationId={conversationId}
          onParent={onSelectConversation}/>}
      {modelsUnavailable && <div role="status">
        请检查模型配置后开始对话。
        <button onClick={onOpenSettings}>配置模型</button>
      </div>}
      {executionError && <p role="alert">执行设置无法核对：{executionError.message}</p>}
      <CodeActivity key={"code:" + conversationId} conversationId={conversationId}/>
      <DebugEvidence key={"debug:" + conversationId} conversationId={conversationId}
        onWorkbench={onWorkbench}/>
      <ApplicationPane key={"applications:" + conversationId} conversationId={conversationId}
        onError={onError} onFeedback={onAppendDraft}/>
    </section>
  </>;
}
