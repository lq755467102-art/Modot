#!/usr/bin/env python3
"""控制通道 —— 让界面（或另一个终端）能叫停一个正在跑的任务

为什么要有这个
    事件流是单向的：agent → 文件 → 人。人能看见发生了什么，**但没法让它停**。
    做成窗口应用之后这是硬伤 —— 点了"暂停"却只能等它自己跑完，那不叫应用。

为什么用文件，不用 socket
    ① 界面可以换任何技术（Qt / Tk / 网页 / 另一个终端），协议只有一个 json 文件；
    ② 不占端口，不会撞车，也不会因为端口被占就整个用不了；
    ③ 和这套东西的哲学一致：**文件和事件流就是真源**，内存里那份不是。
    ④ 副作用很小：任务崩了、界面关了，control.json 还在，能查是谁在什么时候叫停的。

★ 它到底停在哪里
    should_stop 在模型调用的轮询里被检查（每 0.1 秒一次），所以停的粒度是
    「最多 0.1 秒 + 一个 delta」。**已经发出去的请求照样计费** ——
    这里省的是人的等待，不是这一次调用花掉的钱。

★ 为什么不复用信号
    信号是进程内的，跨进程做不到。窗口应用和 harness 是两个进程，
    按"谁持有真源"来分，控制请求也该落在文件上。

用法（界面脚本也是这么用）
    from loop import control as CTRL
    CTRL.request_stop(sess_dir, why="界面点了暂停")
    # harness 侧的 should_stop 里用 StopWatch(...)()
"""
# 主要引用方包括 `workbench.py` 和 `code_service.py`。
from __future__ import annotations

import json
import datetime as _dt
import logging
import math
import os
import time
from pathlib import Path

from .filelock import FileLock, atomic_json
from .windows_paths import io_path

NAME = "control.json"
_log = logging.getLogger(__name__)


def benchmark_deadline(sess_dir, role, *, entering=False):
    """Read a deadline supplied by an isolated, opt-in benchmark runner."""
    if os.environ.get("HARNESS_BENCHMARK_DEADLINES") != "1":
        return None
    try:
        data = json.loads((Path(sess_dir) / "benchmark-deadline.json").read_text(encoding="utf-8"))
        cutoff = data["work"]
        review = data.get("review", cutoff)
        if all(type(value) in (int, float) and math.isfinite(value) for value in (cutoff, review)):
            if role == "reviewer" and (not entering or time.monotonic() < cutoff):
                return max(cutoff, review)
            return cutoff
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def path(sess_dir) -> Path:
    return Path(sess_dir) / NAME


