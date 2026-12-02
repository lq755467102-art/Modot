"""Project commands owned by the desktop backend, with one staged checkout and one receipt."""

from contextvars import copy_context
import json
import os
from pathlib import Path
import threading
import time

from . import agent_gateway, baseline, check_sessions, code_service as C, control, permissions
from . import project_shell, project_task_view, project_transaction, workbench as W
from .tools import current_call, reset_call, set_call, set_stop


_jobs = {}
_lock = threading.Lock()


def launch(root, resource_id, argv, timeout=None, outside_reason=None, yield_time_ms=None, await_result=False):
    context = current_call() or {}
    if not (context.get('nativeExecutor') and os.environ.get('HARNESS_AGENT_URL')
            and os.environ.get('HARNESS_AGENT_TOKEN')):
        return project_shell.run(root, resource_id, argv, timeout, outside_reason)
    thread, resource, workspace, source = C.context_resource(root, resource_id, 'execute')
    view = project_task_view.for_action(root, thread, resource, workspace, source, 'execute')
    return agent_gateway.call('shell-start', resource_id=resource_id, argv=argv, timeout=timeout,
                              outside_reason=outside_reason, yield_time_ms=yield_time_ms,
                              await_result=await_result, draft_id=view.marker.stem)


class Command:
    def __init__(self, root, source, resource_id, view, args, directory, operation_id, await_result):
        self.root, self.source, self.resource_id = root, source, resource_id
        self.view, self.args, self.directory, self.id = view, args, directory, operation_id
        self.key = (str(W.home()), operation_id)
        self.session = source['sessionId']
        self.await_result = await_result
        self.revision = permissions.profile(self.session)['revision']
        self.cancel, self.done = threading.Event(), threading.Event()
        self.lock = threading.Lock()
        self.yielded = False
        self.process_id = None
        self.result = None

    def live(self):
        if self.cancel.is_set():
            raise W.Problem('cancelled', '用户已停止命令，已保留草稿', 409)
        if permissions.profile(self.session)['revision'] != self.revision:
            raise W.Problem('approval_revoked', '会话执行权限已变化，命令已停止', 403)
        thread = W.registry()['threads'].get(self.session)
        if not thread or thread.get('archived'):
            raise W.Problem('conversation_closed', '会话已归档或删除，命令已停止', 409)
        _, resource, _, _ = C.context_resource(self.root, self.resource_id, 'execute', register_workspace=False)
        if Path(resource['path']) != self.view.project:
            raise W.Problem('resource_denied', '所选检出目录已变化，命令已停止', 403)

    def launched(self, process):
        with self.lock:
            self.process_id = process['id']
            with C.database() as db:
                db.execute("UPDATE operations SET data=json_set(data,'$.processId',?) WHERE thread=? AND id=?",
                           (self.process_id, self.session, self.id))

    def snapshot(self):
        state = 'stopping' if self.cancel.is_set() else 'starting'
        if self.process_id and state != 'stopping':
            process = W.process_record(self.process_id)
            state = process['state'] if process['state'] in check_sessions.ACTIVE else 'finalizing'
        return dict(ok=True, background=True, operationId=self.id, processId=self.process_id, networkAccess='offline',
                    execution=dict(state=state, exitCode=None),
                    readOutput=dict(tool='project_process', resource_id=self.resource_id, operation_id=self.id),
                    awaitResult=self.await_result,
                    note=('宿主将交回原命令结果。可以先做独立工作，无需反复查询。' if self.await_result else
                          '命令由宿主继续运行。可读取日志或按原编号停止。'))

    def run(self):
        token = set_call(self.source)
        previous_stop = set_stop(self.cancel.is_set)
        context = copy_context()
        self.view.guard = lambda: context.copy().run(self.live)
        self.view.path_guard = lambda name, write: baseline.hit(
            'write' if write else 'read', self.view.project / name, root=self.view.project)
        self.view.shell_operation = self.id
        try:
            self.live()
            result = project_shell._run(self.root, self.resource_id, **self.args, background=self)
        except W.Problem as error:
            result = dict(ok=False, code=error.code, error=error.message)
        except Exception as error:
            result = dict(ok=False, code='unknown' if self.process_id else 'shell_start_failed',
                          error='命令回执未确认：' + type(error).__name__)
        finally:
            set_stop(previous_stop)
            reset_call(token)
        self.finish(result)

    def finish(self, result):
        state = ('completed' if result['ok'] else 'cancelled' if result.get('code') in {'cancelled', 'sandbox_cancelled'}
                 else 'unknown' if result.get('code') == 'unknown' else 'failed')
        if result.get('code') == 'shell_timeout':
            state = 'timed_out'
        terminal = dict(result, operationId=self.id, processId=self.process_id,
                        execution=dict(state=state, exitCode=result.get('exitCode')))
        try:
            with self.view.lock:
                C.finish(self.session, self.id, state, terminal)
                self.view.record['backgroundShells'].pop(self.id, None)
                if self.view.record.get('active') and (state == 'cancelled'
                        or result.get('code') in {'approval_revoked', 'resource_denied', 'conversation_closed', 'security_stopped'}):
                    self.view.record['interruptedShellRun'] = self.view.record['task'][1]
                self.view.save()
            with self.lock:
                self.result = terminal
                if self.yielded:
                    check_sessions.publish_result(self.session, self.id, self.directory)
        finally:
            self.done.set()
            with _lock:
                _jobs.pop(self.key, None)


