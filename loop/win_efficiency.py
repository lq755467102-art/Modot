"""Windows 11 EcoQoS（效率模式）辅助模块：在闲置后台或副核心线程上省电降噪，前台与活跃任务即时恢复全速。"""

# 主要引用方包括 `loop/process_family.py`、`bin/owned-process.py`、`bin/server.py` 和 `loop/atlas_sidecar.py`。

from __future__ import annotations

from contextlib import contextmanager
import ctypes
from functools import lru_cache
import os
import sys
from threading import Lock

_PROCESS_POWER_THROTTLING = 4
_THREAD_POWER_THROTTLING = 3
_POWER_THROTTLING_CURRENT_VERSION = 1
_POWER_THROTTLING_EXECUTION_SPEED = 0x1

_PROCESS_SET_INFORMATION = 0x0200
_IDLE_PRIORITY_CLASS = 0x00000040
_NORMAL_PRIORITY_CLASS = 0x00000020
_THREAD_PRIORITY_BELOW_NORMAL = -1
_THREAD_PRIORITY_NORMAL = 0
_JOB_OBJECT_BASIC_PROCESS_ID_LIST = 3
_ERROR_MORE_DATA = 234


class _PowerThrottlingState(ctypes.Structure):
    _fields_ = [
        ("Version", ctypes.c_uint32),
        ("ControlMask", ctypes.c_uint32),
        ("StateMask", ctypes.c_uint32),
    ]


def supported() -> bool:
    """仅 Windows 11（Build 22000+）原生支持 EcoQoS 效率模式；旧版 Windows 或其他平台静默跳过。"""
    if os.name != "nt":
        return False
    try:
        return int(getattr(sys.getwindowsversion(), "build", 0)) >= 22000
    except Exception:
        return False


@lru_cache(maxsize=1)
def _kernel32():
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.argtypes = []
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetCurrentThread.argtypes = []
    k32.GetCurrentThread.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.SetProcessInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    k32.SetProcessInformation.restype = wintypes.BOOL
    k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.SetPriorityClass.restype = wintypes.BOOL
    k32.SetThreadInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    k32.SetThreadInformation.restype = wintypes.BOOL
    k32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
    k32.SetThreadPriority.restype = wintypes.BOOL
    k32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    k32.QueryInformationJobObject.restype = wintypes.BOOL
    return k32


def set_process_eco(enabled: bool, *, pid: int | None = None, adjust_priority: bool = True) -> bool:
    """Set EcoQoS or HighQoS and optionally change the process priority class."""
    if not supported():
        return False
    try:
        k32 = _kernel32()
        owned_handle = None
        if pid is None:
            handle = k32.GetCurrentProcess()
        else:
            target = int(pid)
            if target <= 0:
                return False
            handle = k32.OpenProcess(_PROCESS_SET_INFORMATION, False, target)
            if not handle:
                return False
            owned_handle = handle
        try:
            state = _PowerThrottlingState(
                Version=_POWER_THROTTLING_CURRENT_VERSION,
                ControlMask=_POWER_THROTTLING_EXECUTION_SPEED,
                StateMask=_POWER_THROTTLING_EXECUTION_SPEED if enabled else 0,
            )
            ok_eco = bool(
                k32.SetProcessInformation(
                    handle,
                    _PROCESS_POWER_THROTTLING,
                    ctypes.byref(state),
                    ctypes.sizeof(state),
                )
            )
            ok_prio = not adjust_priority or bool(
                k32.SetPriorityClass(
                    handle,
                    _IDLE_PRIORITY_CLASS if enabled else _NORMAL_PRIORITY_CLASS,
                )
            )
            return ok_eco and ok_prio
        finally:
            if owned_handle:
                k32.CloseHandle(owned_handle)
    except Exception:
        return False


def set_current_thread_eco(enabled: bool) -> bool:
    """为当前后台线程（例如图谱副核心）切换 Windows 11 线程级 EcoQoS，不抢占前台与主核心算力。"""
    if not supported():
        return False
    try:
        k32 = _kernel32()
        handle = k32.GetCurrentThread()
        state = _PowerThrottlingState(
            Version=_POWER_THROTTLING_CURRENT_VERSION,
            ControlMask=_POWER_THROTTLING_EXECUTION_SPEED if enabled else 0,
            StateMask=_POWER_THROTTLING_EXECUTION_SPEED if enabled else 0,
        )
        ok_eco = bool(
            k32.SetThreadInformation(
                handle,
                _THREAD_POWER_THROTTLING,
                ctypes.byref(state),
                ctypes.sizeof(state),
            )
        )
        ok_prio = bool(
            k32.SetThreadPriority(
                handle,
                _THREAD_PRIORITY_BELOW_NORMAL if enabled else _THREAD_PRIORITY_NORMAL,
            )
        )
        return ok_eco and ok_prio
    except Exception:
        return False


def job_process_ids(job_handle=None) -> list[int]:
    """Return active members of a Windows Job, defaulting to the current Job."""
    if os.name != "nt":
        return []
    try:
        k32 = _kernel32()
        ptr_size = ctypes.sizeof(ctypes.c_size_t)
        header_size = ctypes.sizeof(ctypes.c_uint32) * 2
        capacity = 64
        for _ in range(4):
            buf_size = header_size + capacity * ptr_size
            buf = ctypes.create_string_buffer(buf_size)
            ctypes.set_last_error(0)
            ok = k32.QueryInformationJobObject(
                job_handle,
                _JOB_OBJECT_BASIC_PROCESS_ID_LIST,
                buf,
                buf_size,
                None,
            )
            assigned = ctypes.c_uint32.from_buffer(buf, 0).value
            in_list = ctypes.c_uint32.from_buffer(buf, 4).value
            if ok:
                pids = []
                for idx in range(in_list):
                    offset = header_size + idx * ptr_size
                    if offset + ptr_size > buf_size:
                        break
                    pid = ctypes.c_size_t.from_buffer(buf, offset).value
                    if pid > 0:
                        pids.append(int(pid))
                return pids
            if ctypes.get_last_error() == _ERROR_MORE_DATA and assigned > capacity:
                capacity = min(assigned + 16, 4096)
                continue
            return []
        return []
    except Exception:
        return []


class DesktopEfficiency:
    """The backend applies idle QoS using its own workload and current window state."""

    def __init__(self):
        self._lock = Lock()
        self._revision = 0
        self._background = False
        self._enabled = False

    def _apply(self, enabled):
        # Child processes inherit IDLE_PRIORITY_CLASS. Changing QoS alone
        # leaves actual conversations and background commands at normal priority.
        if enabled != self._enabled and set_process_eco(enabled, adjust_priority=False):
            self._enabled = enabled

    def visibility(self, background, revision, busy):
        with self._lock:
            if revision > self._revision:
                self._revision = revision
                self._background = background
                self._apply(background and supported() and not busy())

    def refresh(self, busy):
        with self._lock:
            if self._background and supported():
                self._apply(not busy())

    @contextmanager
    def starting_run(self):
        with self._lock:
            self._apply(False)
            yield