def request_stop(
    sess_dir,
    why: str = "",
    after_turn: bool = False,
    interrupt_model: bool = False,
    *,
    target_pid: int | None = None,
    target_run_id: str | None = None,
) -> Path:
    """写一个停止请求。**只写不删** —— 停过这件事本身要留痕。

    `after_turn=True` 是「步边界暂停/插话」：当前执行步（模型调用 + 它要的工具）
    必须完整做完，到下一执行步开始前才停；`interrupt_model=True` 允许在模型思考/
    流式输出阶段立即中断以切换用户新要求，但执行工具阶段仍守步边界。
    """
    p = path(sess_dir)
    obj = {"stop": True, "at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "by": "outside", "why": why}
    if after_turn:
        obj["after_turn"] = True
    if interrupt_model:
        obj["interrupt_model"] = True
    if target_pid is not None:
        obj["target_pid"] = int(target_pid)
    if target_run_id:
        obj["target_run_id"] = str(target_run_id)
    with FileLock(p.parent / "control.lock"):
        atomic_json(p, obj)
    return p


def clear_stale(sess_dir, *, pid: int | None = None, run_id: str | None = None) -> bool:
    """在控制文件锁内原子清理不属于当前进程/轮次的过期停止请求；若文件不存在或指向当前进程/轮次则绝不删除。"""
    pp = Path(sess_dir)
    target = pp if pp.name == NAME else path(pp)
    with FileLock(target.parent / "control.lock"):
        if not io_path(target).exists():
            return False
        try:
            existing = json.loads(io_path(target).read_text(encoding="utf-8"))
        except Exception:
            existing = {}
        if isinstance(existing, dict):
            tpid = existing.get("target_pid")
            trid = existing.get("target_run_id")
            if (pid is not None and tpid is not None and tpid == int(pid)) or (run_id and trid == str(run_id)):
                return False
        try:
            io_path(target).unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError as error:
            _log.warning("无法清除上一轮停止指令 %s：%s", target, error)
            return False


def clear(sess_dir) -> Path:
    """清掉旧的停止请求。

    ★ 每轮开始必须清：否则上一轮点过的"停"会在这一轮开跑的第一秒就把自己停掉，
      而现象是"刚启动就退出"，看起来像崩了，实际是旧请求没清。
    """
    # ★ 两种入参都要认：会话目录，或 control.json 本身。
    #   实测踩到：调用方传的是 `CTRL.path(...)`（文件路径），
    #   而这里又拼了一次 NAME ⇒ 变成 `control.json/control.json`，
    #   永远不存在 ⇒ **clear 从来没有真正生效过**，
    #   于是点过一次暂停的会话会被永久锁死：每次开跑第一秒就被旧请求停掉。
    #   这种"看起来在清、其实没清"比不写更坏 —— 它让人以为问题不在这一层。
    pp = Path(sess_dir)
    target = pp if pp.name == NAME else path(pp)
    try:
        with FileLock(target.parent / "control.lock"):
            try:
                io_path(target).unlink()
            except FileNotFoundError:
                pass
    except OSError as error:
        _log.warning("无法清除上一轮停止指令 %s：%s", target, error)
    return target


class StopWatch:
    """每次轮询检查文件版本，同一快照提供停止模式和原因。

    文件被清除时重置。暂时读不到时保留上一份已确认的指令，下次轮询再读。
    """

    def __init__(self, p, *, deadline=None):
        self.path = Path(p)
        self.deadline = deadline
        self._version = None
        self._record = {}
        self._read_failure = None

    def _snapshot(self):
        target = io_path(self.path)
        try:
            stat = target.stat()
            version = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            if version != self._version:
                record = json.loads(target.read_text(encoding="utf-8"))
                if not isinstance(record, dict):
                    raise ValueError("停止控制文件须为 JSON 对象")
                self._record = record
                self._version = version
        except FileNotFoundError:
            self._version = None
            self._record = {}
        except (OSError, ValueError) as error:
            detail = str(error)
            if detail != self._read_failure:
                _log.warning("无法读取停止指令 %s：%s", self.path, detail)
                self._read_failure = detail
            return self._record
        self._read_failure = None
        return self._record

    def __call__(self) -> bool:
        return self.expired() or bool(self._snapshot().get("stop"))

    def after_turn(self) -> bool:
        """这是否是「当前执行步做完再停」的插话请求。"""
        record = self._snapshot()
        return bool(record.get("stop") and record.get("after_turn"))

    def immediate(self) -> bool:
        """供工具执行使用：步边界插话不许在这里截断正在写入/运行的工具。"""
        if self.expired():
            return True
        record = self._snapshot()
        return bool(record.get("stop") and not record.get("after_turn"))

    def interrupt_model(self) -> bool:
        """供模型流式调用使用：除立即暂停外，也响应用户显式选择的「立即打断重审」。"""
        if self.expired():
            return True
        record = self._snapshot()
        return bool(record.get("stop") and (not record.get("after_turn") or record.get("interrupt_model")))

    def expired(self):
        return self.deadline is not None and time.monotonic() >= self.deadline

    def why(self) -> str:
        return str(self._snapshot().get("why") or "")
