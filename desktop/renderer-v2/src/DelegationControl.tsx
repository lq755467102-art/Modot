// 编辑与确认持续委托约定，展示实际执行和检查记录。
// 主要引用方包括 `AgentHome.tsx`。
import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "./client";
import { useUiLanguage } from "./UiLanguage";
import type { UiMessage } from "./uiMessages";
import type {
  ConversationScope,
  Delegation,
  DelegationCriterion,
  DelegationSpec,
  DelegationCurrent,
  DelegationVersion,
} from "./generated";

// 起草使用委托所属会话的当前资料范围，创建的是待用户确认的约定版本。
export async function requestConversationDelegationDraft(job: Delegation) {
  const version = job.versions.find(v => v.id === (job.pendingVersion || job.activeVersion))!;
  const route = "/api/v2/conversations/threads/" + job.conversationId;
  const scope = await api<ConversationScope>(route + "/scope");
  await api(route + "/send", {
    text:
      "只起草持续委托约定，不执行代码修改。用propose_delegation提交待用户确认的新版本，不能自锁或启动。" +
      "使用 agent_check（Agent 自查）、code_check（代码检查）或 artifact_contains（成果文字检查）。保留现有要求的原意。job_id=" +
      job.id +
      "，expected_revision=" +
      job.revision +
      "；已有草案：" +
      JSON.stringify(version.spec),
    crew: "l0",
    purpose: "delegation_draft",
    expectedScopeRevision: scope.revision,
  });
}

// 生成新持续委托的编辑初值，使草稿在提交前拥有明确的目标、验收和停下条件。
export function initialAgreement(goal: string, calls = 32): DelegationSpec {
  return {
    goal,
    boundaries:
      "仅使用本会话明确选中且已授权的资料；范围外事项、外部发布和新增预算需要用户决定。",
    criteria: [
      {
        id: "goal",
        text: "核对目标是否实现，记录实际结果和依据。",
        kind: "agent_check",
      },
    ],
    maxRounds: 4,
    modelCalls: calls > 0 ? calls : 32,
  };
}
const states: Record<string, UiMessage> = {
  draft: "约定草案，未获执行授权",
  agreement_changed: "有新约定待确认",
  ready: "约定已人锁，等待开始",
  running: "持续推进中",
  stopping: "在执行边界停止中",
  paused: "已暂停，可核对后继续",
  unknown: "控制器或轮次结果未知，不自动重放",
  blocked: "需要处理阻塞或补充能力",
  budget_stopped: "预算停止，未完成要求仍保留",
  completed: "按约定完成",
  checks_met: "预设检查已满足，等待你裁定",
  accepted: "用户已接受此版本",
  returned: "用户已退回此版本",
};
const results: Record<string, UiMessage> = {
  passed: "预设检查通过",
  reported: "Agent 已记录自查结果",
  failed: "检查失败",
  unknown: "证据无法核对",
  stale: "证据对应旧版本",
  uncovered: "尚未覆盖",
  needs_human: "需要人工核查",
};
const criterionLabels: Record<DelegationCriterion["kind"], UiMessage> = {
  manual: "旧版人工核查",
  agent_check: "Agent 自查",
  code_check: "代码检查",
  artifact_contains: "文字片段检查",
};

