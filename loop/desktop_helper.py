#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Windows 桌面独立执行助手（子进程）——把原生 COM UIA、单窗抓图和真键鼠输入与主服务彻底隔离。

为什么必须放在独立子进程里：
    1. 目标 Windows 应用的 UI 线程随时可能卡死；把 UIA COM 放在子进程里，
       用户点「停止」时宿主可在几十毫秒内强杀助手，绝不拖垮 Modot 聊天主进程。
    2. 子进程启动第一步就声明 `PerMonitorV2` DPI 感知，确保 125%/150%/200% 缩放屏下坐标 0 像素漂移。
    3. 遇到管理员权限窗口且用户主动同意 UAC 提权时，可用同一个脚本走 `--loopback-server`
       以高权限短生命周期运行，任务结束立刻退出，无需让整个 Modot 常驻管理员权限。

依赖策略：
    100% 仅用 Python 标准库 + Windows 系统自带 DLL（UIAutomationCore / user32 / gdi32 / ole32 / oleaut32），
    兼容 Windows 10/11 家庭版与专业版，零第三方安装包依赖。
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import ctypes.wintypes as wt
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import struct
import sys
import threading
import time
import uuid
import zlib


IS_WINDOWS = sys.platform == "win32"

# ─────────────────────────── Windows 常量与结构体 ───────────────────────────

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
GW_OWNER = 4
GWL_STYLE = -16
ES_READONLY = 0x0800
WM_SETTEXT = 0x000C
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
PW_RENDERFULLCONTENT = 2
DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION_CLASS = 20

# UIA Pattern IDs（来自 Windows SDK UIAutomationClient.h）
UIA_INVOKE_PATTERN_ID = 10000
UIA_VALUE_PATTERN_ID = 10002
UIA_SCROLL_PATTERN_ID = 10004
UIA_EXPAND_COLLAPSE_PATTERN_ID = 10005
UIA_SELECTION_ITEM_PATTERN_ID = 10010
UIA_TOGGLE_PATTERN_ID = 10015

# UIA ControlType IDs -> 人类可读角色名
UIA_CONTROL_TYPES = {
    50000: "Button", 50001: "Calendar", 50002: "CheckBox", 50003: "ComboBox",
    50004: "Edit", 50005: "Hyperlink", 50006: "Image", 50007: "ListItem",
    50008: "List", 50009: "Menu", 50010: "MenuBar", 50011: "MenuItem",
    50012: "ProgressBar", 50013: "RadioButton", 50014: "ScrollBar", 50015: "Slider",
    50016: "Spinner", 50017: "StatusBar", 50018: "Tab", 50019: "TabItem",
    50020: "Text", 50021: "ToolBar", 50022: "ToolTip", 50023: "Tree",
    50024: "TreeItem", 50025: "Custom", 50026: "Group", 50027: "Thumb",
    50028: "DataGrid", 50029: "DataItem", 50030: "Document", 50031: "SplitButton",
    50032: "Window", 50033: "Pane", 50034: "Header", 50035: "HeaderItem",
    50036: "Table", 50037: "TitleBar", 50038: "Separator",
}

# SendInput 常量
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104

VK_MAP = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "ctrl": 0x11, "control": 0x11, "alt": 0x12, "menu": 0x12,
    "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "insert": 0x2D, "delete": 0x2E, "del": 0x2E, "win": 0x5B, "meta": 0x5B,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
}


if IS_WINDOWS:
    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wt.DWORD),
            ("Data2", wt.WORD),
            ("Data3", wt.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    def _guid(text: str) -> GUID:
        return GUID.from_buffer_copy(uuid.UUID(text).bytes_le)

    CLSID_CUIAutomation8 = _guid("E22AD333-B25F-460C-83D0-0581107395C9")
    IID_IUIAutomation = _guid("30CBE57D-D9D0-452A-AB13-7AC5AC4825EE")
    IID_INVOKE = _guid("FB377FBE-8EA6-46D5-9C73-6499642D3059")
    IID_SELECTION_ITEM = _guid("A8EFA66A-0FDA-421A-9194-38021F3578EA")
    IID_VALUE = _guid("A94CD8B1-0844-4CD6-9D2D-640537AB39E9")
    IID_TOGGLE = _guid("94CF8058-9B8D-4AB9-8BFD-4CD0A33C8C70")
    IID_EXPAND_COLLAPSE = _guid("619BE086-1F4E-4EE4-BAFA-210128738730")
    IID_SCROLL = _guid("88F4D42A-E881-459D-A77C-73BBBB7E02DC")

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
            ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
            ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
            ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
            ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
            ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wt.DWORD), ("u", _INPUT_UNION)]

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
            ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t),
        ]

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD),
            ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t),
        ]

    class TOKEN_ELEVATION(ctypes.Structure):
        _fields_ = [("TokenIsElevated", wt.DWORD)]

    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    _kernel32 = ctypes.windll.kernel32
    _advapi32 = ctypes.windll.advapi32
    _ole32 = ctypes.windll.ole32
    _oleaut32 = ctypes.windll.oleaut32
    _dwmapi = ctypes.windll.dwmapi

    # 声明 64 位指针返回/参数签名，防止句柄截断
    _user32.GetForegroundWindow.restype = wt.HWND
    _user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
    _user32.GetWindow.restype = wt.HWND
    _user32.IsWindow.argtypes = [wt.HWND]
    _user32.IsWindow.restype = wt.BOOL
    _user32.IsChild.argtypes = [wt.HWND, wt.HWND]
    _user32.IsWindowEnabled.argtypes = [wt.HWND]
    _user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    _user32.SendMessageW.restype = ctypes.c_ssize_t
    _user32.IsWindowVisible.argtypes = [wt.HWND]
    _user32.IsWindowVisible.restype = wt.BOOL
    _user32.IsIconic.argtypes = [wt.HWND]
    _user32.IsIconic.restype = wt.BOOL
    _user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    _user32.GetWindowRect.restype = wt.BOOL
    _user32.GetWindowTextLengthW.argtypes = [wt.HWND]
    _user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    _user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    _user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
    _user32.GetDC.argtypes = [wt.HWND]
    _user32.GetDC.restype = wt.HDC
    _user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    _user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    _user32.PrintWindow.restype = wt.BOOL
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short
    _user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    _user32.SendInput.restype = wt.UINT
    _user32.SetWindowsHookExW.restype = wt.HHOOK
    _user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
    _user32.CallNextHookEx.restype = ctypes.c_ssize_t
    _user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
    _gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    _gdi32.CreateCompatibleDC.restype = wt.HDC
    _gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
    _gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    _gdi32.SelectObject.restype = wt.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    _gdi32.DeleteDC.argtypes = [wt.HDC]
    _gdi32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wt.UINT]
    _kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _kernel32.OpenProcess.restype = wt.HANDLE
    _kernel32.CloseHandle.argtypes = [wt.HANDLE]
    _kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    _kernel32.GetCurrentProcess.restype = wt.HANDLE
    _advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    _advapi32.GetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
    _oleaut32.SysAllocString.argtypes = [wt.LPCWSTR]
    _oleaut32.SysAllocString.restype = ctypes.c_void_p
    _oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
    _oleaut32.SafeArrayGetLBound.argtypes = [ctypes.c_void_p, wt.UINT, ctypes.POINTER(wt.LONG)]
    _oleaut32.SafeArrayGetUBound.argtypes = [ctypes.c_void_p, wt.UINT, ctypes.POINTER(wt.LONG)]
    _oleaut32.SafeArrayGetElement.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LONG), ctypes.c_void_p]
    _oleaut32.SafeArrayDestroy.argtypes = [ctypes.c_void_p]


