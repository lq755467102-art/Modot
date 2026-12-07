"""Parse real local document references without writing beside the originals."""

from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from uuid import uuid4

from loop import attachments, projects, workbench as W
from tools.test_conversations import ConversationFixture


class ReferenceDocumentTests(ConversationFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        original_root = TemporaryDirectory(prefix="modot-reference-documents-")
        self.addCleanup(original_root.cleanup)
        self.originals = Path(original_root.name).resolve()
        self.sibling = self.originals / "parse-result.json"
        self.sibling.write_bytes(b"unrelated source-side file")
        status, conversation = self.call("POST")
        self.assertEqual(status, 200, conversation)
        self.ident = conversation["id"]
        self.route = f"/{self.ident}/attachments"

    def attach(self, name, data):
        original = self.originals / name
        original.write_bytes(data)
        rid = uuid4().hex
        status, staged = self.call("POST", self.route, {
            "referencePath": str(original), "importId": rid, "staged": True,
        })
        self.assertEqual((status, staged.get("storage")), (200, "local_reference"), staged)
        status, activated = self.call("POST", self.route, {"activate": rid})
        self.assertEqual(status, 200, activated)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            status, listing = self.call("GET", self.route)
            self.assertEqual(status, 200, listing)
            item = next(entry for entry in listing["attachments"] if entry["id"] == rid)
            state = item.get("document", {}).get("state")
            if state in {"ready", "partial", "failed", "cancelled"}:
                self.assertIn(state, {"ready", "partial"}, item["document"])
                result_dir = attachments.import_directory(self.ident, rid)
                self.assertEqual({entry.name for entry in result_dir.iterdir()}, {"parse-result.json"})
                self.assertEqual(original.read_bytes(), data)
                self.assertEqual(self.sibling.read_bytes(), b"unrelated source-side file")
                projects.snapshot(self.ident)
                return original, item
            time.sleep(0.05)
        self.fail("Referenced document parser did not finish")

    def test_csv_reference_preserves_sheet_row_locator_and_rejects_source_change(self):
        original, item = self.attach("review.csv", b'File,Note\r\nloop.py,"line one\nline two, here"\r\n')
        rid = item["id"]
        index = projects.read_resource(self.ident, rid, "locations")
        self.assertEqual((index["readKind"], index["locations"]), ("table_sheets", ["sheet-1"]))
        row = projects.read_resource(self.ident, rid, "sheet-1-row-2")
        self.assertEqual(row["readKind"], "table")
        self.assertEqual(json.loads(row["text"]), ["loop.py", "line one\nline two, here"])
        self.assertEqual(row["source"]["hash"], item["hash"])
        original.write_bytes(b"File,Note\nchanged,source\n")
        with self.assertRaises(W.Problem) as error:
            projects.read_resource(self.ident, rid, "sheet-1-row-2")
        self.assertEqual(error.exception.code, "attachment_changed")
        status, response = self.call("POST", self.route, {"preview": rid, "locator": "sheet-1-row-2"})
        self.assertEqual((status, response.get("code")), (409, "attachment_changed"), response)

    def test_pdf_reference_previews_page_text_and_cleans_just_session_result(self):
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

        writer = PdfWriter()
        page = writer.add_blank_page(300, 300)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 20 200 Td (Referenced PDF text) Tj ET")
        page[NameObject("/Contents")] = stream
        buffer = BytesIO()
        writer.write(buffer)
        data = buffer.getvalue()
        original, item = self.attach("source.pdf", data)
        rid = item["id"]
        status, response = self.call("POST", self.route, {"preview": rid, "locator": "page-1"})
        self.assertEqual(status, 200, response)
        self.assertIn("Referenced PDF text", response["text"])
        self.assertEqual(response["source"]["locator"], "page-1")
        self.assertEqual(self.call("POST", self.route, {"remove": rid})[0], 200)
        self.assertEqual(list(attachments.import_directory(self.ident, rid).iterdir()), [])
        self.assertEqual(original.read_bytes(), data)
        self.assertEqual(self.sibling.read_bytes(), b"unrelated source-side file")


if __name__ == "__main__":
    unittest.main()
