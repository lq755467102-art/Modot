"""Project download authority and the visibility of its staged bytes."""
import hashlib
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from loop import permissions, project_download, project_task_view, workbench as W
from loop.tools import current_call, reset_call, set_call
from tools import test_checkout_permissions as fixtures


class ProjectDownloads(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.CheckoutPermissions("test_open_existing_project_in_each_preset")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    @contextmanager
    def running(self, mode):
        session = self.case.chat(mode)
        self.case.start(session)
        with self.case.owner(session) as root:
            try:
                yield session, root
            finally:
                project_task_view.settle(session, current_call()["runId"], "paused")

    def test_completed_download_is_visible_in_the_run_only(self):
        session = self.case.chat("full")
        self.case.start(session)
        content = b"sample\x00asset\xff"
        with self.case.owner(session) as root:
            self.addCleanup(project_task_view.settle, session, current_call()["runId"], "paused")
            with patch.object(project_download, "download_chunks", return_value=(c for c in (content[:3], content[3:]))):
                result = project_download.run(root, self.case.rid, "https://files.example.org/a.bin", "a.bin")
            self.assertTrue(result["staged"])
            self.assertEqual(result["sha256"], hashlib.sha256(content).hexdigest())
            self.assertEqual(project_task_view.lookup(session, self.case.rid).read("a.bin", 0, 100), content)
            self.assertFalse((self.case.folder / "a.bin").exists())

    def test_user_denial_happens_before_dns_and_keeps_the_existing_file(self):
        with self.running("ask") as (session, root):
            decision = []
            def deny():
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    rows = permissions.listing(session=session)
                    if rows:
                        row = rows[0]
                        decision.append(row["action"])
                        permissions.route("POST", [row["id"]], {"decision":"deny", "fingerprint":row["fingerprint"]})
                        return
                    time.sleep(.03)
            worker = threading.Thread(target=deny, daemon=True)
            with patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS before approval")):
                worker.start()
                with self.assertRaises(W.Problem) as denied:
                    project_download.run(root, self.case.rid, "https://files.example.org/a", "existing.txt", True)
                worker.join(5)
            self.assertEqual(denied.exception.code, "approval_denied")
            self.assertEqual(decision[0]["destination"], "existing.txt")
            self.assertEqual((self.case.folder/"existing.txt").read_text(), "original")

    def test_download_uses_the_named_target_and_rejects_a_reserved_path_before_transfer(self):
        url = "https://files.example.org/remote.bin"
        def chunks(*args):
            yield b"verified bytes"

        with self.running("full") as (session, root):
            with patch.object(project_download, "download_chunks", side_effect=chunks) as download:
                with self.assertRaises(W.Problem) as blocked:
                    project_download.run(root, self.case.rid, url, ".harness-check/remote.bin")
                self.assertEqual(blocked.exception.code, "download_destination_denied")
                download.assert_not_called()
                result = project_download.run(root, self.case.rid, url, "existing.txt", True)
            view = project_task_view.lookup(session, self.case.rid)
            self.assertEqual(result["path"], "existing.txt")
            self.assertEqual(list(view.changes()), ["existing.txt"])
            self.assertEqual(view.read("existing.txt", 0, 80), b"verified bytes")
            self.assertEqual((self.case.folder / "existing.txt").read_text(), "original")
            self.assertFalse((self.case.folder / "remote.bin").exists())

    def test_chat_mode_change_midstream_discards_partial_overwrite(self):
        with self.running("full") as (session, root):
            def stream(url, check, check_length=None):
                yield b"x" * 32768
                view = project_task_view.lookup(session, self.case.rid)
                self.assertEqual(view.read("existing.txt", 0, 80), b"original")
                self.assertTrue(any(p.stat().st_size for p in view.directory.glob("*.incoming")))
                permissions.change_preset(dict(mode="ask", expectedRevision=permissions.profile(session)["revision"]), session)
                yield b"trailing bytes"
            with patch.object(project_download, "download_chunks", stream), self.assertRaises(W.Problem):
                project_download.run(root, self.case.rid, "https://files.example.org/a", "existing.txt", True)
            self.assertEqual((self.case.folder/"existing.txt").read_text(), "original")
            view = project_task_view.lookup(session, self.case.rid)
            self.assertEqual(list(view.directory.glob("*.incoming")), [])
            self.assertEqual(view.changes(), {})

    def test_truncated_wrong_hash_and_concurrent_replacement_leave_prior_bytes(self):
        with self.running("full") as (session, root):
            def transfer(url, check, check_length=None):
                yield b"partial"
                if url.endswith("truncated"):
                    raise W.Problem("download_incomplete", "transfer stopped", 502)
                if url.endswith("race"):
                    (self.case.folder / "existing.txt").write_bytes(b"changed by user")
            for name, code in (("truncated","download_incomplete"), ("wrong","download_checksum"), ("race","revision_conflict")):
                with self.subTest(name=name), patch.object(project_download, "download_chunks", transfer):
                    with self.assertRaises(W.Problem) as failed:
                        project_download.run(root, self.case.rid, "https://files.example.org/"+name,
                                             "existing.txt", True, "0"*64 if name=="wrong" else None)
                    self.assertEqual(failed.exception.code, code)
                    view = project_task_view.lookup(session, self.case.rid)
                    self.assertEqual(view.changes(), {})
                    self.assertEqual(list(view.directory.glob("*.incoming")), [])
                    self.assertEqual((self.case.folder/"existing.txt").read_bytes(),
                                     b"changed by user" if name=="race" else b"original")


class PublicTransport(unittest.TestCase):
    @contextmanager
    def endpoint(self):
        requests = []
        class Site(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                requests.append((self.path, self.headers))
                if self.path in ("/redirect", "/private"):
                    self.send_response(302)
                    self.send_header("Location", "/asset" if self.path == "/redirect" else "http://127.0.0.1/internal")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", "6" if self.path=="/truncated" else "3")
                self.end_headers()
                self.wfile.write(b"a\x00b")
        server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        connect, resolve = socket.create_connection, socket.getaddrinfo
        def dns(host, port, *args, **kwargs):
            return resolve("93.184.216.34" if host == "files.example.org" else host, port, *args, **kwargs)
        def dial(address, **kwargs):
            self.assertEqual(address, ("93.184.216.34",server.server_port))
            return connect(("127.0.0.1",server.server_port), **kwargs)
        try:
            with patch.object(socket,"getaddrinfo",dns), patch.object(socket,"create_connection",dial):
                yield "http://files.example.org:"+str(server.server_port), requests
        finally:
            server.shutdown()
            server.server_close()
            worker.join(3)

    def test_public_redirect_gets_binary_bytes_with_no_host_credentials(self):
        with self.endpoint() as (base, requests):
            self.assertEqual(b"".join(project_download.download_chunks(base+"/redirect", lambda:None)), b"a\x00b")
            self.assertEqual([p for p, _ in requests], ["/redirect","/asset"])
            for _, headers in requests:
                self.assertNotIn("Cookie", headers)
                self.assertNotIn("Authorization", headers)

    def test_private_redirect_and_short_body_are_rejected(self):
        with self.endpoint() as (base, requests):
            for path, code in (("/private","download_address_denied"),("/truncated","download_incomplete")):
                with self.subTest(path=path), self.assertRaises(W.Problem) as failed:
                    list(project_download.download_chunks(base + path, lambda:None))
                self.assertEqual(failed.exception.code, code)
            self.assertEqual([p for p, _ in requests], ["/private","/truncated"])

    def test_network_receipt_comes_from_the_response_and_transferred_bytes(self):
        with tempfile.TemporaryDirectory() as tmp, self.endpoint() as (base, requests):
            data = Path(tmp)
            directory = data / 'runs' / 'receipt-fixture'
            directory.mkdir(parents=True)
            action_id = 'e' * 32
            token = set_call(dict(sessionId=directory.name, runId='f' * 32,
                                  actionId=action_id, tool='download_project_file'))
            try:
                with patch.object(W.P, 'data_root', return_value=data):
                    received = b''.join(project_download.download_chunks(base + '/asset', lambda: None))
            finally:
                reset_call(token)
            rows = [json.loads(line) for line in (directory / 'events.jsonl').read_text(encoding='utf8').splitlines()]
        self.assertEqual([path for path, _ in requests], ['/asset'])
        self.assertEqual([row['networkState'] for row in rows], ['connecting', 'response', 'received'])
        self.assertTrue(all(row['act'] == 'network_activity' and row['action_id'] == action_id for row in rows))
        self.assertEqual(rows[-1]['networkHost'], 'files.example.org')
        self.assertEqual(rows[-1]['httpStatus'], 200)
        self.assertEqual(rows[-1]['bytesReceived'], len(received))