// 用父组件传入的委托版本作草稿，具体保存和确认交回控制面板。
function AgreementEditor({
  initial,
  onSave,
  onCancel,
}: {
  initial: DelegationSpec;
  onSave: (spec: DelegationSpec) => Promise<void>;
  onCancel: () => void;
}) {
  const { t } = useUiLanguage();
  const [form, setForm] = useState(initial),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  return (
    <section aria-label="编辑委托约定">
      <label>
        目标
        <textarea
          aria-label="委托目标"
          maxLength={4000}
          value={form.goal}
          onChange={(e) => setForm({ ...form, goal: e.target.value })}
        />
      </label>
      <label>
        边界与限制
        <textarea
          aria-label="委托边界"
          maxLength={4000}
          value={form.boundaries}
          onChange={(e) => setForm({ ...form, boundaries: e.target.value })}
        />
      </label>
      <p>
        文字边界用于审查；实际文件与命令权限仍由资料授权控制。这里不会增加权限。
      </p>
      {form.criteria.map((c, i) => (
        <fieldset key={c.id}>
          <legend>
            要求 {i + 1} · {c.id}
          </legend>
          <label>
            需要实现什么
            <textarea
              maxLength={2000}
              value={c.text}
              onChange={(e) =>
                setForm({
                  ...form,
                  criteria: form.criteria.map((r, n) =>
                    n === i ? { ...r, text: e.target.value } : r,
                  ),
                })
              }
            />
          </label>
          <p>
            {c.kind === "code_check"
              ? t("代码检查") + " · " +
                (c.argv || []).map((a) => JSON.stringify(a)).join(" ")
              : c.kind === "artifact_contains"
                ? t("文字片段检查，只核对指定文字。")
                : c.kind === "agent_check"
                  ? t("Agent 自查，记录结果和依据。")
                  : t("旧版人工核查。请改成 Agent 自查或移除此项后再确认。")}
          </p>
          {c.kind === "manual" && (
            <button type="button" onClick={() => setForm({
              ...form,
              criteria: form.criteria.map((item, n) =>
                n === i ? { ...item, kind: "agent_check" } : item),
            })}>{t("改为 Agent 自查")}</button>
          )}
          {c.kind === "artifact_contains" && (
            <label>
              必须包含的文字
              <input
                value={c.contains || ""}
                maxLength={500}
                onChange={(e) =>
                  setForm({
                    ...form,
                    criteria: form.criteria.map((r, n) =>
                      n === i ? { ...r, contains: e.target.value } : r,
                    ),
                  })
                }
              />
            </label>
          )}
          <button
            type="button"
            disabled={form.criteria.length <= 1}
            onClick={() =>
              setForm({
                ...form,
                criteria: form.criteria.filter((_, n) => n !== i),
              })
            }
          >
            移除此草案要求
          </button>
        </fieldset>
      ))}
      <button
        type="button"
        disabled={form.criteria.length >= 20}
        onClick={() =>
          setForm({
            ...form,
            criteria: [
              ...form.criteria,
              {
                id: "r" + crypto.randomUUID().slice(0, 8),
                text: "",
                kind: "agent_check",
              },
            ],
          })
        }
      >
        {t("新增 Agent 核查要求")}
      </button>
      <label>
        总执行轮次上限
        <input
          aria-label="委托总轮次"
          type="number"
          min={1}
          max={8}
          value={form.maxRounds}
          onChange={(e) =>
            setForm({ ...form, maxRounds: Number(e.target.value) })
          }
        />
      </label>
      <label>
        {t("模型调用总上限")}
        <input
          aria-label="委托总调用预算"
          type="number"
          min={1}
          max={120}
          value={form.modelCalls}
          onChange={(e) =>
            setForm({ ...form, modelCalls: Number(e.target.value) })
          }
        />
      </label>
      <p>
        {t("修改同一委托时，保留已用轮次和预算，并重新确认约定。")}
      </p>
      {error && <p role="alert">{error}</p>}
      <button
        disabled={busy || form.criteria.some(c => c.kind === "manual")}
        onClick={async () => {
          setBusy(true);
          setError("");
          try {
            await onSave(form);
          } catch (e) {
            setError(e instanceof Error ? e.message : String(e));
          } finally {
            setBusy(false);
          }
        }}
      >
        保存待确认约定
      </button>
      <button disabled={busy} onClick={onCancel}>
        取消编辑
      </button>
    </section>
  );
}

function AgreementDetails({ version }: { version: DelegationVersion }) {
  const { t } = useUiLanguage();
  return <>
    <strong>{version.spec.goal}</strong>
    <p>{version.spec.boundaries}</p>
    <p>{t("总上限 {rounds} 轮 · {calls} 次模型调用", {
      rounds: version.spec.maxRounds, calls: version.spec.modelCalls,
    })}</p>
    <ol>
      {version.spec.criteria.map(c => <li key={c.id}>
        {c.text} · {t(criterionLabels[c.kind])}
        {c.argv && <pre>{c.argv.map(a => JSON.stringify(a)).join(" ")}</pre>}
        {c.contains && <pre>{c.contains}</pre>}
      </li>)}
    </ol>
    <small>{t("约定版本")} {version.id}</small>
  </>;
}