def start(root, source, args, directory, validate_live):
    args = dict(args)
    wait_ms = check_sessions._milliseconds(args.pop('yield_time_ms', None), 'yield_time_ms', 1500)
    await_result = args.pop('await_result', False)
    resource_id, draft = args.pop('resource_id', None), args.pop('draft_id', None)
    if (set(args) != {'argv', 'timeout', 'outside_reason'} or not source.get('nativeExecutor')
            or type(await_result) is not bool):
        raise W.Problem('invalid_agent_call', '后台命令需要本轮原生执行者', 403)
    validate_live()
    thread, resource, workspace, _ = C.context_resource(root, resource_id, 'execute')
    if (not thread.get('projectless') or source.get('role') != 'executor'
            or any(thread.get(k) for k in ('subtaskOf', 'readonlyEvidence', 'scheduledRun', 'archived'))):
        raise W.Problem('shell_scope', '项目终端限当前用户会话的原生执行者', 403)
    view = project_transaction.View.load(project_task_view.store(), draft)
    operation = check_sessions.operation_identity(source)
    command = Command(root, source, resource_id, view, args, directory, operation, await_result)
    with view.lock:
        runtime = W.RT.read(directory)
        if (runtime.get('run_id') != source['runId'] or view.record['phase'] != 'open'
                or not view.record.get('active') or view.record['task'] != [thread['id'], source['runId'], resource_id]
                or (view.record['pid'], view.record['owner']) != (runtime.get('pid'), runtime.get('identity'))
                or view.record.get('delivery', {}).get('taskId') != (source.get('logicalTaskId') or source['runId'])
                or Path(workspace['path']) != view.project or resource['id'] != resource_id):
            raise W.Problem('wrong_source', '暂存和命令不属于当前会话与检出目录', 403)
        owner = dict(pid=os.getpid(), identity=W.RT.identity(os.getpid()))
        prior = C.reserve_check(thread['id'], dict(id=operation, operation='shell', source=source, owner=owner,
            resourceId=resource_id, workspaceId=workspace['id'], draftId=draft, started=time.time(),
            state='running', backgroundArgs=args, awaitResult=await_result, target=dict(checkLabel='运行终端命令')))
        if prior is not None:
            if (prior.get('operation') != 'shell' or prior.get('backgroundArgs') != args
                    or prior.get('resourceId') != resource_id or prior.get('draftId') != draft
                    or prior.get('awaitResult', False) != await_result):
                raise W.Problem('process_identity_conflict', '原动作已用于其他命令', 409)
            return value(prior)
        try:
            view.record.setdefault('backgroundShells', {})[operation] = owner
            view.save()
        except OSError:
            C.finish(thread['id'], operation, 'failed',
                     dict(ok=False, code='shell_start_failed', error='无法记录后台命令归属，命令未启动。'))
            raise
    with _lock:
        _jobs[command.key] = command
    try:
        threading.Thread(target=command.run, name='project-command', daemon=True).start()
    except RuntimeError as error:
        command.finish(dict(ok=False, code='shell_start_failed', error=str(error)))
    # Only the start reply waits briefly. The host keeps the command across
    # subsequent messages and returns progress from the original process.
    watch = control.StopWatch(control.path(directory))
    end = time.monotonic() + wait_ms / 1000
    while not command.done.wait(max(0, min(.05, end - time.monotonic()))):
        if time.monotonic() >= end or watch():
            break
    with command.lock:
        if command.result is not None:
            return command.result
        with C.database() as db:
            db.execute("UPDATE operations SET data=json_set(data,'$.backgroundYielded',json('true')) WHERE thread=? AND id=?",
                       (command.session, operation))
        command.yielded = True
        return command.snapshot()


