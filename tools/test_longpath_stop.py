"""会话停止信号的长路径兼容和错误回执。"""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from loop import control
from loop.windows_paths import io_path
from tools.test_conversations import ConversationFixture


class StopControlTests(ConversationFixture, unittest.TestCase):
    def check_signal_lifecycle(self, directory):
        target = control.path(directory)
        watch = control.StopWatch(target)
        with self.assertNoLogs("loop.control", level="WARNING"):
            self.assertFalse(watch())

        self.assertEqual(control.request_stop(directory, "完成当前步", after_turn=True), target)
        self.assertTrue(watch())
        self.assertTrue(watch.after_turn())
        self.assertFalse(watch.immediate())
        self.assertEqual(watch.why(), "完成当前步")

        control.request_stop(directory, "马上停止")
        self.assertTrue(watch.immediate())
        self.assertFalse(watch.after_turn())
        self.assertEqual(watch.why(), "马上停止")

        self.assertEqual(control.clear(directory), target)
        self.assertFalse(io_path(target).exists())
        self.assertFalse(watch())
        self.assertEqual(watch.why(), "")

        control.request_stop(directory, "第二轮")
        self.assertEqual(control.clear(target), target)
        self.assertFalse(watch.immediate())

    def test_short_signal_lifecycle(self):
        self.check_signal_lifecycle(self.root)

    @unittest.skipUnless(os.name == "nt", "Windows long-path compatibility")
    def test_long_signal_lifecycle(self):
        directory = self.root
        while len(str(control.path(directory))) <= 264:
            directory /= "会话目录" * 10
        self.check_signal_lifecycle(directory)

    def test_read_failure_preserves_the_last_confirmed_stop_mode(self):
        target = control.request_stop(self.root, "完成当前步", after_turn=True)
        watch = control.StopWatch(target)
        self.assertTrue(watch.after_turn())

        control.request_stop(self.root, "现在停")
        with patch.object(Path, "read_text", side_effect=PermissionError(13, "夹具拒绝读取")):
            with self.assertLogs("loop.control", level="WARNING") as log:
                self.assertTrue(watch())
                self.assertFalse(watch.immediate())
                self.assertEqual(watch.why(), "完成当前步")
        self.assertEqual(len(log.output), 1)
        self.assertIn("夹具拒绝读取", log.output[0])
        self.assertTrue(watch.immediate())
        self.assertEqual(watch.why(), "现在停")

    def test_failed_stop_write_returns_a_specific_error(self):
        status, thread = self.call("POST", body={"title": "停止指令写入失败"})
        self.assertEqual(status, 200, thread)
        ident = thread["id"]
        directory = self.sv._resolve_sid(ident)
        with patch.object(control, "atomic_json", side_effect=PermissionError(13, "夹具拒绝写入")):
            status, result = self.call("POST", f"/{ident}/stop")
        self.assertEqual(status, 503, result)
        self.assertEqual(result["code"], "stop_write_failed")
        self.assertIn("停止指令未送达", result["error"])
        self.assertIn("夹具拒绝写入", result["error"])
        self.assertFalse(io_path(control.path(directory)).exists())

        status, result = self.call("POST", f"/{ident}/stop")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["state"], "stopping")
        self.assertTrue(control.StopWatch(control.path(directory)).immediate())


if __name__ == "__main__":
    unittest.main()
