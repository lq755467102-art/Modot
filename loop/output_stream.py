"""Batch adjacent deltas with bounded micro-batches and trailing timer flush."""

# 主要引用方包括 `scoped_roles.py` 和 `bin/run-task.py`。

import threading
import time


# `emit` 由运行方提供。
# `kind` 和 `pending` 保存尚未发出的相邻片段，`last_emit` 用于限制等待时间，`received` 记录收到过的类别。
# 既保持合理合并防止高速模型推送过快卡顿，又用短定时兜底防止模型停顿时文字卡在缓冲里。
class OrderedOutput:
    def __init__(self, emit, *, max_chars=48, max_interval=0.06, auto_flush=True):
        self.emit = emit
        self.max_chars = max(1, int(max_chars))
        self.max_interval = max(0.01, float(max_interval))
        self.auto_flush = bool(auto_flush)
        self.kind = None
        self.pending = ""
        self.last_emit = 0.0
        self.received = set()
        self._lock = threading.Lock()
        self._timer = None

    def _cancel_timer_locked(self):
        timer = self._timer
        self._timer = None
        if timer is not None:
            timer.cancel()

    def _schedule_flush_locked(self):
        if not self.auto_flush or self._timer is not None or not self.pending:
            return
        timer = threading.Timer(self.max_interval, self._on_timer)
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _on_timer(self):
        with self._lock:
            if self._timer is not threading.current_thread():
                return
            self._timer = None
            self._flush_locked()

    def _flush_locked(self):
        self._cancel_timer_locked()
        if not self.pending:
            return
        kind, text = self.kind, self.pending
        self.pending = ""
        self.last_emit = time.monotonic()
        # Keep delivery serialized so a caller can safely cross a turn boundary after flush().
        self.emit(kind, text)

    def add(self, kind, text):
        with self._lock:
            changed = kind != self.kind
            if changed:
                self._flush_locked()
                self.kind = kind
            if kind not in {"think", "say"} or not text:
                return
            self.received.add(kind)
            self.pending += str(text)
            if (changed or len(self.pending) >= self.max_chars
                    or time.monotonic() - self.last_emit >= self.max_interval):
                self._flush_locked()
            else:
                self._schedule_flush_locked()

    def flush(self):
        with self._lock:
            self._flush_locked()
