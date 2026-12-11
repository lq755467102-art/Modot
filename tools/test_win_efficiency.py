"""验证 Windows 11 EcoQoS（效率模式）进程/线程/进程族切换，以及图谱副核心独立模型选择。"""

import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from loop import atlas_sidecar, models, win_efficiency
from loop.process_family import Family


def _process_efficiency(pid):
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetPriorityClass.argtypes = [wintypes.HANDLE]
    k32.GetPriorityClass.restype = wintypes.DWORD
    k32.GetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.GetProcessInformation.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k32.OpenProcess(0x1000, False, pid)
    try:
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        state = win_efficiency._PowerThrottlingState(1, 0, 0)
        if not k32.GetProcessInformation(handle, 4, ctypes.byref(state), ctypes.sizeof(state)):
            raise ctypes.WinError(ctypes.get_last_error())
        return state.ControlMask, state.StateMask, k32.GetPriorityClass(handle)
    finally:
        if handle:
            k32.CloseHandle(handle)


class WinEfficiencyTests(unittest.TestCase):
    @patch.object(win_efficiency, "supported", return_value=True)
    @patch.object(win_efficiency, "set_process_eco", return_value=True)
    def test_visibility_is_applied_against_current_work(self, apply, _supported):
        state = win_efficiency.DesktopEfficiency()
        active = False

        def busy():
            return active

        # A task starts before the notification about the minimized window arrives.
        active = True
        state.visibility(True, 1, busy)
        apply.assert_not_called()
        active = False
        state.refresh(busy)
        apply.assert_called_once_with(True, adjust_priority=False)

        # A new scheduled run wakes the backend before the child is admitted.
        with state.starting_run():
            apply.assert_called_with(False, adjust_priority=False)
            active = True
        state.refresh(busy)
        self.assertEqual(apply.call_count, 2)

        active = False
        state.refresh(busy)
        apply.assert_called_with(True, adjust_priority=False)
        state.visibility(False, 3, busy)
        apply.assert_called_with(False, adjust_priority=False)

        # A delayed hide request cannot override a newer foreground event.
        state.visibility(True, 2, busy)
        state.refresh(busy)
        self.assertEqual(apply.call_count, 4)

    @unittest.skipUnless(win_efficiency.supported(), "仅在 Windows 11（Build 22000+）上验证真实 EcoQoS API")
    def test_process_and_job_eco_toggle(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        family = None
        try:
            family = Family(child)
            self.assertIn(child.pid, win_efficiency.job_process_ids(family.handle))
            self.assertTrue(win_efficiency.set_process_eco(True, pid=child.pid, adjust_priority=False))
            self.assertEqual(_process_efficiency(child.pid), (1, 1, win_efficiency._NORMAL_PRIORITY_CLASS))
            self.assertTrue(win_efficiency.set_process_eco(False, pid=child.pid, adjust_priority=False))
            self.assertEqual(_process_efficiency(child.pid), (1, 0, win_efficiency._NORMAL_PRIORITY_CLASS))
        finally:
            if family is not None:
                family.close()
            else:
                child.kill()
            child.wait(timeout=5)

    @unittest.skipUnless(win_efficiency.supported(), "仅在 Windows 11（Build 22000+）上验证线程级 EcoQoS")
    def test_thread_eco_toggle(self):
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentThread.argtypes = []
        k32.GetCurrentThread.restype = wintypes.HANDLE
        k32.GetThreadPriority.argtypes = [wintypes.HANDLE]
        k32.GetThreadPriority.restype = ctypes.c_int

        observed = {}

        def worker():
            observed["on"] = win_efficiency.set_current_thread_eco(True)
            observed["prio_on"] = int(k32.GetThreadPriority(k32.GetCurrentThread()))
            observed["off"] = win_efficiency.set_current_thread_eco(False)
            observed["prio_off"] = int(k32.GetThreadPriority(k32.GetCurrentThread()))

        t = threading.Thread(target=worker)
        t.start()
        t.join(timeout=5)
        self.assertTrue(observed.get("on"))
        self.assertEqual(observed.get("prio_on"), win_efficiency._THREAD_PRIORITY_BELOW_NORMAL)
        self.assertTrue(observed.get("off"))
        self.assertEqual(observed.get("prio_off"), win_efficiency._THREAD_PRIORITY_NORMAL)

    def test_atlas_sidecar_uses_dedicated_atlas_profile_and_falls_back_to_main(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if not k.startswith("HARNESS_")}
            env["HARNESS_MODELS"] = str(Path(tmp) / "models.json")
            with patch.dict(os.environ, env, clear=True), patch.object(models, "_creds", return_value={}):
                main_res = models.upsert(
                    name="main-coder",
                    base_url="https://api.deepseek.com/v1",
                    api_key="key-main",
                    model="deepseek-flash",
                )
                atlas_res = models.upsert(
                    name="atlas-writer",
                    base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                    api_key="key-atlas",
                    model="gemini-4-neon",
                )
                self.assertTrue(main_res["ok"] and atlas_res["ok"])
                # 未单独指定 atlas 时默认跟随主核心模型。
                provider = atlas_sidecar._provider(lambda: None)
                self.assertIsNotNone(provider)
                self.assertEqual(provider.model, "deepseek-flash")

                # 为图谱副核心分配独立模型后立即生效，不改动主核心。
                sel = models.select("atlas", atlas_res["id"])
                self.assertTrue(sel["ok"], sel)
                provider_dedicated = atlas_sidecar._provider(lambda: None)
                self.assertIsNotNone(provider_dedicated)
                self.assertEqual(provider_dedicated.model, "gemini-4-neon")
                self.assertEqual(models.resolve("main")["model"], "deepseek-flash")

                # 清空 atlas 选择后重新跟随主核心。
                self.assertTrue(models.select("atlas", "")["ok"])
                provider_fallback = atlas_sidecar._provider(lambda: None)
                self.assertEqual(provider_fallback.model, "deepseek-flash")


if __name__ == "__main__":
    unittest.main()
