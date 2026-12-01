"""Live authority for a tool bound to one interactive L0 conversation and run."""

from . import permissions, projects, workbench as W
from .project_download import accepts_thread
from .tools import current_call, current_stop


def live_guard(session, *, full=False):
    owner = current_call() or {}
    if (not session.run_id or owner.get('sessionId') != session.dir.name
            or owner.get('runId') != session.run_id or not owner.get('actionId')
            or owner.get('role') != 'executor' or not owner.get('nativeExecutor')):
        raise W.Problem('security_owner', '此操作仅供当前会话正在运行的主助手使用', 403)
    revision = permissions.profile(session.dir.name)['revision']

    def check():
        thread = projects.conversation(session.dir.name)
        run = permissions.current() or {}
        stop = current_stop()
        if (not accepts_thread(thread) or (stop and stop()) or run.get('stopped')
                or permissions.profile(session.dir.name)['revision'] != revision):
            raise W.Problem('approval_revoked', '会话已停止或权限已变化，此次操作已取消', 403)
        if run.get('intentVersion') != 1 or not run.get('humanInput'):
            raise W.Problem('security_owner', '无法核对本轮用户消息', 403)
        if full and permissions.effective_sandbox() != 'danger-full-access':
            raise W.Problem('local_read_denied', '项目外本机读取需要本轮有效的完全访问权限', 403)
        return thread

    check()
    return check
