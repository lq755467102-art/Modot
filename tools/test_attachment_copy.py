"""Behavioral coverage for the host-side Save Copy action."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

from loop import attachment_references, attachment_stream, attachments, projects
from loop.windows_paths import io_path
from tools.test_conversations import ConversationFixture


class AttachmentCopyTests(ConversationFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.ident = self.call("POST")[1]["id"]
        self.url = f"/{self.ident}/attachments"
        directory = TemporaryDirectory(prefix="modot-copy-original-")
        self.addCleanup(directory.cleanup)
        self.originals = Path(directory.name).resolve()

    def attach(self, original, *, activate=True):
        rid = uuid4().hex
        status, item = self.call("POST", self.url, {
            "referencePath": str(original), "importId": rid, "staged": True,
        })
        self.assertEqual((status, item["status"]), (200, "staged"))
        if activate:
            status, item = self.call("POST", self.url, {"activate": rid})
            self.assertEqual((status, item["status"]), (200, "ready"))
        return item

    def save_copy(self, source):
        return self.call("POST", self.url, {"saveCopy": source["id"], "_request_id": uuid4().hex})

    def owned_dirs(self, source):
        return {path.name for path in attachments.import_directory(self.ident, source["id"]).parent.iterdir()}

    def wait_for_document(self, rid):
        deadline = monotonic() + 15
        while monotonic() < deadline:
            info = projects.conversation(self.ident)["attachments"][rid].get("document", {})
            if info.get("state") in {"ready", "partial", "failed", "cancelled"}:
                return info
            sleep(0.05)
        self.fail("Attachment parser did not finish")

    def test_large_binary_copy_has_separate_identity_and_survives_original_removal(self):
        original = self.originals / "source.bin"
        chunk = b"\x00" + b"q" * (1024 * 1024 - 1)
        digest = hashlib.sha256()
        with original.open("wb") as stream:
            for _ in range(21):
                stream.write(chunk)
                digest.update(chunk)
        source = self.attach(original)
        unchanged = projects.conversation(self.ident)["attachments"][source["id"]]
        status, reply = self.save_copy(source)
        self.assertEqual(status, 200, reply)
        self.assertNotEqual(reply["id"], source["id"])
        self.assertEqual((reply["copiedFrom"], reply["name"], reply["bytes"], reply["hash"]),
                         (source["id"], original.name, original.stat().st_size, digest.hexdigest()))
        self.assertNotIn("data", reply)
        self.assertNotIn("dataUrl", reply)
        rows = projects.conversation(self.ident)["attachments"]
        self.assertEqual(rows[source["id"]], unchanged)
        item = rows[reply["id"]]
        self.assertTrue(attachment_references.is_streamed_copy(item))
        archived = attachment_references.verify(item)
        with archived.open("rb") as stream:
            self.assertEqual(hashlib.file_digest(stream, "sha256").hexdigest(), digest.hexdigest())
        self.assertEqual(self.save_copy(source)[1]["id"], reply["id"])

        moved = original.rename(original.with_name("moved.bin"))
        self.assertEqual(self.save_copy(source)[1]["id"], reply["id"])
        self.assertEqual(self.call("POST", self.url, {"remove": source["id"]})[0], 200)
        self.assertEqual(attachment_references.verify(item), archived)
        self.assertEqual(self.call("POST", self.url, {"remove": reply["id"]})[0], 200)
        self.assertFalse(archived.exists())
        self.assertEqual(moved.stat().st_size, 21 * 1024 * 1024)

    @unittest.skipUnless(os.name == "nt", "Windows extended paths")
    def test_remove_long_saved_copy_deletes_the_file_and_preserves_the_original(self):
        original = self.originals / ("长" * 210 + ".txt")
        self.addCleanup(io_path(original).unlink, missing_ok=True)
        data = b"long source"
        io_path(original).write_bytes(data)
        source = self.attach(original)
        status, saved = self.save_copy(source)
        self.assertEqual(status, 200, saved)
        owned = attachments.import_directory(self.ident, saved["id"]) / original.name
        self.addCleanup(io_path(owned).unlink, missing_ok=True)
        self.assertGreater(len(str(owned)), 260)
        self.assertEqual(io_path(owned).read_bytes(), data)

        status, reply = self.call("POST", self.url, {"remove": saved["id"], "_request_id": uuid4().hex})
        self.assertEqual((status, reply), (200, {"ok": True}))
        self.assertEqual(io_path(original).read_bytes(), data)
        rows = projects.conversation(self.ident)["attachments"]
        self.assertIn(source["id"], rows)
        self.assertNotIn(saved["id"], rows)
        self.assertFalse(io_path(owned).exists(), "Removing an attachment must delete its owned file")

    def test_source_belongs_to_same_conversation_and_uses_existing_count_limit(self):
        original = self.originals / "pending.txt"
        original.write_text("pending", encoding="utf-8")
        source = self.attach(original, activate=False)
        self.assertEqual(self.save_copy(source)[0], 404)
        self.assertEqual(self.call("POST", self.url, {"activate": source["id"]})[0], 200)
        other = self.call("POST")[1]["id"]
        self.assertEqual(self.call("POST", f"/{other}/attachments", {"saveCopy": source["id"]})[0], 404)
        with patch.dict(os.environ, {"HARNESS_ATTACHMENT_COUNT": "1"}):
            status, result = self.save_copy(source)
        self.assertEqual((status, result.get("code")), (413, "attachment_limit"))
        self.assertEqual(self.owned_dirs(source), {source["id"]})

    def test_original_change_during_copy_cleans_unpublished_payload(self):
        original = self.originals / "changing.txt"
        original.write_bytes(b"old version")
        source = self.attach(original)
        copy_original = attachment_stream.copy_original

        def change_original_after_copy(*args):
            saved = copy_original(*args)
            original.write_bytes(b"new version with another length")
            return saved

        with patch.object(attachment_stream, "copy_original", side_effect=change_original_after_copy):
            status, result = self.save_copy(source)
        self.assertEqual((status, result.get("code")), (409, "attachment_changed"))
        self.assertEqual(self.owned_dirs(source), {source["id"]})
        self.assertEqual(original.read_bytes(), b"new version with another length")

    def test_removal_while_copying_blocks_publication_without_blocking_removal(self):
        original = self.originals / "revoked.txt"
        original.write_bytes(b"keep original")
        source = self.attach(original)
        copying = Event()
        finish = Event()
        copy_original = attachment_stream.copy_original

        def hold_copy(*args):
            saved = copy_original(*args)
            copying.set()
            finish.wait(5)
            return saved

        with (patch.object(attachment_stream, "copy_original", side_effect=hold_copy),
              ThreadPoolExecutor(max_workers=2) as pool):
            save = pool.submit(self.save_copy, source)
            try:
                self.assertTrue(copying.wait(5))
                removal = pool.submit(self.call, "POST", self.url, {"remove": source["id"]})
                self.assertEqual(removal.result(timeout=2)[0], 200)
            finally:
                finish.set()
            self.assertEqual(save.result(timeout=5)[0], 404)
        self.assertEqual(self.owned_dirs(source), {source["id"]})
        self.assertEqual(original.read_bytes(), b"keep original")

    def test_concurrent_saves_publish_one_copy_and_clear_other_attempt(self):
        original = self.originals / "same.txt"
        original.write_bytes(b"one saved version")
        source = self.attach(original)
        staged = Barrier(2, timeout=5)
        copy_original = attachment_stream.copy_original

        def synchronize(*args):
            saved = copy_original(*args)
            staged.wait()
            return saved

        with (patch.object(attachment_stream, "copy_original", side_effect=synchronize),
              ThreadPoolExecutor(max_workers=2) as pool):
            requests = [pool.submit(self.save_copy, source) for _ in range(2)]
            (first_status, first), (second_status, second) = [request.result(timeout=10) for request in requests]
        self.assertEqual((first_status, second_status), (200, 200), (first, second))
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(self.owned_dirs(source), {source["id"], first["id"]})

    def test_saved_csv_uses_existing_document_parser(self):
        original = self.originals / "review.csv"
        original.write_bytes(b"check,result\ncopy,ready\n")
        source = self.attach(original)
        status, saved = self.save_copy(source)
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["document"]["sourceHash"], saved["hash"])
        # The parser can briefly keep the source open on Windows.
        if source.get("document"):
            self.wait_for_document(source["id"])
        document = self.wait_for_document(saved["id"])
        original.unlink()
        self.assertEqual(document["state"], "ready", document)
        projects.snapshot(self.ident)
        row = projects.read_resource(self.ident, saved["id"], "sheet-1-row-2")
        self.assertEqual(json.loads(row["text"]), ["copy", "ready"])
        self.assertEqual(self.call("POST", self.url, {"remove": saved["id"]})[0], 200)


if __name__ == "__main__":
    unittest.main()
