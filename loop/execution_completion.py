"""原生 L0 的交付状态和检查入口更正。复用已记录的证据，不在这里执行检查。"""
import json

from . import code_service as C, evidence, workbench as W


def overview(state):
    """Project existing gate facts; no checks, scheduling or filesystem reads."""
    pending = []
    completed = []

    def title(text):
        return next((line.strip()[:180] for line in str(text).splitlines()
                     if line.strip() and line.strip() not in {"[goal]", "[amend]", "[answer]", "[answer_amend]"}), "当前任务要求")

    def missing(kind, ident, role, text, status="pending"):
        pending.append(dict(kind=kind, id=ident, role=role, text=text, state=status))

    for resource in state.get("executorChecks", {}).get("resources", []):
        if (state.get('nativeExecutor') and resource.get('checks')
                and resource.get('status') != 'unknown'):
            # Ordinary receipts are observations. Explicit requirements below
            # still own their evidence gaps; unknown execution remains visible.
            if resource.get('status') == 'checked':
                completed.append('执行者检查命令执行成功，覆盖范围需按实际回执核对')
            continue
        if (state.get('nativeExecutor') and resource.get('status') == 'unverified'
                and not resource.get('pending')
                and all(c.get('purpose') == 'exploration' for c in resource['checks'])):
            # An observed probe is not a newly invented acceptance requirement.
            # Unknown execution and explicit user requirements remain separate.
            continue
        if resource.get("status") == "checked":
            completed.append("执行者检查命令执行成功，覆盖范围需按实际回执核对")
        elif resource.get("status") != "checked" and not resource.get('pending'):
            missing("check", resource["resourceId"], "executor", "执行者检查尚未通过或缺少有效回执", resource.get("status", "unknown"))
        for gap in resource.get('pending', []):
            missing('check',gap.get('operationId', resource['resourceId']), 'executor',
                    gap.get('text') or '当前版本复验未完成',gap.get('status','unknown'))
    for item in state.get("executorAcceptance", {}).get("requirements", []):
        if item["status"] not in {"passed", "confirmed"}:
            missing("requirement", item["id"], "executor", title(item["text"]) + "：尚缺当前版本证据", item["status"])
    if state.get("executorAcceptance", {}).get("ok") is False and not state["executorAcceptance"].get("requirements"):
        missing("check", "acceptance", "executor", "必验项状态暂时无法核对", "unknown")
    outcome = state.get("executorOutcome", {})
    if outcome.get("status") == "needs_human":
        missing("question", "user", "user", outcome.get("why") or "等待你的答复", "waiting_human")
    phase = state.get("state", "running")
    # 原生执行者正常结束可与验收缺口并存；完成卡分别呈现运行结束、检查事实和已登记要求。
    if phase == 'success':
        status = 'completed'
        label = ('本轮已结束 · 仍有未验收事项' if pending else
                 '本轮已结束 · 有失败或未确认检查' if state.get('checkSummary') else
                 '本轮已结束 · 已登记验收条件满足' if state.get('executorAcceptance',{}).get('requirements') and completed else
                 '本轮已结束 · 检查命令已完成' if completed else '本轮已结束')
    elif phase == "needs_human":
        status, label = "waiting_user", "等待你的答复"
    elif phase in {"paused", "needs_human", "interrupted", "failed", "error", "budget", "stuck"}:
        status, label = "paused", "已暂停 · 尚有事项未完成"
        if phase in {'failed', 'error'}:
            status, label = 'failed', '运行出错 · 成果未验收'
        elif phase == 'budget':
            label = '输出或调用额度受限 · 本轮未正常结束'
        elif phase == 'stuck':
            label = '执行停滞 · 保留进度与回执'
        if not pending:
            missing("execution", "executor", "executor", outcome.get("why") or state.get("pause", {}).get("reason") or "运行未正常完成，请核对实际回执", phase)
    else:
        status, label = "running", "进行中"
    result = dict(status=status, label=label, completed=list(dict.fromkeys(completed)), pending=pending)
    if state.get('checkSummary'):
        result['checkSummary'] = state['checkSummary']
    return result