def value(operation):
    if operation['state'] != 'running':
        return operation['result']
    key = (str(W.home()), operation['id'])
    with _lock:
        command = _jobs.get(key)
    if command:
        with command.lock:
            return command.result if command.done.is_set() else command.snapshot()
    return dict(ok=False, code='unknown', background=True, operationId=operation['id'],
                execution=dict(state='unknown', exitCode=None), error='原命令的回执待核对，请勿重复启动。')


def stop(session, operation_id):
    op = C.operation(session, operation_id)
    if op.get('operation') != 'shell':
        raise W.Problem('wrong_source', '此操作不属于当前会话的后台命令', 403)
    with _lock:
        command = _jobs.get((str(W.home()), operation_id))
    if command and not command.done.is_set():
        command.cancel.set()
        return dict(ok=True, state='stopping', operationId=operation_id)
    return dict(ok=op['state'] != 'running', state=op['state'] if op['state'] != 'running' else 'unknown',
                operationId=operation_id)


def query(root, source, args, directory, validate_live):
    args = dict(args)
    operation_id, resource_id = args.pop('operation_id', None), args.pop('resource_id', None)
    operation = args.pop('action', 'read')
    explicit_page = 'after' in args
    after = args.pop('after', 0)
    wait_ms = check_sessions._milliseconds(args.pop('wait_ms', None), 'wait_ms')
    if args or operation not in {'read', 'stop'} or type(after) is not int or after < 0:
        raise W.Problem('invalid_arguments', '提供原命令操作标识，选择读取或停止', 400)
    session = source['sessionId']
    op = C.operation(session, operation_id)
    if op.get('operation') != 'shell' or op['resourceId'] != resource_id:
        raise W.Problem('wrong_source', '操作不属于当前会话与资源', 403)
    validate_live()
    if operation == 'stop':
        return stop(session, operation_id)
    _, _, workspace, _ = C.context_resource(root, resource_id)
    if op['workspaceId'] != workspace['id']:
        raise W.Problem('wrong_source', '所选检出目录已变化', 403)
    with _lock:
        command = _jobs.get((str(W.home()), operation_id))
    defer = wait_ms and not explicit_page and check_sessions.waits_in_loop(op, source)
    end = time.monotonic() + (0 if defer else wait_ms / 1000)
    watch = control.StopWatch(control.path(directory))
    while command and not watch() and time.monotonic() < end:
        if command.done.wait(min(.1, max(0, end - time.monotonic()))):
            break
        validate_live()
    validate_live()
    C.context_resource(root, resource_id, register_workspace=False)
    receipt = value(C.operation(session, operation_id))
    if defer and (receipt.get('execution') or {}).get('state') in check_sessions.ACTIVE:
        receipt = dict(receipt, waitReason='required_background')
    if process_id := receipt.get('processId'):
        page = C.output_page(session, process_id, after)
        receipt = dict(receipt, output=page['text'], next=page['next'], hasMore=page['hasMore'])
    return receipt


def owned_jobs():
    home = str(W.home())
    with _lock:
        return [job for (root, _), job in _jobs.items() if root == home and not job.done.is_set()]


def recover():
    """Confirm lost ownership without taking over a PID or rerunning a command."""
    with C.database() as db:
        rows = db.execute("""SELECT thread,data FROM operations WHERE json_extract(data,'$.operation')='shell'
            AND (json_extract(data,'$.state')='running'
                 OR (json_extract(data,'$.backgroundYielded')=1
                     AND coalesce(json_extract(data,'$.backgroundPublished'),0)=0))""").fetchall()
    for session, raw in rows:
        op = json.loads(raw)
        if op['state'] == 'running':
            owner = op['owner']
            if W.RT.identity(owner['pid']) in (owner['identity'], 'unknown'):
                continue
        directory = W.P.data_root() / 'runs' / session
        try:
            if op['state'] == 'running':
                C.finish(session, op['id'], 'unknown', dict(ok=False, code='unknown', operationId=op['id'],
                    processId=op.get('processId'), execution=dict(state='unknown', exitCode=None),
                    error='命令持有者已退出，最终结果待核对，草稿及已收到的日志已保留。'))
            if directory.is_dir():
                check_sessions.publish_result(session, op['id'], directory)
        except (W.Problem, OSError, ValueError) as error:
            import warnings

            warnings.warn('后台命令回执恢复未完成：' + op['id'] + ' ' + type(error).__name__, RuntimeWarning)