// 按需读取该会话的历史委托；切换当前委托后仍可查看原约定与记录。
function DelegationHistory({ base, ids, onInspect }: {
  base: string;
  ids: string[];
  onInspect: (action: string) => void;
}) {
  const { t } = useUiLanguage();
  const [id, setId] = useState("");
  const history = useQuery<Delegation>({
    queryKey: ["delegation-history", base, id],
    queryFn: () => api(base + "/" + encodeURIComponent(id)),
    enabled: ids.includes(id),
  });
  const row = history.data;
  const version = row?.versions.find(v => v.id === (row.activeVersion || row.pendingVersion));
  return <details>
    <summary>{t("历史委托")}</summary>
    <label>{t("选择历史委托")}
      <select value={id} onChange={e => setId(e.target.value)}>
        <option value="">{t("选择历史委托")}</option>
        {ids.map(item => <option key={item} value={item}>{item}</option>)}
      </select>
    </label>
    {id && history.isPending && <p>{t("正在读取历史委托…")}</p>}
    {history.error && <p role="alert">{history.error.message}</p>}
    {row && <>
      <p>{states[row.state] ? t(states[row.state]) : row.state}</p>
      {version && <AgreementDetails version={version} />}
      <DelegationRecords key={row.id} job={row} onInspect={onInspect} />
    </>}
  </details>;
}