def _selectors(argv):
    """Only known test runners; do not infer arbitrary shell command equivalence."""
    if not isinstance(argv,list) or not argv or any(not isinstance(v,str) for v in argv):return None
    args = list(argv[1:])
    if len(args)==2 and args[0]=='-c':
        from .check_entry import django_wrapper
        recognized=django_wrapper(args[1])
        return _selectors(recognized) if recognized else None
    if args[:3] == ["-m", "django", "test"]:
        family = "django"
        args = args[3:]
    elif args[:2] == ['-m', 'tests.runtests']:
        family = 'django'
        args = args[2:]
    elif args and args[0].replace("\\", "/") in {"tests/runtests.py", "./tests/runtests.py"}:
        family = "django"
        args = args[1:]
    elif args[:2] in (["-m", "pytest"], ["-m", "unittest"]):
        family = args[1]
        args = args[2:]
    else:
        return None
    result, skip = [], False
    settings = 'test_sqlite' if family=='django' else None
    if '--settings' in args:
        index=args.index('--settings')
        if index+1>=len(args):return None
        settings=args[index+1]
    for arg in args:
        if arg.startswith('--settings='):settings=arg.split('=',1)[1]
    for arg in args:
        if skip:
            skip = False
            continue
        if arg in {"--settings", "-v", "--verbosity", "-n", "--parallel"}:
            skip = True
        elif arg.startswith("--settings=") or arg in {'-q', '--quiet', '--verbose', '--noinput'}:
            continue
        elif arg.startswith("-"):
            return None
        else:
            result.append(arg)
    return (family, tuple(sorted(result)), settings) if result and not skip else None


def validate_entry_replacement(failed, passed, current, reason, failed_script=None, passed_script=None):
    """Validate existing evidence; no state writes or inferred coverage."""
    if not isinstance(reason,str) or not 1<=len(reason)<=1000:
        raise W.Problem('invalid_arguments','说明入口更正依据和相同验证范围')
    if not failed or not passed or failed.get('operation')!='check' or passed.get('operation')!='check':
        raise W.Problem('check_replacement_denied','需要真实检查回执',409)
    f, p = failed.get("result", {}), passed.get("result", {})
    errors = f.get("diagnostics", {})
    # ERROR localizes an errored unittest case; it does not imply an assertion.
    # Environment, selection, version and assertion/count guards still apply.
    failed_cases=[case for case in errors.get('failedCases',[]) or []
        if not (isinstance(case,dict) and C._UNITTEST_ERROR.match(str(case.get('text',''))))]
    blocker = f.get("environmentBlocker") or C.check_blocker(f.get("text"))
    same_selection=(_selectors(failed['target'].get('argv',[])) is not None
        and _selectors(failed['target']['argv'])==_selectors(passed['target'].get('argv',[])))
    import_repair=_probe_import_repair(failed_script,passed_script,f.get('text',''))
    same_selection=same_selection or import_repair
    blocker=blocker or import_repair
    # 更正检查入口仅适用于同版本/环境/选择范围的有效替代；真实断言失败必须保留，不能借替代消除。
    if (not blocker or failed_cases or f.get("verification", {}).get("status") not in {"failed", "blocked"}
            or p.get("verification", {}).get("status") != "passed"
            or any(failed.get(k) != passed.get(k) for k in ("resourceId", "workspaceId", "beforeRevision"))
            or failed.get('beforeRevision') is None or failed["beforeRevision"] != current
            or passed["target"].get("environment") not in {None, C.check_environment()}
            or any(failed["target"].get(k) != passed["target"].get(k) for k in
                ("environment", "material", "retain_output",'environment_id','writable_copy','capture_changes'))
            or failed['target'].get('purpose','acceptance')!=passed['target'].get('purpose','acceptance')
            or errors.get('counts',{}).get('failed') or 'AssertionError' in json.dumps(errors)
            or not same_selection):
        raise W.Problem("check_replacement_denied", "替代需同版本、同环境、相同测试选择和有效通过；断言失败不允许替代", 409)
    return dict(operationId=passed["id"], actionId=passed['source']['actionId'],
        revision=passed["beforeRevision"], reason=evidence.redact(reason))


def _probe_import_repair(before, after, output):
    """Only added imports for a missing name; arbitrary script changes are unknown."""
    import ast
    import re
    missing=re.search(r"NameError: name ['\"](\w+)['\"] is not defined",output or '')
    if not missing or '.harness-check' not in output or 'input.py' not in output:
        return False
    if not isinstance(before,str) or not isinstance(after,str):return False
    try:old,new=ast.parse(before),ast.parse(after)
    except (SyntaxError,ValueError):return False
    imports=lambda tree:[node for node in tree.body if isinstance(node,(ast.Import,ast.ImportFrom))]
    dump=lambda nodes:[ast.dump(n,include_attributes=False) for n in nodes]
    bodies=lambda tree:[node for node in tree.body if not isinstance(node,(ast.Import,ast.ImportFrom))]
    original=dump(imports(old));added=[n for n in imports(new) if ast.dump(n) not in original]
    bound={a.asname or (a.name.split('.')[0] if isinstance(n,ast.Import) else a.name) for n in added for a in n.names}
    return (dump(bodies(old))==dump(bodies(new)) and set(original)<=set(dump(imports(new)))
        and bound=={missing[1]} and any(isinstance(n,ast.Assert) for n in ast.walk(old)))