# ─────────────────────────── COM 虚表调用辅助 ───────────────────────────

def _vtbl_call(ptr: int, slot: int, restype, argtypes, *args):
    """按 Windows SDK 确认过的 COM 虚表槽位直接调用原生接口方法。"""
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    fn_addr = ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[slot]
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn_addr)
    return fn(ptr, *args)


def _com_release(ptr) -> None:
    val = ptr.value if isinstance(ptr, ctypes.c_void_p) else int(ptr or 0)
    if val:
        try:
            _vtbl_call(val, 2, wt.ULONG, [])
        except Exception:
            pass


def _bstr_to_str(bstr_ptr: int) -> str:
    if not bstr_ptr:
        return ""
    try:
        return ctypes.wstring_at(bstr_ptr)
    finally:
        _oleaut32.SysFreeString(bstr_ptr)


def _encode_bgra_to_png(bgra: bytes, width: int, height: int) -> bytes:
    """将 BGRA 像素缓冲无损编码为标准 PNG（优先走 Pillow，缺包时退回纯标准库 zlib 编码）。"""
    try:
        from PIL import Image
        import io
        img = Image.frombuffer("RGBA", (width, height), bgra, "raw", "BGRA", 0, 1)
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception:
        pass
    # 纯标准库 PNG 编码：把每行 BGRA 转 RGB 并拼过滤字节 0
    row_stride = width * 4
    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)
        off = y * row_stride
        row = bgra[off:off + row_stride]
        rgb = bytearray(width * 3)
        rgb[0::3] = row[2::4]  # R
        rgb[1::3] = row[1::4]  # G
        rgb[2::3] = row[0::4]  # B
        raw_rows.extend(rgb)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw_rows), 6)) + _chunk(b"IEND", b"")


# ─────────────────────────── 进程提权与窗口信息 ───────────────────────────

def _is_process_elevated(pid: int | None = None) -> bool | None:
    """检测指定 PID（或当前进程）是否运行在高完整性管理员权限。"""
    if not IS_WINDOWS:
        return False
    hproc = None
    close_proc = False
    try:
        if pid is None:
            hproc = _kernel32.GetCurrentProcess()
        else:
            hproc = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            close_proc = True
            if not hproc:
                # 无法 OpenProcess(QUERY_LIMITED) 往往意味着 PPL/高权限系统进程
                return True
        htok = wt.HANDLE()
        if not _advapi32.OpenProcessToken(hproc, TOKEN_QUERY, ctypes.byref(htok)):
            return True if pid is not None else False
        try:
            elev = TOKEN_ELEVATION()
            ret_len = wt.DWORD()
            ok = _advapi32.GetTokenInformation(
                htok, TOKEN_ELEVATION_CLASS, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
            )
            return bool(elev.TokenIsElevated) if ok else None
        finally:
            _kernel32.CloseHandle(htok)
    except Exception:
        return None
    finally:
        if close_proc and hproc:
            _kernel32.CloseHandle(hproc)


def _process_image_path(pid: int) -> str:
    if not IS_WINDOWS:
        return ""
    hproc = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not hproc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(len(buf))
        if _kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        _kernel32.CloseHandle(hproc)


def _window_title(hwnd: int) -> str:
    n = _user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 2)
    _user32.GetWindowTextW(hwnd, buf, len(buf))
    return buf.value


def _window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(128)
    _user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value


def _native_edit_handle(window: int, element: int) -> int:
    """从本次 UIA 定位到的控件取原生句柄。网页等虚拟输入框仍走 ValuePattern。"""
    handle = wt.HWND()
    # IUIAutomationElement::get_CurrentNativeWindowHandle
    hr = _vtbl_call(element, 36, ctypes.c_long, [ctypes.POINTER(wt.HWND)], ctypes.byref(handle))
    if hr != 0 or not handle.value:
        return 0
    child = handle.value
    if child != window and not _user32.IsChild(window, child):
        return 0
    return child if _window_class(child).casefold() == "edit" else 0


def _window_rect(hwnd: int) -> list[int]:
    rc = wt.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(rc)):
        return [0, 0, 0, 0]
    return [int(rc.left), int(rc.top), max(0, int(rc.right - rc.left)), max(0, int(rc.bottom - rc.top))]


def _window_is_cloaked(hwnd: int) -> bool:
    val = wt.DWORD(0)
    hr = _dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val))
    return hr == 0 and bool(val.value)


def _window_state(hwnd: int, fg_hwnd: int) -> str:
    if not _user32.IsWindow(hwnd):
        return "closed"
    if _user32.IsIconic(hwnd):
        return "minimized"
    if _window_is_cloaked(hwnd):
        return "occluded"
    return "visible" if hwnd == fg_hwnd else "visible_background"


def _has_unsaved_hint(title: str) -> bool:
    t = title or ""
    return ("*" in t) or ("●" in t) or ("未保存" in t) or ("unsaved" in t.lower())


# ─────────────────────────── 核心执行器 ───────────────────────────

