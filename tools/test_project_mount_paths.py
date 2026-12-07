"""Replay Dokan file callbacks against the real project write view."""

import ctypes as C
from ctypes import wintypes as T
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from loop import project_mount as dokan
from loop.project_transaction import View


@unittest.skipUnless(os.name == "nt", "uses the Windows Dokan callback ABI")
class ProjectMountPaths(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.project = root / "project"
        (self.project / "tests").mkdir(parents=True)
        (self.project / "value.txt").write_bytes(b"root")
        (self.project / "tests" / "value.txt").write_bytes(b"nested")
        self.view = View.create(root / "stages", self.project, ["path-test"])

        # Replay at the native callback boundary without loading the driver.
        self.mount = dokan.Mount.__new__(dokan.Mount)
        self.mount.view = self.view
        self.mount.readonly = False
        self.mount.excluded = frozenset()
        self.mount.material = self.mount.output_name = None
        self.mount.ops = dokan.Operations()
        self.mount.callbacks, self.mount.errors = [], []
        self.mount.open_names = {}
        self.mount.counter = 0
        self.mount._callbacks()

        info = C.POINTER(dokan.FileInfo)
        raw, pointer, number = T.LPCWSTR, C.c_void_p, C.c_uint32
        self.create = self.callback("create", raw, pointer, number, number, number, number, number, info)
        self.read = self.callback("read", raw, pointer, number, C.POINTER(number), C.c_int64, info)
        self.write = self.callback("write", raw, pointer, number, C.POINTER(number), C.c_int64, info)
        self.move = self.callback("move", raw, raw, T.BOOL, info)
        self.info = self.callback("info", raw, C.POINTER(dokan.ByHandle), info)

    def callback(self, name, *types):
        return C.WINFUNCTYPE(C.c_uint32, *types)(getattr(self.mount.ops, name))

    def open_path(self, raw, options=0):
        handle = dokan.FileInfo()
        status = self.create(raw, None, 0, 0, 0, 1, options, C.byref(handle))  # FILE_OPEN
        self.assertEqual(status, 0, raw)
        return handle

    def read_file(self, raw, handle):
        buffer = C.create_string_buffer(32)
        received = C.c_uint32()
        status = self.read(raw, buffer, len(buffer), C.byref(received), 0, C.byref(handle))
        self.assertEqual(status, 0, raw)
        return buffer.raw[:received.value]

    def test_unprefixed_path_keeps_the_exact_directory_for_read_write_and_rename(self):
        root = self.open_path(r"\value.txt")
        nested = self.open_path(r"tests\value.txt")
        self.assertEqual(self.read_file(r"\value.txt", root), b"root")
        self.assertEqual(self.read_file(r"tests\value.txt", nested), b"nested")
        self.assertEqual(self.read_file("value.txt", self.open_path("value.txt")), b"root")

        data = b"edited"
        written = C.c_uint32()
        status = self.write(r"tests\value.txt", data, len(data), C.byref(written), 0, C.byref(nested))
        self.assertEqual((status, written.value), (0, len(data)))
        self.assertEqual(self.move(r"tests\value.txt", r"tests\renamed.txt", False, C.byref(nested)), 0)
        self.assertEqual(self.read_file(r"tests\renamed.txt", nested), data)
        self.assertEqual(self.read_file(r"\value.txt", root), b"root")
        self.assertEqual(self.view.read("tests/renamed.txt", 0, 32), data)
        self.assertEqual((self.project / "tests" / "value.txt").read_bytes(), b"nested")
        self.assertEqual((self.project / "value.txt").read_bytes(), b"root")

    def test_empty_callback_name_needs_an_existing_handle(self):
        root = self.open_path("\\", options=1)  # FILE_DIRECTORY_FILE
        info = dokan.ByHandle()
        self.assertEqual(self.info("", C.byref(info), C.byref(root)), 0)
        self.assertEqual(info.attributes, 16)  # FILE_ATTRIBUTE_DIRECTORY

        nested = self.open_path(r"\tests\value.txt")
        self.assertEqual(self.read_file("", nested), b"nested")
        unknown = dokan.FileInfo()
        self.assertEqual(self.info("", C.byref(info), C.byref(unknown)), 0xc0000022)

    def test_invalid_callback_paths_cannot_create_files(self):
        for raw in ("", ".", r"..\outside.txt", r"\tests\..\outside.txt",
                    r"C:\outside.txt", r"C:outside.txt", r"\\server\share\x", r"\\?\C:\x",
                    r"\/outside.txt", r".git\new.txt", "value.txt:stream"):
            with self.subTest(raw=raw):
                handle = dokan.FileInfo()
                status = self.create(raw, None, 0, 0, 0, 2, 0, C.byref(handle))  # FILE_CREATE
                self.assertEqual(status, 0xc0000022)
        self.assertEqual(self.view.changes(), {})


@unittest.skipUnless(os.name == "nt", "uses Windows handle errors")
class ProjectMountReadiness(unittest.TestCase):
    def setUp(self):
        self.mount = dokan.Mount.__new__(dokan.Mount)
        self.mount.target = Path("mount")
        self.mount.options = SimpleNamespace(timeout=30000)
        self.mount.attachment = {"volume": "test volume"}

    def test_reads_metadata_on_a_fresh_handle_and_closes_each_attempt(self):
        kernel = Mock()
        kernel.CreateFileW.side_effect = [101, 102]

        def info(handle, output):
            if handle == 101:
                C.set_last_error(87)
                return False
            C.cast(output, C.POINTER(dokan.ByHandle)).contents.attributes = 16
            return True

        kernel.GetFileInformationByHandle.side_effect = info
        with (patch("loop.repository_staging._kernel", return_value=kernel),
              patch.object(dokan.os, "readlink", return_value="test volume"),
              patch.object(dokan.time, "sleep") as pause):
            self.mount.wait_ready(Mock())
        self.assertEqual(kernel.CloseHandle.call_args_list, [call(101), call(102)])
        pause.assert_called_once()

    def test_already_ready_mount_does_not_sleep(self):
        with (patch.object(dokan, "_read_mount_root", return_value=16),
              patch.object(dokan.os, "readlink", return_value="test volume"),
              patch.object(dokan.time, "sleep") as pause):
            self.mount.wait_ready(Mock())
        pause.assert_not_called()

    def test_cancellation_during_retry_keeps_the_original_error(self):
        cancelled = dokan.W.Problem("cancelled", "fixture cancellation", 409)
        validate = Mock(side_effect=[None, cancelled])
        with (patch.object(dokan, "_read_mount_root", side_effect=C.WinError(87)) as probe,
              patch.object(dokan.time, "sleep"),
              self.assertRaises(dokan.W.Problem) as error):
            self.mount.wait_ready(validate)
        self.assertIs(error.exception, cancelled)
        probe.assert_called_once_with(self.mount.target)

    def test_deadline_and_unrelated_error_stop_the_wait(self):
        for winerror, code in ((87, "project_mount_not_ready"), (5, "project_mount_unavailable")):
            with (self.subTest(winerror=winerror),
                  patch.object(dokan, "_read_mount_root", side_effect=C.WinError(winerror)) as probe,
                  patch.object(dokan.time, "monotonic", side_effect=[10, 40]),
                  patch.object(dokan.time, "sleep") as pause,
                  self.assertRaises(dokan.W.Problem) as error):
                self.mount.wait_ready(Mock())
            self.assertEqual(error.exception.code, code)
            probe.assert_called_once_with(self.mount.target)
            pause.assert_not_called()

    def test_successful_read_after_deadline_does_not_start_the_command(self):
        with (patch.object(dokan, "_read_mount_root", return_value=16),
              patch.object(dokan.time, "monotonic", side_effect=[10, 40]),
              patch.object(dokan.os, "readlink") as readlink,
              self.assertRaises(dokan.W.Problem) as error):
            self.mount.wait_ready(Mock())
        self.assertEqual(error.exception.code, "project_mount_not_ready")
        readlink.assert_not_called()


if __name__ == "__main__":
    unittest.main()
