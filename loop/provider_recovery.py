"""Same-request transport recovery. No task scheduling and no tool replay."""
# 主要引用方包括 `provider.py`。
import socket
import threading
import time
import uuid


def close_response(response):
    if response is None:
        return
    try:
        response.fp.raw._sock.shutdown(socket.SHUT_RDWR)
    except (AttributeError, OSError):
        pass
    # close() can wait for a reader lock; never block cancellation on that lock.
    threading.Thread(target=lambda: _close(response), daemon=True).start()


def _close(response):
    try:
        response.close()
    except (OSError, ValueError):
        pass


def public_event(row):
    """Keep the historical HTTP code without overloading the event status."""
    if row.get('act') != 'provider_recovery' or type(row.get('status')) is not int:
        return row
    public = dict(row)
    public.setdefault('httpStatus', public.pop('status'))
    return public


# 模型提供方的一次请求恢复状态。
# `id` 和 `attempt` 关联同一请求的尝试，`deadline` 限定整个重连窗口，`stop` 取自运行方的取消信号。
class Recovery:
    def __init__(self, provider, stop, *, request_timeout=None):
        from .context_inspection import active_request
        from .control import StopWatch, path

        self.provider, self.stop = provider, stop
        owner = active_request.get()
        directory = getattr(owner[0], 'dir', None) if owner else None
        self.wait_for_network = bool(directory and stop and getattr(provider, 'wait_for_network', False))
        self.boundary_stop = StopWatch(path(directory)) if self.wait_for_network else None
        self.id = uuid.uuid4().hex
        self.started = time.monotonic()
        self.request_deadline = self.started + request_timeout if request_timeout is not None else None
        self.deadline = None
        self.attempt = 0
        self.transient_retries = 0
        self.network_since = None
        self.network_retries = 0

    def emit(self, state, **fields):
        from .context_inspection import active_request
        owner = active_request.get()
        if owner:
            session, role = owner
            session.emit('provider_recovery', role=role, state=state, requestId=self.id,
                         attempt=self.attempt + 1, elapsedMs=round((time.monotonic()-self.started)*1000), **fields)

    def check(self):
        from .provider import Interrupted, ProviderError
        if self.stop and self.stop():
            self.emit('cancelled')
            raise Interrupted('收到停止请求，取消模型重连')
        now = time.monotonic()
        if self.request_deadline is not None and now >= self.request_deadline:
            raise ProviderError('模型请求达到调用时限', kind='request_deadline', can_fallback=False)
        if self.deadline is not None and now >= self.deadline:
            self.emit('exhausted', errorKind='recovery_deadline')
            raise ProviderError('上游暂不可用，恢复时限已到；进度已保留', kind='recovery_exhausted', can_fallback=False)
        return False

    def retry(self, error, partial=False):
        from .provider import Interrupted, ProviderError, backoff
        # 只重试可恢复的传输/响应问题；鉴权或协议等错误直接交回调用方，不扩大为任务重跑。
        if error.kind not in {'network', 'server', 'rate_limit', 'empty_response', 'incomplete_stream'}:
            self.emit('failed', errorKind=error.kind, httpStatus=error.status)
            raise error
        # 会话断网可等连接恢复。其他上游错误沿用各自的次数与时限。
        now = time.monotonic()
        network = error.kind == 'network'
        if network and self.network_since is None:
            self.network_since = now
        wait_online = network and self.wait_for_network
        if wait_online:
            seconds = getattr(self.provider, 'network_recovery_seconds', None)
            self.deadline = self.network_since + seconds if seconds is not None else None
        else:
            if self.deadline is None:
                self.deadline = now + getattr(self.provider, 'recovery_seconds', 60)
            if self.transient_retries >= max(0, self.provider.retries) + network:
                detail = getattr(error, 'upstream_detail', '') or ''
                extra = {'detail': detail} if detail else {}
                self.emit('exhausted', errorKind=error.kind, httpStatus=error.status, partial=partial, **extra)
                suffix = f"（{error.kind}：{detail}）" if detail else f"（{error.kind}）"
                raise ProviderError('上游暂不可用，自动重连未成功；进度已保留' + suffix,
                                    kind='recovery_exhausted', can_fallback=False) from error
        # Use a bounded exponent even for a long offline wait.
        attempt = self.network_retries if wait_online else self.transient_retries
        delay = max(backoff(min(attempt, 5), cap=30.0 if wait_online else 8.0),
                    getattr(error, 'retry_after', 0))
        if self.deadline is not None:
            delay = min(delay, max(0, self.deadline-now))
        detail = getattr(error, 'upstream_detail', '') or ''
        extra = {'detail': detail} if detail else {}
        self.emit('waiting', errorKind=error.kind, httpStatus=error.status,
                  retryAfterSeconds=round(delay, 2), partial=partial, **extra)
        end = time.monotonic() + delay
        # 退避也持续响应停止和总恢复期限；等完退避不意味着一定还能发下一次请求。
        while True:
            self.check()
            # Between attempts, a user follow-up can safely take the saved step boundary.
            if wait_online and self.boundary_stop():
                self.emit('cancelled')
                raise Interrupted('已保存断线前的请求状态，转入用户要求的下一步')
            if time.monotonic() >= end:
                break
            time.sleep(min(.05, max(0, end-time.monotonic())))
        self.attempt += 1
        self.network_retries += network
        self.transient_retries += not wait_online

    def success(self):
        if self.attempt:
            self.emit('recovered')
        if self.network_since is not None:
            return dict(requestId=self.id, retries=self.network_retries,
                        elapsedMs=round((time.monotonic()-self.network_since)*1000))