class DesktopHelperEngine:
    """运行在独立子进程内的原生 COM UIA + 单窗抓图 + 真键鼠物理刹车执行引擎。"""

    def __init__(self) -> None:
        self._uia_ptr = 0
        self._walker_ptr = 0
        self._snapshots: dict[str, dict] = {}
        self._snap_seq = 0
        self._self_elevated = bool(_is_process_elevated(None))
        if IS_WINDOWS:
            try:
                _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
            except Exception:
                pass
            _ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
            uia = ctypes.c_void_p()
            hr = _ole32.CoCreateInstance(
                ctypes.byref(CLSID_CUIAutomation8), None, 1,
                ctypes.byref(IID_IUIAutomation), ctypes.byref(uia),
            )
            if hr == 0 and uia.value:
                self._uia_ptr = uia.value
                walker = ctypes.c_void_p()
                hr_w = _vtbl_call(self._uia_ptr, 14, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(walker))
                if hr_w == 0 and walker.value:
                    self._walker_ptr = walker.value

    def close(self) -> None:
        _com_release(self._walker_ptr)
        _com_release(self._uia_ptr)
        self._walker_ptr = 0
        self._uia_ptr = 0
        if IS_WINDOWS:
            try:
                _ole32.CoUninitialize()
            except Exception:
                pass

    # -------- 1. 窗口枚举 --------
    def list_windows(self, query: str = "", include_minimized: bool = True) -> dict:
        if not IS_WINDOWS:
            return dict(ok=True, selfElevated=False, targets=[])
        fg = int(_user32.GetForegroundWindow() or 0)
        q = (query or "").strip().lower()
        found = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def _cb(hwnd, _lp):
            h = int(hwnd)
            if not _user32.IsWindowVisible(h):
                return True
            if _user32.GetWindow(h, GW_OWNER):
                return True
            ex = _user32.GetWindowLongW(h, GWL_EXSTYLE)
            if ex & WS_EX_TOOLWINDOW:
                return True
            if _window_is_cloaked(h):
                return True
            title = _window_title(h)
            if not title:
                return True
            minimized = bool(_user32.IsIconic(h))
            if minimized and not include_minimized:
                return True
            pid = wt.DWORD(0)
            _user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            exe = _process_image_path(int(pid.value))
            app_name = Path(exe).name if exe else _window_class(h)
            if q and (q not in title.lower()) and (q not in app_name.lower()):
                return True
            bounds = _window_rect(h)
            elev = _is_process_elevated(int(pid.value))
            found.append(dict(
                targetId=f"win:{h:x}",
                hwnd=h,
                kind="window",
                backend="host_desktop",
                title=title,
                appName=app_name,
                className=_window_class(h),
                pid=int(pid.value),
                processExe=exe,
                bounds=dict(x=bounds[0], y=bounds[1], w=bounds[2], h=bounds[3]),
                state="minimized" if minimized else ("visible" if h == fg else "visible_background"),
                elevated=bool(elev),
                hasUnsavedHint=_has_unsaved_hint(title),
            ))
            return True

        _user32.EnumWindows(WNDENUMPROC(_cb), 0)
        # 标注同名歧义组，方便主模型或前端在多窗同名时做确认
        title_counts: dict[str, int] = {}
        for item in found:
            key = item["title"].strip().lower()
            title_counts[key] = title_counts.get(key, 0) + 1
        for item in found:
            key = item["title"].strip().lower()
            if title_counts[key] > 1:
                item["ambiguityGroup"] = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
        return dict(ok=True, selfElevated=self._self_elevated, targets=found)

    # -------- 2. COM UIA 控件属性读取与树遍历 --------
    def _element_runtime_id(self, el_ptr: int) -> list[int]:
        sa = ctypes.c_void_p()
        hr = _vtbl_call(el_ptr, 4, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(sa))
        if hr != 0 or not sa.value:
            return []
        try:
            lb, ub = wt.LONG(), wt.LONG()
            if _oleaut32.SafeArrayGetLBound(sa, 1, ctypes.byref(lb)) != 0:
                return []
            if _oleaut32.SafeArrayGetUBound(sa, 1, ctypes.byref(ub)) != 0:
                return []
            out = []
            for idx in range(lb.value, ub.value + 1):
                i_idx = wt.LONG(idx)
                val = ctypes.c_int(0)
                if _oleaut32.SafeArrayGetElement(sa, ctypes.byref(i_idx), ctypes.byref(val)) == 0:
                    out.append(int(val.value))
            return out
        finally:
            _oleaut32.SafeArrayDestroy(sa)

    def _element_info(self, el_ptr: int, eid: str) -> dict | None:
        ct = ctypes.c_int(0)
        _vtbl_call(el_ptr, 21, ctypes.c_long, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(ct))
        role = UIA_CONTROL_TYPES.get(ct.value, f"Type_{ct.value}")

        name_b = ctypes.c_void_p()
        _vtbl_call(el_ptr, 23, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(name_b))
        name = _bstr_to_str(name_b.value)

        aid_b = ctypes.c_void_p()
        _vtbl_call(el_ptr, 29, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(aid_b))
        aid = _bstr_to_str(aid_b.value)

        enabled = wt.BOOL(1)
        _vtbl_call(el_ptr, 28, ctypes.c_long, [ctypes.POINTER(wt.BOOL)], ctypes.byref(enabled))

        offscreen = wt.BOOL(0)
        _vtbl_call(el_ptr, 38, ctypes.c_long, [ctypes.POINTER(wt.BOOL)], ctypes.byref(offscreen))

        rc = wt.RECT()
        _vtbl_call(el_ptr, 43, ctypes.c_long, [ctypes.POINTER(wt.RECT)], ctypes.byref(rc))
        bounds = [int(rc.left), int(rc.top), max(0, int(rc.right - rc.left)), max(0, int(rc.bottom - rc.top))]

        patterns = []
        value_preview = None
        for pname, pid, piid in (
            ("Invoke", UIA_INVOKE_PATTERN_ID, IID_INVOKE),
            ("SelectionItem", UIA_SELECTION_ITEM_PATTERN_ID, IID_SELECTION_ITEM),
            ("Value", UIA_VALUE_PATTERN_ID, IID_VALUE),
            ("Toggle", UIA_TOGGLE_PATTERN_ID, IID_TOGGLE),
            ("ExpandCollapse", UIA_EXPAND_COLLAPSE_PATTERN_ID, IID_EXPAND_COLLAPSE),
            ("Scroll", UIA_SCROLL_PATTERN_ID, IID_SCROLL),
        ):
            p_ptr = ctypes.c_void_p()
            hr_p = _vtbl_call(
                el_ptr, 14, ctypes.c_long,
                [ctypes.c_int, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
                pid, ctypes.byref(piid), ctypes.byref(p_ptr),
            )
            if hr_p == 0 and p_ptr.value:
                patterns.append(pname)
                if pname == "Value":
                    vb = ctypes.c_void_p()
                    if _vtbl_call(p_ptr.value, 4, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(vb)) == 0:
                        raw_v = _bstr_to_str(vb.value)
                        if raw_v:
                            value_preview = raw_v[:240]
                _com_release(p_ptr)

        if not (patterns or name or aid or role in {"Custom", "DataItem", "Edit", "Document"}):
            return None

        rid = self._element_runtime_id(el_ptr)
        item = dict(
            elementId=eid,
            role=role,
            name=name[:200],
            aid=aid[:120],
            enabled=bool(enabled.value),
            offscreen=bool(offscreen.value),
            patterns=patterns,
            bounds=bounds,
            runtimeId=rid,
        )
        if value_preview is not None:
            item["value"] = value_preview
        return item

    def _walk_uia(self, root_ptr: int, max_nodes: int = 160) -> list[dict]:
        """广度优先遍历原生 COM ControlViewWalker，提取精简控件清单。"""
        if not self._walker_ptr or not root_ptr:
            return []
        out: list[dict] = []
        # 队列里持有需释放的 COM 指针（root_ptr 由外层释放，不加入 owned）
        queue: list[tuple[int, bool]] = [(root_ptr, False)]
        visited = 0
        try:
            while queue and len(out) < max_nodes and visited < max_nodes * 4:
                cur_ptr, owned = queue.pop(0)
                visited += 1
                try:
                    info = self._element_info(cur_ptr, f"el_{len(out)}")
                    if info is not None:
                        out.append(info)
                    child = ctypes.c_void_p()
                    hr_c = _vtbl_call(
                        self._walker_ptr, 4, ctypes.c_long,
                        [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                        cur_ptr, ctypes.byref(child),
                    )
                    if hr_c == 0 and child.value:
                        c_ptr = child.value
                        while c_ptr and len(queue) < max_nodes * 3:
                            queue.append((c_ptr, True))
                            nxt = ctypes.c_void_p()
                            hr_n = _vtbl_call(
                                self._walker_ptr, 6, ctypes.c_long,
                                [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                                c_ptr, ctypes.byref(nxt),
                            )
                            c_ptr = nxt.value if (hr_n == 0 and nxt.value) else 0
                finally:
                    if owned:
                        _com_release(cur_ptr)
        finally:
            for ptr, owned in queue:
                if owned:
                    _com_release(ptr)
        return out

    def _find_element_by_ref(self, root_ptr: int, *, runtime_id=None, aid="", name="", role="") -> int:
        """在目标窗口子树内重新定位控件（优先按精确 runtimeId，次按 aid/name/role），返回 AddRef 后的 COM 指针。"""
        if not self._walker_ptr or not root_ptr:
            return 0
        want_rid = list(runtime_id) if isinstance(runtime_id, list) and runtime_id else None
        queue: list[tuple[int, bool]] = [(root_ptr, False)]
        fallback = 0
        visited = 0
        try:
            while queue and visited < 800:
                cur_ptr, owned = queue.pop(0)
                visited += 1
                matched = False
                if want_rid is not None:
                    if self._element_runtime_id(cur_ptr) == want_rid:
                        matched = True
                else:
                    a_b = ctypes.c_void_p()
                    _vtbl_call(cur_ptr, 29, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(a_b))
                    cur_aid = _bstr_to_str(a_b.value)
                    n_b = ctypes.c_void_p()
                    _vtbl_call(cur_ptr, 23, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(n_b))
                    cur_name = _bstr_to_str(n_b.value)
                    ct = ctypes.c_int(0)
                    _vtbl_call(cur_ptr, 21, ctypes.c_long, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(ct))
                    cur_role = UIA_CONTROL_TYPES.get(ct.value, "")
                    if aid and cur_aid == aid and (not role or cur_role == role):
                        matched = True
                    elif name and cur_name == name and (not role or cur_role == role):
                        if not aid:
                            matched = True
                        elif not fallback:
                            _vtbl_call(cur_ptr, 1, wt.ULONG, [])  # AddRef
                            fallback = cur_ptr
                if matched:
                    if not owned:
                        _vtbl_call(cur_ptr, 1, wt.ULONG, [])  # AddRef
                    if fallback:
                        _com_release(fallback)
                    return cur_ptr
                child = ctypes.c_void_p()
                if _vtbl_call(
                    self._walker_ptr, 4, ctypes.c_long,
                    [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                    cur_ptr, ctypes.byref(child),
                ) == 0 and child.value:
                    c_ptr = child.value
                    while c_ptr:
                        queue.append((c_ptr, True))
                        nxt = ctypes.c_void_p()
                        hr_n = _vtbl_call(
                            self._walker_ptr, 6, ctypes.c_long,
                            [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                            c_ptr, ctypes.byref(nxt),
                        )
                        c_ptr = nxt.value if (hr_n == 0 and nxt.value) else 0
                if owned:
                    _com_release(cur_ptr)
        finally:
            for ptr, owned in queue:
                if owned:
                    _com_release(ptr)
        return fallback

    # -------- 3. 单窗离线截屏（绝不抓主桌面整屏） --------
    def _capture_single_window_png(self, hwnd: int, crop_bounds: list[int] | None = None) -> dict:
        if not _user32.IsWindow(hwnd):
            return dict(ok=False, errorCode="window_closed", error="目标窗口已关闭")
        if _user32.IsIconic(hwnd):
            return dict(ok=False, errorCode="window_minimized", error="目标窗口已最小化，无法获取实时画面")
        w_rect = _window_rect(hwnd)
        w, h = w_rect[2], w_rect[3]
        if w <= 0 or h <= 0:
            return dict(ok=False, errorCode="empty_window_size", error="目标窗口尺寸为空")

        hdc_win = _user32.GetDC(0)
        hdc_mem = _gdi32.CreateCompatibleDC(hdc_win)
        hbmp = _gdi32.CreateCompatibleBitmap(hdc_win, w, h)
        old = _gdi32.SelectObject(hdc_mem, hbmp)
        try:
            ok = bool(_user32.PrintWindow(hwnd, hdc_mem, PW_RENDERFULLCONTENT))
            if not ok:
                return dict(ok=False, errorCode="capture_failed", error="单窗画面捕获失败")
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h  # top-down DIB
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0  # BI_RGB
            buf = (ctypes.c_ubyte * (w * h * 4))()
            rows = _gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), 0)
            if rows <= 0:
                return dict(ok=False, errorCode="capture_readback_failed", error="单窗像素读取失败")
            bgra = bytes(buf)
        finally:
            _gdi32.SelectObject(hdc_mem, old)
            _gdi32.DeleteObject(hbmp)
            _gdi32.DeleteDC(hdc_mem)
            _user32.ReleaseDC(0, hdc_win)

        # 如传了窗口内相对裁剪区域，严格钳制在单窗边界内
        out_w, out_h = w, h
        if isinstance(crop_bounds, (list, tuple)) and len(crop_bounds) == 4:
            cx, cy, cw, ch = [int(v) for v in crop_bounds]
            x0 = max(0, min(w - 1, cx))
            y0 = max(0, min(h - 1, cy))
            x1 = max(x0 + 1, min(w, x0 + max(1, cw)))
            y1 = max(y0 + 1, min(h, y0 + max(1, ch)))
            out_w, out_h = x1 - x0, y1 - y0
            cropped = bytearray(out_w * out_h * 4)
            src_stride = w * 4
            dst_stride = out_w * 4
            for row_i in range(out_h):
                s_off = (y0 + row_i) * src_stride + x0 * 4
                d_off = row_i * dst_stride
                cropped[d_off:d_off + dst_stride] = bgra[s_off:s_off + dst_stride]
            bgra = bytes(cropped)

        png_bytes = _encode_bgra_to_png(bgra, out_w, out_h)
        digest = hashlib.sha256(png_bytes).hexdigest()
        return dict(
            ok=True,
            width=out_w,
            height=out_h,
            bytes=len(png_bytes),
            hash=digest,
            mime="image/png",
            format="PNG",
            data_url="data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii"),
        )

    # -------- 4. 观测窗口 --------
    def observe_window(self, *, hwnd: int, capture: str = "none", crop_bounds=None,
                       element_id: str | None = None, max_nodes: int = 160) -> dict:
        if not IS_WINDOWS:
            return dict(ok=False, errorCode="unsupported_os", error="桌面助手仅支持 Windows")
        t0 = time.monotonic()
        if not _user32.IsWindow(hwnd):
            return dict(ok=False, errorCode="window_closed", error="目标窗口已关闭")
        fg = int(_user32.GetForegroundWindow() or 0)
        state = _window_state(hwnd, fg)
        pid = wt.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        elevated = bool(_is_process_elevated(int(pid.value)))
        title = _window_title(hwnd)
        w_rect = _window_rect(hwnd)

        if state == "minimized":
            return dict(
                ok=False,
                errorCode="window_minimized",
                windowState="minimized",
                targetId=f"win:{hwnd:x}",
                title=title,
                elevated=elevated,
                error="目标窗口处于最小化状态，无法读取完整控件或实时画面。",
            )

        controls = []
        if self._uia_ptr:
            el_ptr = ctypes.c_void_p()
            hr = _vtbl_call(self._uia_ptr, 6, ctypes.c_long, [wt.HWND, ctypes.POINTER(ctypes.c_void_p)], hwnd, ctypes.byref(el_ptr))
            if hr == 0 and el_ptr.value:
                try:
                    controls = self._walk_uia(el_ptr.value, max_nodes=max(10, min(int(max_nodes), 400)))
                finally:
                    _com_release(el_ptr)

        self._snap_seq += 1
        snap_ver = f"sv_{self._snap_seq:04d}"
        self._snapshots[snap_ver] = dict(hwnd=hwnd, controls={c["elementId"]: c for c in controls})
        if len(self._snapshots) > 24:
            oldest = sorted(self._snapshots.keys())[0]
            self._snapshots.pop(oldest, None)

        image = None
        capture_error = None
        if capture in {"window", "region"}:
            crop = crop_bounds
            if capture == "region" and not crop and element_id:
                hit = next((c for c in controls if c["elementId"] == element_id), None)
                if hit and hit.get("bounds"):
                    b = hit["bounds"]
                    crop = [b[0] - w_rect[0], b[1] - w_rect[1], b[2], b[3]]
            cap = self._capture_single_window_png(hwnd, crop if capture == "region" else None)
            if cap.get("ok"):
                image = dict(
                    name=f"{title[:40] or 'window'}_{snap_ver}.png",
                    bytes=cap["bytes"],
                    hash=cap["hash"],
                    mime="image/png",
                    format="PNG",
                    width=cap["width"],
                    height=cap["height"],
                    data_url=cap["data_url"],
                    source=dict(kind="desktop-capture", targetId=f"win:{hwnd:x}", captureMode=capture, crop=crop),
                )
            else:
                capture_error = cap.get("error") or cap.get("errorCode")

        return dict(
            ok=True,
            targetId=f"win:{hwnd:x}",
            snapshotVersion=snap_ver,
            executionBackend="host_desktop_elevated" if self._self_elevated else "host_desktop",
            inputIsolation="non_intrusive_uia",
            title=title,
            pid=int(pid.value),
            elevated=elevated,
            selfElevated=self._self_elevated,
            windowState=state,
            bounds=dict(x=w_rect[0], y=w_rect[1], w=w_rect[2], h=w_rect[3]),
            elapsedMs=int((time.monotonic() - t0) * 1000),
            controlCount=len(controls),
            controls=[{k: v for k, v in c.items() if k != "runtimeId"} for c in controls],
            **({"image": image} if image else {}),
            **({"captureError": capture_error} if capture_error else {}),
        )

    # -------- 5. 非侵入原生 COM UIA 语义操作（绝不静默降级 SendInput） --------
    def act_uia(self, *, hwnd: int, action: str, snapshot_version: str = "",
                element_id: str = "", aid: str = "", name: str = "", value: str = "") -> dict:
        if not IS_WINDOWS:
            return dict(ok=False, errorCode="unsupported_os", error="仅支持 Windows")
        if not _user32.IsWindow(hwnd):
            return dict(ok=False, errorCode="window_closed", error="目标窗口已关闭")
        if _user32.IsIconic(hwnd):
            return dict(ok=False, errorCode="window_minimized", error="目标窗口已最小化")

        pid = wt.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        elevated = bool(_is_process_elevated(int(pid.value)))
        if elevated and not self._self_elevated:
            return dict(
                ok=False,
                errorCode="elevated_target",
                inputOccupied=False,
                elevated=True,
                error="目标窗口以管理员权限运行，当前普通权限助手受 Windows UIPI 隔离限制；经用户同意后可通过原生 UAC 拉起临时高权限助手。",
            )

        snap_el = None
        if snapshot_version and element_id:
            snap_el = (self._snapshots.get(snapshot_version) or {}).get("controls", {}).get(element_id)
        if not snap_el and element_id:
            # 兜底在最近快照里查同 elementId
            for snap in reversed(list(self._snapshots.values())):
                if snap.get("hwnd") == hwnd and element_id in snap.get("controls", {}):
                    snap_el = snap["controls"][element_id]
                    break

        root_ptr = ctypes.c_void_p()
        hr = _vtbl_call(self._uia_ptr, 6, ctypes.c_long, [wt.HWND, ctypes.POINTER(ctypes.c_void_p)], hwnd, ctypes.byref(root_ptr))
        if hr != 0 or not root_ptr.value:
            return dict(ok=False, errorCode="uia_attach_failed", inputOccupied=False, error="无法挂载目标窗口 UIA 树")

        target_ptr = 0
        try:
            target_ptr = self._find_element_by_ref(
                root_ptr.value,
                runtime_id=(snap_el or {}).get("runtimeId"),
                aid=aid or (snap_el or {}).get("aid", ""),
                name=name or (snap_el or {}).get("name", ""),
                role=(snap_el or {}).get("role", ""),
            )
            if not target_ptr:
                return dict(ok=False, errorCode="element_not_found", inputOccupied=False, error="未在当前窗口找到目标控件，请先重新观测")

            fg_before = int(_user32.GetForegroundWindow() or 0)
            action_l = (action or "").lower()
            pat_map = {
                "invoke": (UIA_INVOKE_PATTERN_ID, IID_INVOKE, 3),
                "select": (UIA_SELECTION_ITEM_PATTERN_ID, IID_SELECTION_ITEM, 3),
                "set_value": (UIA_VALUE_PATTERN_ID, IID_VALUE, 3),
                "toggle": (UIA_TOGGLE_PATTERN_ID, IID_TOGGLE, 3),
                "expand": (UIA_EXPAND_COLLAPSE_PATTERN_ID, IID_EXPAND_COLLAPSE, 3),
                "collapse": (UIA_EXPAND_COLLAPSE_PATTERN_ID, IID_EXPAND_COLLAPSE, 4),
                "scroll": (UIA_SCROLL_PATTERN_ID, IID_SCROLL, 3),
            }
            if action_l not in pat_map:
                return dict(ok=False, errorCode="unsupported_uia_action", inputOccupied=False, error=f"不支持的 UIA 动作：{action}")

            pat_id, pat_iid, slot = pat_map[action_l]
            pat_ptr = ctypes.c_void_p()
            hr_p = _vtbl_call(
                target_ptr, 14, ctypes.c_long,
                [ctypes.c_int, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
                pat_id, ctypes.byref(pat_iid), ctypes.byref(pat_ptr),
            )
            if hr_p != 0 or not pat_ptr.value:
                return dict(
                    ok=False,
                    errorCode="control_not_actionable",
                    inputOccupied=False,
                    detail=f"控件未暴露 {action_l} 所需的 UIA 模式（可能属于自绘画布或非标准控件）；未静默使用真实键鼠。",
                )

            verified_value = None
            value_matched = None
            try:
                if action_l == "set_value":
                    edit = _native_edit_handle(hwnd, target_ptr)
                    # WM_SETTEXT 能改只读框，直填前保留原来由 ValuePattern 执行的可写性检查。
                    if edit and (not _user32.IsWindowEnabled(edit) or _user32.GetWindowLongW(edit, GWL_STYLE) & ES_READONLY):
                        return dict(ok=False, errorCode="control_not_actionable", inputOccupied=False,
                                    detail="输入框已禁用或只读，未填写。")
                    bstr = _oleaut32.SysAllocString(str(value or ""))
                    try:
                        if edit:
                            # 标准 Edit 的 UIA SetValue 会激活目标窗。只给输入框发文字，仍用 UIA 读回核对。
                            if not _user32.SendMessageW(edit, WM_SETTEXT, 0, bstr):
                                return dict(ok=False, errorCode="uia_action_failed", inputOccupied=False,
                                            error="Windows 输入框未接受填写。")
                            hr_act = 0
                        else:
                            hr_act = _vtbl_call(pat_ptr.value, slot, ctypes.c_long, [ctypes.c_void_p], bstr)
                    finally:
                        _oleaut32.SysFreeString(bstr)
                    if hr_act == 0:
                        vb = ctypes.c_void_p()
                        if _vtbl_call(pat_ptr.value, 4, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(vb)) == 0:
                            verified_value = _bstr_to_str(vb.value)
                            value_matched = (verified_value == str(value or ""))
                elif action_l == "scroll":
                    # ScrollAmount: NoAmount=2, LargeDecrement=0, SmallDecrement=1, LargeIncrement=3, SmallIncrement=4
                    direction = str(value or "down").lower()
                    h_amt, v_amt = 2, 2
                    if direction == "down":
                        v_amt = 3
                    elif direction == "up":
                        v_amt = 0
                    elif direction == "right":
                        h_amt = 3
                    elif direction == "left":
                        h_amt = 0
                    hr_act = _vtbl_call(pat_ptr.value, slot, ctypes.c_long, [ctypes.c_int, ctypes.c_int], h_amt, v_amt)
                else:
                    hr_act = _vtbl_call(pat_ptr.value, slot, ctypes.c_long, [])
            finally:
                _com_release(pat_ptr)

            fg_after = int(_user32.GetForegroundWindow() or 0)
            focus_stolen = (fg_before != 0 and fg_after != fg_before)
            if hr_act != 0:
                return dict(
                    ok=False,
                    errorCode="uia_action_failed",
                    hresult=f"0x{hr_act & 0xffffffff:08x}",
                    inputOccupied=False,
                    focusStolenByApp=focus_stolen,
                    error=f"UIA {action_l} 执行返回错误 0x{hr_act & 0xffffffff:08x}",
                )
            res = dict(
                ok=True,
                status="control_acted",
                action=action_l,
                inputOccupied=False,
                focusStolenByApp=focus_stolen,
            )
            if verified_value is not None:
                res["verifiedValue"] = verified_value
                res["valueMatched"] = value_matched
            return res
        finally:
            if target_ptr:
                _com_release(target_ptr)
            _com_release(root_ptr)

    # -------- 6. 真实键鼠输入通道 --------
    def act_input(self, *, hwnd: int | None, steps: list[dict], relative_to_window: bool = True,
                  check_active_user_input: bool = True, enable_physical_brake: bool = True) -> dict:
        """执行真实系统键鼠动作序列（仅在用户/权限显式放行后调用）。

        特性：
            - 文字输入使用 `KEYEVENTF_UNICODE`，完整支持中文且 0 污染系统剪贴板；
            - 启动前检测物理鼠标按键与修饰键，若用户正按住拖动则退让返回 `user_input_active`；
            - 运行中只忽略本次动作的回送，用户移动、点击或按键即停手。
        """
        if not IS_WINDOWS:
            return dict(ok=False, errorCode="unsupported_os", error="仅支持 Windows")
        if hwnd and not _user32.IsWindow(hwnd):
            return dict(ok=False, errorCode="window_closed", error="目标窗口已关闭")
        if hwnd:
            pid = wt.DWORD(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if bool(_is_process_elevated(int(pid.value))) and not self._self_elevated:
                return dict(ok=False, errorCode="elevated_target", inputOccupied=False,
                            error="目标窗口为管理员权限，需经用户同意并通过原生 UAC 提权助手后再输入。")

        if check_active_user_input:
            for vk in (0x01, 0x02, 0x10, 0x11, 0x12):  # LBUTTON, RBUTTON, SHIFT, CTRL, ALT
                if _user32.GetAsyncKeyState(vk) & 0x8000:
                    return dict(ok=False, status="user_input_active", inputOccupied=False,
                                error="检测到用户正在按住鼠标或快捷键，已推迟键鼠接管，请松手后重试。")

        w_rect = _window_rect(hwnd) if (hwnd and relative_to_window) else [0, 0, 0, 0]

        def _xy(step: dict, kx: str = "x", ky: str = "y") -> tuple[int, int]:
            return int(w_rect[0] + int(step[kx])), int(w_rect[1] + int(step[ky]))

        abort_ev = threading.Event()
        abort_reason = ""
        # Windows 可能把用户的鼠标和 Esc 也标成注入事件。
        # 只忽略本次 SendInput 在 dwExtraInfo 中带回的标记。
        input_tag = (uuid.uuid4().int & 0xFFFFFFFF) or 1

        def stop(reason: str) -> None:
            nonlocal abort_reason
            if not abort_ev.is_set():
                abort_reason = reason
                abort_ev.set()

        def send_mouse(x: int, y: int, flags: int, wheel: int = 0) -> None:
            if abort_ev.is_set() and not (flags & (MOUSEEVENTF_LEFTUP | MOUSEEVENTF_RIGHTUP)):
                return
            vx = _user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
            vy = _user32.GetSystemMetrics(77)  # SM_YVIRTUALSCREEN
            vw = max(1, _user32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
            vh = max(1, _user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
            nx = int(round((x - vx) * 65535.0 / max(1, vw - 1)))
            ny = int(round((y - vy) * 65535.0 / max(1, vh - 1)))
            inp = INPUT()
            inp.type = INPUT_MOUSE
            flags |= MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
            inp.u.mi = MOUSEINPUT(nx, ny, wheel & 0xFFFFFFFF, flags, 0, input_tag)
            if not _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)):
                stop("input_failed")

        def send_key(vk: int, scan: int = 0, *, up: bool = False) -> bool:
            inp = INPUT()
            inp.type = INPUT_KEYBOARD
            flags = KEYEVENTF_UNICODE if not vk else 0
            if up:
                flags |= KEYEVENTF_KEYUP
            inp.u.ki = KEYBDINPUT(vk, scan, flags, 0, input_tag)
            # 系统键盘发往前台窗口。每次按下前复查，切窗后只允许释放已经按下的键。
            if not up:
                if abort_ev.is_set():
                    return False
                if hwnd and _user32.GetForegroundWindow() != hwnd:
                    stop("target_focus_lost")
                    return False
            if not _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)):
                stop("input_failed")
                return False
            return True

        hook_thread = None
        hook_tid = [0]
        hook_ready = threading.Event()

        if enable_physical_brake:
            def _hook_loop():
                hook_tid[0] = _kernel32.GetCurrentThreadId()
                HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)

                def _mouse_cb(nCode, wParam, lParam):
                    if nCode >= 0 and lParam:
                        st = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                        if st.dwExtraInfo != input_tag:
                            if wParam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN):
                                stop("physical_mouse_click")
                            elif wParam == WM_MOUSEMOVE:
                                stop("physical_mouse_move")
                    return _user32.CallNextHookEx(None, nCode, wParam, lParam)

                def _kb_cb(nCode, wParam, lParam):
                    if nCode >= 0 and lParam:
                        st = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                        if st.dwExtraInfo != input_tag and wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                            stop("physical_key_esc" if st.vkCode == 0x1B else "physical_key_press")
                    return _user32.CallNextHookEx(None, nCode, wParam, lParam)

                m_proc = HOOKPROC(_mouse_cb)
                k_proc = HOOKPROC(_kb_cb)
                hm = _user32.SetWindowsHookExW(WH_MOUSE_LL, m_proc, None, 0)
                hk = _user32.SetWindowsHookExW(WH_KEYBOARD_LL, k_proc, None, 0)
                hook_ready.set()
                msg = wt.MSG()
                while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    _user32.TranslateMessage(ctypes.byref(msg))
                    _user32.DispatchMessageW(ctypes.byref(msg))
                if hm:
                    _user32.UnhookWindowsHookEx(hm)
                if hk:
                    _user32.UnhookWindowsHookEx(hk)

            hook_thread = threading.Thread(target=_hook_loop, daemon=True)
            hook_thread.start()
            hook_ready.wait(1.0)

        held_vks: list[int] = []
        held_mouse_up: int | None = None
        completed = 0
        try:
            for idx, step in enumerate(steps or []):
                if abort_ev.is_set():
                    break
                kind = str(step.get("action") or step.get("type") or "").lower()
                if kind == "move":
                    x, y = _xy(step)
                    send_mouse(x, y, MOUSEEVENTF_MOVE)
                elif kind in {"click", "click_at", "double_click", "right_click"}:
                    x, y = _xy(step)
                    down, up = (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP) if kind == "right_click" else (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
                    count = 2 if kind == "double_click" else 1
                    send_mouse(x, y, MOUSEEVENTF_MOVE)
                    for _ in range(count):
                        if abort_ev.is_set():
                            break
                        held_mouse_up = up
                        send_mouse(x, y, down)
                        abort_ev.wait(0.02)
                        send_mouse(x, y, up)
                        held_mouse_up = None
                elif kind == "drag":
                    x1, y1 = _xy(step, "from_x", "from_y") if "from_x" in step else (w_rect[0] + int(step["from"][0]), w_rect[1] + int(step["from"][1]))
                    x2, y2 = _xy(step, "to_x", "to_y") if "to_x" in step else (w_rect[0] + int(step["to"][0]), w_rect[1] + int(step["to"][1]))
                    send_mouse(x1, y1, MOUSEEVENTF_MOVE)
                    if abort_ev.is_set():
                        break
                    held_mouse_up = MOUSEEVENTF_LEFTUP
                    send_mouse(x1, y1, MOUSEEVENTF_LEFTDOWN)
                    segs = max(4, min(20, int(step.get("steps") or 8)))
                    for s_i in range(1, segs + 1):
                        if abort_ev.is_set():
                            break
                        ix = int(x1 + (x2 - x1) * s_i / segs)
                        iy = int(y1 + (y2 - y1) * s_i / segs)
                        send_mouse(ix, iy, MOUSEEVENTF_MOVE)
                        abort_ev.wait(0.015)
                    if abort_ev.is_set():
                        break
                    send_mouse(x2, y2, MOUSEEVENTF_LEFTUP)
                    held_mouse_up = None
                elif kind == "scroll_at":
                    x, y = _xy(step)
                    delta = int(step.get("delta") or -120)
                    send_mouse(x, y, MOUSEEVENTF_MOVE)
                    send_mouse(x, y, MOUSEEVENTF_WHEEL, wheel=delta)
                elif kind == "type_text":
                    for ch in str(step.get("text") or ""):
                        vk, scan = (0x0D, 0) if ch == "\n" else (0, ord(ch))
                        if not send_key(vk, scan):
                            break
                        send_key(vk, scan, up=True)
                elif kind == "keypress":
                    combo = [tok.strip().lower() for tok in str(step.get("key") or step.get("keys") or "").split("+") if tok.strip()]
                    vks = [VK_MAP[k] for k in combo if k in VK_MAP]
                    if not vks:
                        return dict(ok=False, errorCode="unknown_key", completedStepIndex=completed,
                                    error=f"未识别按键：{step.get('key') or step.get('keys')}")
                    for vk in vks:
                        if not send_key(vk):
                            break
                        held_vks.append(vk)
                    abort_ev.wait(0.02)
                    while held_vks:
                        send_key(held_vks.pop(), up=True)
                elif kind == "wait_ms":
                    ms = max(0, min(5000, int(step.get("ms") or 100)))
                    abort_ev.wait(ms / 1000.0)
                else:
                    return dict(ok=False, errorCode="unsupported_input_step", completedStepIndex=completed,
                                error=f"不支持的键鼠动作：{kind}")
                if not abort_ev.is_set():
                    completed = idx + 1
        finally:
            # 无论是否被物理中断，必须释放所有可能仍处于按下状态的虚拟键鼠，杜绝卡键
            if held_mouse_up is not None:
                pt = wt.POINT()
                _user32.GetCursorPos(ctypes.byref(pt))
                send_mouse(pt.x, pt.y, held_mouse_up)
            for vk in reversed(held_vks):
                send_key(vk, up=True)
            if hook_tid[0]:
                _user32.PostThreadMessageW(hook_tid[0], WM_QUIT, 0, 0)
            if hook_thread:
                hook_thread.join(timeout=0.5)

        if abort_reason in {"target_focus_lost", "input_failed"}:
            return dict(
                ok=False, status=abort_reason, errorCode=abort_reason,
                inputOccupied=False, completedStepIndex=completed, totalSteps=len(steps),
                error=("目标窗口已失去焦点，已停止输入。请核对已输入的内容。"
                       if abort_reason == "target_focus_lost"
                       else "Windows 未接受输入，已停止后续操作。请核对已完成的部分。"),
            )
        if abort_ev.is_set():
            return dict(
                ok=False,
                status="reclaimed_by_user",
                errorCode="reclaimed_by_user",
                reclaimedByUser=True,
                reason=abort_reason,
                inputOccupied=False,
                completedStepIndex=completed,
                totalSteps=len(steps or []),
                error="用户已收回键鼠，后续操作已停止。",
            )
        return dict(
            ok=True,
            status="completed_by_host_input",
            inputOccupied=True,
            completedStepIndex=completed,
            totalSteps=len(steps or []),
        )

    def dispatch(self, req: dict) -> dict:
        method = str(req.get("method") or "")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}
        if method == "ping":
            return dict(ok=True, pid=os.getpid(), selfElevated=self._self_elevated, uiaReady=bool(self._uia_ptr))
        if method == "list_windows":
            return self.list_windows(
                query=str(params.get("query") or ""),
                include_minimized=bool(params.get("include_minimized", True)),
            )
        if method == "observe_window":
            return self.observe_window(
                hwnd=int(params["hwnd"]),
                capture=str(params.get("capture") or "none"),
                crop_bounds=params.get("crop_bounds"),
                element_id=params.get("element_id"),
                max_nodes=int(params.get("max_nodes") or 160),
            )
        if method == "act_uia":
            return self.act_uia(
                hwnd=int(params["hwnd"]),
                action=str(params.get("action") or ""),
                snapshot_version=str(params.get("snapshot_version") or ""),
                element_id=str(params.get("element_id") or ""),
                aid=str(params.get("aid") or ""),
                name=str(params.get("name") or ""),
                value=str(params.get("value") or ""),
            )
        if method == "act_input":
            return self.act_input(
                hwnd=int(params["hwnd"]) if params.get("hwnd") is not None else None,
                steps=list(params.get("steps") or []),
                relative_to_window=bool(params.get("relative_to_window", True)),
                check_active_user_input=bool(params.get("check_active_user_input", True)),
                enable_physical_brake=bool(params.get("enable_physical_brake", True)),
            )
        return dict(ok=False, errorCode="unknown_method", error=f"未知助手指令：{method}")