// 控制面板将可操作的当前约定与历史记录分开显示。
export function DelegationControl({
  conversationId,
  visible,
  runActive,
  onDraft,
  onInspect,
}: {
  conversationId: string;
  visible: boolean;
  runActive: boolean;
  onDraft: (job: Delegation) => Promise<void>;
  onInspect: (action: string) => void;
}) {
  const { t } = useUiLanguage();
  const base = `/api/v2/conversations/threads/${conversationId}/delegations`;
  const query = useQuery<DelegationCurrent>({
    queryKey: ["delegation", conversationId],
    queryFn: () => api(base),
    enabled: visible,
    refetchInterval: 2000,
  });
  const job = query.error ? undefined : query.data?.current;
  const historyIds = query.data?.historyIds ?? [];
  const legacy = job?.executionMode === "legacy_readonly";
  const stateLabel = job && (states[job.state] ? t(states[job.state]) : job.state);
  const [expanded, setExpanded] = useState(false),
    [edit, setEdit] = useState<{
      spec: DelegationSpec;
      revision: number;
      jobId: string | null;
      sourceId: string | null;
    } | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [confirm, setConfirm] = useState(false),
    [weak, setWeak] = useState(false);
  useEffect(() => {
    if (job?.id) setExpanded(true);
  }, [job?.id]);
  useEffect(() => {
    setConfirm(false);
    setWeak(false);
  }, [job?.pendingVersion]);
  const shown = job?.versions.find(
    (v) => v.id === (job.pendingVersion || job.activeVersion),
  );
  const hasManualChecks = shown?.spec.criteria.some(c => c.kind === "manual");
  const hasWeakChecks = shown?.spec.criteria.some(c => c.kind === "artifact_contains");
  // 委托按钮共用忙碌和错误状态；后端操作成功后重读当前委托以反映实际流转。
  async function act(work: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await work();
      await query.refetch();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <details
      className="delegation-control"
      open={expanded}
      onToggle={(e) => setExpanded(e.currentTarget.open)}
    >
      <summary>
        {t("持续委托")} · {legacy ? t("旧约定仅供查看") : stateLabel || t("待建立约定")}
      </summary>
      {query.error && (
        <p role="alert">委托记录无法核对：{query.error.message}</p>
      )}
      {error && <p role="alert">{error}</p>}
      <p>
        {t("确认目标、边界和预算后，Agent 按约定推进，达到检查条件即完成。起草使用当前会话的预算。")}
      </p>
      {!job && !query.error && !edit && (
        <button
          onClick={() =>
            setEdit({ spec: initialAgreement(""), revision: 0, jobId: null, sourceId: null })
          }
        >
          建立委托草案
        </button>
      )}
      {edit && (
        <AgreementEditor
          key={edit.revision + ":" + (edit.jobId || "new")}
          initial={edit.spec}
          onCancel={() => setEdit(null)}
          onSave={async (spec) => {
            if (edit.sourceId !== (job?.id || null))
              throw Error(
                "当前委托已改变，旧表单已失效；请取消后核对新的委托。",
              );
            setBusy(true);
            try {
              await api(base + (edit.jobId ? "/" + edit.jobId : ""), {
                spec,
                expectedRevision: edit.revision,
              });
              setEdit(null);
              setConfirm(false);
              setWeak(false);
              await query.refetch();
            } finally {
              setBusy(false);
            }
          }}
        />
      )}
      {job && shown && (
        <>
          <section aria-label="持续委托约定">
            <h3>{stateLabel}</h3>
            <p>{job.reason}</p>
            <AgreementDetails version={shown} />
            {!legacy && job.pendingVersion && job.activeVersion && (
              <p role="status">
                上个已锁版本 {job.activeVersion}{" "}
                保留，新草案尚未替换执行授权；当前执行先到边界停止。
              </p>
            )}
            {legacy && <p>{t("旧约定仅供查看。可以沿用要求建立新草案，确认后再开始。")}</p>}
            {(legacy || job.state === "completed") && !edit && (
              <button disabled={busy || runActive} onClick={() => setEdit({
                jobId: null,
                sourceId: job.id,
                revision: job.revision,
                spec: legacy ? structuredClone(shown.spec) : initialAgreement(""),
              })}>{t(legacy ? "用旧约定建立新草案" : "建立新委托草案")}</button>
            )}
            {!legacy && <button
              disabled={busy}
              onClick={() =>
                setEdit({
                  jobId: job.id,
                  sourceId: job.id,
                  spec: structuredClone(shown.spec),
                  revision: job.revision,
                })
              }
            >
              修改为新约定
            </button>}
            {!legacy && <button
              disabled={
                busy || job.state === "running" || job.state === "stopping"
              }
              onClick={() => act(() => onDraft(job))}
            >
              请 Agent 补全约定
            </button>}
            {!legacy && job.pendingVersion && (
              <>
                <label>
                  <input
                    type="checkbox"
                    checked={confirm}
                    onChange={(e) => setConfirm(e.target.checked)}
                  />
                  我已核对这份目标、全部要求、资料边界和总预算
                </label>
                {hasManualChecks && <p role="status">{t("旧版人工核查。请改成 Agent 自查或移除此项后再确认。")}</p>}
                {hasWeakChecks && (
                  <label>
                    <input
                      type="checkbox"
                      checked={weak}
                      onChange={(e) => setWeak(e.target.checked)}
                    />
                    {t("我知道文字片段检查只核对指定文字。")}
                  </label>
                )}
                <button
                  disabled={
                    busy ||
                    runActive ||
                    !confirm ||
                    hasManualChecks ||
                    (hasWeakChecks && !weak)
                  }
                  onClick={() =>
                    act(() =>
                      api(base + "/" + job.id + "/lock", {
                        confirm: true,
                        version: job.pendingVersion,
                        expectedRevision: job.revision,
                        acknowledgeWeakChecks: weak,
                      }),
                    )
                  }
                >
                  锁定这份约定
                </button>
              </>
            )}
            {!legacy && job.reconcileRunId && (
              <button disabled={busy||runActive} onClick={() => act(() => api(base + "/" + job.id + "/reconcile", {
                runId: job.reconcileRunId,
                expectedRevision: job.revision,
              }))}>
                核对已结束轮次
              </button>
            )}
            {!legacy && !job.pendingVersion && !job.reconcileRunId &&
              ["ready", "paused", "blocked", "budget_stopped"].includes(
                job.state,
              ) && (
                <button
                  disabled={busy||runActive}
                  onClick={() =>
                    act(() =>
                      api(base + "/" + job.id + "/start", { confirm: true }),
                    )
                  }
                >
                  按已锁约定开始或继续
                </button>
              )}
            {!legacy && ["running", "stopping", "unknown"].includes(job.state) && (
              <button
                disabled={busy || job.state === "stopping"}
                onClick={() =>
                  act(() => api(base + "/" + job.id + "/stop", {}))
                }
              >
                停止持续委托
              </button>
            )}
          </section>
          <DelegationRecords key={job.id} job={job} onInspect={onInspect} />
        </>
      )}
      {!!historyIds.length && <DelegationHistory base={base} ids={historyIds} onInspect={onInspect} />}
    </details>
  );
}

