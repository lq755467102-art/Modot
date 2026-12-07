// 让会话输入区展示可用模型与当前选择，并按模型配置修订提交切换。
// 主要引用方包括 `AgentHome.tsx`。
import { useUiLanguage } from "./UiLanguage";
import { useEffect, useId, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "./client";

type ModelCapabilities = {
  totalContextTokens?: number;
  maxInputTokens?: number;
  maxOutputTokens?: number;
  reasoningEfforts?: string[];
  defaultReasoningEffort?: string;
};
type ModelProfile = { id: string; name: string; model: string };
type EffectiveModel = {
  model: string;
  profileId?: string;
  capabilities?: ModelCapabilities;
  capabilityDiscovery?: boolean;
  reasoningEffort?: string;
  reasoningSource?: "env" | "profile" | "credentials";
};
// 模型接口的配置快照。`revision` 用于防止修改覆盖较新的选择，候选列表由同一快照提供。
type ModelConfiguration = {
  revision: string;
  main: string;
  profiles: ModelProfile[];
  effective?: { main?: EffectiveModel };
  error?: string;
};

const modelPendingMessages = {
  select: "正在保存默认模型…",
  reasoning: "正在保存思考档…",
  capabilities: "正在探测模型能力…",
} as const;
type ModelAction = keyof typeof modelPendingMessages;

export function useComposerModel() {
  const { t } = useUiLanguage();
  const models = useQuery({ queryKey: ["models"], queryFn: () => api<ModelConfiguration>("/api/models") });
  const [pending, setPending] = useState<ModelAction>();
  const [error, setError] = useState<{ action: ModelAction; message: string }>();
  const inFlight = useRef(false);
  const data = models.data;
  const canSelect = !!data?.revision && !models.error && !data.error &&
    !models.isFetching && !pending && error?.action !== "select";

  async function update(
    action: { act: ModelAction; id: string; role?: "main"; reasoningEffort?: string },
    failure: string,
  ) {
    if (!canSelect || !data || inFlight.current) return false;
    inFlight.current = true;
    setError(undefined);
    setPending(action.act);
    try {
      await api("/api/models", { ...action, expectedRevision: data.revision });
      await models.refetch({ throwOnError: true });
      return true;
    } catch (cause) {
      setError({ action: action.act, message: cause instanceof Error ? cause.message : failure });
      return false;
    } finally {
      inFlight.current = false;
      setPending(undefined);
    }
  }

  function choose(id: string) {
    return update({ act: "select", role: "main", id }, t("默认模型未保存，请重新读取当前配置。"));
  }

  function chooseReasoning(id: string, reasoningEffort: string) {
    return update({ act: "reasoning", id, reasoningEffort }, t("思考档未保存。"));
  }

  function discover(id: string) {
    return update({ act: "capabilities", id }, t("未能探测当前连接的模型能力。"));
  }

  async function refresh() {
    const result = await models.refetch();
    if (!result.error && !result.data?.error) setError(undefined);
  }
  const pendingMessage = pending ? t(modelPendingMessages[pending]) : "";
  return { models, canSelect, pending, pendingMessage, error: error?.message, choose, chooseReasoning, discover, refresh };
}

export function ComposerModel({ control, sessionBudget, onSettings, onRequestDetails }: {
  control: ReturnType<typeof useComposerModel>;
  sessionBudget?: number;
  onSettings: () => void;
  onRequestDetails?: () => void;
}) {
  const { t, locale } = useUiLanguage();
  const { models, canSelect, pending, pendingMessage, error, choose, chooseReasoning, discover, refresh } = control;
  const [open, setOpen] = useState(false);
  const host = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const data = models.data;
  const effective = data?.effective?.main;
  const currentModel = effective?.model;
  const capabilities = effective?.capabilities;
  const efforts = capabilities?.reasoningEfforts ?? [];
  const effort = effective?.reasoningEffort ?? "";
  const defaultEffort = capabilities?.defaultReasoningEffort;
  const profileId = effective?.profileId ?? "";
  const environmentEffort = effective?.reasoningSource === "env";
  const formatLimit = (value?: number) => typeof value === "number" && value > 0
    ? value.toLocaleString(locale) : t("未知");

  useEffect(() => {
    if (!open) return;
    const closeOutside = (event: PointerEvent) => {
      if (!host.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", closeOutside);
    return () => document.removeEventListener("pointerdown", closeOutside);
  }, [open]);

  async function selectModel(id: string, button: HTMLButtonElement) {
    const openedPanel = button.closest(".composer-model-popover");
    if (id !== data?.main && !(await choose(id))) return;
    if (openedPanel?.isConnected) {
      setOpen(false);
      trigger.current?.focus({ preventScroll: true });
    }
  }

  function openFromMenu(openPage: () => void) {
    setOpen(false);
    trigger.current?.focus({ preventScroll: true });
    openPage();
  }

  return <div className="composer-model" ref={host} onBlur={event => {
    if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setOpen(false);
  }} onKeyDown={event => {
    if (open && event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      trigger.current?.focus();
    }
  }}>
    <button ref={trigger} id="mset" className="mset" type="button" aria-label={t("选择模型")}
      title={currentModel ? `${t("L0 默认模型")} · ${currentModel}` : t("选择 L0 默认模型")}
      aria-expanded={open} aria-controls={panelId} onClick={() => setOpen(!open)}>
      <b>{currentModel || t("选择模型")}</b><span aria-hidden="true">⌄</span>
    </button>
    {open && <section className="composer-model-popover" id={panelId} aria-label={t("L0 默认模型")}>
      <header><strong>{t("L0 默认模型")}</strong><small>{t("之后所有会话的新运行都用它，不改变已有记录")}</small></header>
      {models.isPending ? <p role="status">{t("正在读取模型配置…")}</p> : <>
        <div className="composer-model-options" role="group" aria-label={t("已保存连接")} aria-busy={pending === "select"}>
          <button type="button" aria-pressed={data?.main === ""} disabled={!canSelect} onClick={event => void selectModel("", event.currentTarget)}>
            <strong>{t("环境配置")}</strong>{!data?.main && currentModel && <small>{currentModel}</small>}
          </button>
          {data?.profiles?.map(profile => <button key={profile.id} type="button" data-profile-id={profile.id}
            aria-pressed={data.main === profile.id} disabled={!canSelect} onClick={event => void selectModel(profile.id, event.currentTarget)}>
            <strong>{profile.name}</strong><small>{profile.model}</small>
          </button>)}
        </div>
        {currentModel && <section className="composer-model-capabilities" aria-label={t("模型能力")}>
          <dl>
            <dt>{t("总上下文窗口")}</dt><dd data-model-limit="totalContextTokens">{formatLimit(capabilities?.totalContextTokens)}</dd>
            <dt>{t("最大输入")}</dt><dd data-model-limit="maxInputTokens">{formatLimit(capabilities?.maxInputTokens)}</dd>
            <dt>{t("最大输出")}</dt><dd data-model-limit="maxOutputTokens">{formatLimit(capabilities?.maxOutputTokens)}</dd>
            <dt>{t("会话预算")}</dt><dd data-model-limit="sessionBudget">{sessionBudget === 0 ? t("自动") : formatLimit(sessionBudget)}</dd>
          </dl>
          {efforts.length > 0 && <label>
            {t("思考档")}
            <select data-model-reasoning aria-label={t("思考档")} value={effort}
              disabled={!canSelect || environmentEffort}
              onChange={event => void chooseReasoning(profileId, event.target.value)}>
              <option value="">{defaultEffort ? t("端点默认（{effort}）", { effort: defaultEffort }) : t("端点默认")}</option>
              {effort && !efforts.includes(effort) &&
                <option value={effort} disabled>{t("{effort}（未列出）", { effort })}</option>}
              {efforts.map(value => <option key={value} value={value}>{value}</option>)}
            </select>
          </label>}
          {environmentEffort && <small>{t("思考档由环境配置覆盖。")}</small>}
          {effective?.capabilityDiscovery && !efforts.length && (
            <small>{capabilities ? t("端点未列出可选思考档。") : t("尚未探测模型能力。")}</small>
          )}
          {effective?.capabilityDiscovery && <button type="button" data-probe-capabilities disabled={!canSelect}
            onClick={() => void discover(profileId)}>{t("探测模型能力")}</button>}
        </section>}
        {pendingMessage && <small role="status">{pendingMessage}</small>}
        {error && <p role="alert">{error}</p>}
        {(models.error || data?.error) && <p role="alert">{t("暂时无法读取当前模型配置。")}</p>}
        {(error || models.error || data?.error) && <button type="button" disabled={models.isFetching}
          onClick={() => void refresh()}>{t("刷新当前选择")}</button>}
      </>}
      {onRequestDetails && <button type="button" data-open-request-parameters
        onClick={() => openFromMenu(onRequestDetails)}>{t("查看实际请求参数")}</button>}
      <button type="button" className="composer-model-settings" onClick={() => openFromMenu(onSettings)}>
        {t("管理模型")}
      </button>
    </section>}
  </div>;
}