def _run_stdio() -> int:
    engine = DesktopHelperEngine()
    try:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                if req.get("method") == "shutdown":
                    sys.stdout.write(json.dumps({"id": req.get("id"), "result": {"ok": True}}) + "\n")
                    sys.stdout.flush()
                    break
                res = engine.dispatch(req)
                sys.stdout.write(json.dumps({"id": req.get("id"), "result": res}, ensure_ascii=False) + "\n")
                sys.stdout.flush()
            except Exception as exc:
                sys.stdout.write(json.dumps({"id": None, "result": {"ok": False, "errorCode": "helper_exception", "error": str(exc)}}, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    finally:
        engine.close()
    return 0


def _run_loopback_server(port_file: str, token: str) -> int:
    """按需 UAC 提权模式：仅监听 127.0.0.1 临时端口，校验随轮随机 Token，收到 shutdown 即退出。"""
    engine = DesktopHelperEngine()
    lock = threading.Lock()
    stop_event = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_POST(self):
            if self.headers.get("X-Modot-Helper-Token") != token:
                self.send_response(403)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(length, 8 * 1024 * 1024))
            try:
                req = json.loads(body.decode("utf-8"))
                if req.get("method") == "shutdown":
                    payload = json.dumps({"ok": True}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(payload)
                    stop_event.set()
                    return
                with lock:
                    res = engine.dispatch(req)
                payload = json.dumps(res, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(payload)
            except Exception as exc:
                payload = json.dumps({"ok": False, "errorCode": "helper_exception", "error": str(exc)}, ensure_ascii=False).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    meta_path = Path(port_file)
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = meta_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"port": port, "pid": os.getpid(), "elevated": engine._self_elevated}), encoding="utf-8")
    os.replace(tmp, meta_path)

    def _serve():
        server.serve_forever(poll_interval=0.1)

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    try:
        while not stop_event.is_set():
            stop_event.wait(0.2)
    finally:
        server.shutdown()
        server.server_close()
        engine.close()
        try:
            meta_path.unlink()
        except OSError:
            pass
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Modot Windows Desktop Execution Helper")
    parser.add_argument("--stdio", action="store_true", help="stdio JSON-RPC mode")
    parser.add_argument("--loopback-server", action="store_true", help="authenticated 127.0.0.1 mode for UAC elevated helper")
    parser.add_argument("--port-file", default="", help="metadata file path written once loopback server binds")
    parser.add_argument("--token", default="", help="per-run shared secret token")
    args = parser.parse_args(argv)
    if args.loopback_server:
        if not args.port_file or not args.token:
            sys.stderr.write("loopback-server requires --port-file and --token\n")
            return 2
        return _run_loopback_server(args.port_file, args.token)
    return _run_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