function DelegationRecords({ job, onInspect }: {
  job: Delegation;
  onInspect: (action: string) => void;
}) {
  const { t } = useUiLanguage();
  const [count, setCount] = useState(10);
  const decisions = job.decisions?.length ? job.decisions : job.decision ? [job.decision] : [];
  return <>
    {job.budget && (
      <p aria-label="委托剩余预算">
        已计入/保留 {job.budget.chargedCalls} 次，剩余{" "}
        {job.budget.remainingCalls} 次 / {job.budget.remainingRounds} 轮。
        {job.budget.unconfirmed ? "存在未确认分配，不退款、不重放。" : ""}
      </p>
    )}
    {job.evaluation && (
      <section aria-label="委托检查与缺口">
        <h3>{t("检查与未完成要求")}</h3>
        <p>{job.evaluation.notice}</p>
        <ul>
          {job.evaluation.criteria.map(r => {
            const actionId = (r.claim?.proof as Record<string, unknown> | undefined)?.actionId;
            return <li key={r.criterion.id}>
              {r.criterion.text} · {results[r.result] ? t(results[r.result]) : r.result}
              {r.reason && <p>{r.reason}</p>}
              {r.claim && <p>{String(r.claim.disposition)} · {String(r.claim.note)}</p>}
              {typeof actionId === "string" && (
                <button onClick={() => onInspect(actionId)}>{t("查看对应工具证据")}</button>
              )}
            </li>;
          })}
        </ul>
      </section>
    )}
    {!!job.rounds.length && (
      <details>
        <summary>{t("执行轮次与来源")}</summary>
        <ol>
          {job.rounds.map((r, i) => <li key={r.runId}>
            {t("第 {round} 轮", { round: i + 1 })} · {r.state} · {r.chargedCalls ?? r.observedCalls ?? "?"}/{r.allocatedCalls}
            {" · "}{r.runId} · {r.version}
            {r.roleStates && <ul>{Object.entries(r.roleStates).map(([role, state]) => (
              <li key={role}>{role} · {state}</li>
            ))}</ul>}
          </li>)}
        </ol>
      </details>
    )}
    {!!job.progress.length && (
      <details>
        <summary>{t("推进记录")}</summary>
        <ol>
          {job.progress.slice(-count).map((r, i) => (
            <li key={String(r.id) || i}>
              {String(r.criterionId)} · {String(r.disposition)} · {String(r.note)}
            </li>
          ))}
        </ol>
        {job.progress.length > count && (
          <button onClick={() => setCount(count + 10)}>{t("查看更多推进记录")}</button>
        )}
      </details>
    )}
    <details>
      <summary>{t("约定版本历史")}</summary>
      {job.versions.map(v => (
        <p key={v.id}>{v.id} · {v.actor} · {v.spec.goal} · {v.spec.maxRounds}/{v.spec.modelCalls}</p>
      ))}
    </details>
    {!!decisions.length && <details>
      <summary>{t("历史裁定")}</summary>
      <ul>{decisions.map((decision, index) => (
        <li key={index}>
          {decision.decision === "accept" ? t("用户已接受此版本") : t("用户已退回此版本")}
          {" · "}{String(decision.reason)} · {String(decision.version ?? "")}
        </li>
      ))}</ul>
    </details>}
  </>;
}
