"""Offline HTTP transport tests with synthetic Atlas callbacks."""

import http.client
import json
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "atlas-core"), str(ROOT / "atlas-mcp")]
from atlas_mcp.http_viewer import LocalServer
from atlas_mcp.protocol import Protocol


class AtlasHTTPTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.assets = Path(self.directory.name)
        for name in ("index.html", "atlas.js", "styles.css", "private.txt"):
            (self.assets / name).write_bytes(name.encode("ascii"))
        self.requests = []
        self.server = LocalServer(self.view, self.source, protocol=Protocol(object()), ui_root=self.assets)
        self.server.close()
        self.server.start()
        self.addCleanup(self.server.close)
        self.view_url = urlsplit(self.server.view_url("demo/α"))
        self.origin = f"{self.view_url.scheme}://{self.view_url.netloc}"
        self.viewer_token = parse_qs(self.view_url.fragment)["token"][0]

    def view(self, run_id):
        self.requests.append(("view", run_id))
        if run_id == "invalid":
            raise ValueError("private validation detail")
        if run_id == "missing":
            raise KeyError("private missing detail")
        return {"runId": run_id}

    def source(self, run_id, frame, symbol):
        self.requests.append(("source", run_id, frame, symbol))
        return {"runId": run_id, "frame": frame, "symbol": symbol}

    def request(self, method, path, *, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.view_url.port, timeout=3)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            connection.close()

    def viewer_headers(self):
        return {"Authorization": f"Bearer {self.viewer_token}"}

    def mcp_headers(self):
        return {
            "Authorization": f"Bearer {self.server.mcp_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
        }

    def test_idempotent_start_and_url_fragment(self):
        self.assertIs(self.server.start(), self.server)
        self.assertEqual(urlsplit(self.server.view_url("demo/α")), self.view_url)
        self.assertEqual(self.view_url.hostname, "127.0.0.1")
        self.assertEqual(self.view_url.path, "/")
        self.assertFalse(self.view_url.query)
        self.assertEqual(parse_qs(self.view_url.fragment)["run"], ["demo/α"])
        self.assertNotEqual(self.viewer_token, self.server.mcp_token)
        self.assertEqual(self.server.mcp_url, self.origin + "/mcp")

    def test_static_uses_fixed_bundle_and_restrictive_headers(self):
        supported = {
            "/": ("index.html", "text/html"),
            "/index.html": ("index.html", "text/html"),
            "/atlas.js": ("atlas.js", "text/javascript"),
            "/styles.css": ("styles.css", "text/css"),
        }
        for path, (name, mime) in supported.items():
            with self.subTest(path=path):
                status, headers, raw = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertEqual(raw, name.encode("ascii"))
                self.assertTrue(headers["Content-Type"].startswith(mime))
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertEqual(headers["Referrer-Policy"], "no-referrer")
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
                self.assertNotIn("'unsafe-inline'", headers["Content-Security-Policy"])
        for path in ("/private.txt", "/%2e%2e/private.txt", "/atlas.js/../private.txt", "/styles.css?alternate"):
            self.assertEqual(self.request("GET", path)[0], 404, path)
        self.assertEqual(self.request("GET", "//atlas.js")[0], 400)

    def test_host_origin_and_tokens_gate_read_only_viewer(self):
        query = "/api/view?" + urlencode({"runId": "demo/α"})
        auth = self.viewer_headers()
        self.assertEqual(self.request("GET", query)[0], 401)
        self.assertEqual(self.request("GET", query + "&token=" + self.viewer_token)[0], 401)
        self.assertEqual(self.request("GET", query, headers=self.mcp_headers())[0], 401)
        self.assertEqual(self.request("GET", query, headers={**auth, "Host": "elsewhere.test"})[0], 403)
        self.assertEqual(self.request("GET", query, headers={**auth, "Origin": "null"})[0], 403)
        self.assertEqual(self.request("GET", "/", headers={"Origin": "http://elsewhere.test"})[0], 403)
        self.assertEqual(self.request("POST", query, headers=auth)[0], 405)
        self.assertEqual(self.requests, [])
        status, headers, raw = self.request("GET", query, headers={**auth, "Origin": self.origin})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), {"runId": "demo/α"})
        self.assertIsNone(headers["Access-Control-Allow-Origin"])
        self.assertEqual(self.requests, [("view", "demo/α")])

    def test_source_requires_exact_values_and_callback_errors_are_safe(self):
        auth = self.viewer_headers()
        params = {"runId": "demo", "frame": "rev?1", "symbol": "src/a.py:Function β"}
        status, _, raw = self.request("GET", "/api/source?" + urlencode(params), headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), params)
        self.assertEqual(self.requests, [("source", "demo", "rev?1", "src/a.py:Function β")])
        for path in ("/api/source?runId=demo", "/api/view?runId=%FF", "/api/view?runId=a&runId=b",
                     "/api/view?runId=a&file=private.txt"):
            self.assertEqual(self.request("GET", path, headers=auth)[0], 400, path)
        for run_id, expected in (("missing", 404), ("invalid", 400)):
            status, _, raw = self.request("GET", "/api/view?runId=" + run_id, headers=auth)
            self.assertEqual(status, expected)
            self.assertIsInstance(json.loads(raw)["error"], str)
            self.assertNotIn(b"private", raw)

    def test_streamable_http_initialize_post_notification_and_methods(self):
        headers = self.mcp_headers()
        initialize = {
            "jsonrpc": "2.0", "method": "initialize", "id": "hello",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "offline-test", "version": "1"}},
        }
        self.assertEqual(self.request("POST", "/mcp", body=json.dumps(initialize), headers=self.viewer_headers())[0], 401)
        status, response_headers, raw = self.request("POST", "/mcp", body=json.dumps(initialize), headers=headers)
        self.assertEqual(status, 200)
        self.assertTrue(response_headers["Content-Type"].startswith("application/json"))
        self.assertIsNone(response_headers["Mcp-Session-Id"])
        result = json.loads(raw)
        self.assertEqual(result["id"], "hello")
        self.assertEqual(result["result"]["protocolVersion"], "2025-06-18")
        # Notifications and separate requests can use new HTTP connections.
        notice = b'{"jsonrpc":"2.0","method":"notifications/initialized"}'
        status, response_headers, raw = self.request("POST", "/mcp", body=notice, headers=headers)
        self.assertEqual((status, raw, response_headers["Content-Length"]), (202, b"", "0"))
        ping = b'{"jsonrpc":"2.0","id":2,"method":"ping"}'
        status, _, raw = self.request("POST", "/mcp", body=ping, headers=headers)
        self.assertEqual((status, json.loads(raw)["result"]), (200, {}))
        for method in ("GET", "DELETE"):
            status, response_headers, _ = self.request(method, "/mcp", headers=headers)
            self.assertEqual((status, response_headers["Allow"]), (405, "POST"))

    def test_streamable_http_keeps_shared_legacy_negotiation_coherent(self):
        headers = {**self.mcp_headers(), "MCP-Protocol-Version": "2024-11-05"}
        initialize = {
            "jsonrpc": "2.0", "method": "initialize", "id": 1,
            "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                       "clientInfo": {"name": "offline-test", "version": "1"}},
        }
        status, _, raw = self.request("POST", "/mcp", body=json.dumps(initialize), headers=headers)
        self.assertEqual((status, json.loads(raw)["result"]["protocolVersion"]), (200, "2024-11-05"))
        ping = b'{"jsonrpc":"2.0","id":2,"method":"ping"}'
        status, _, raw = self.request("POST", "/mcp", body=ping, headers=headers)
        self.assertEqual((status, json.loads(raw)["result"]), (200, {}))

    def test_streamable_http_rejects_invalid_framing_and_media(self):
        headers = self.mcp_headers()
        body = b'{"jsonrpc":"2.0","id":2,"method":"ping"}'
        for changes, expected in (
            ({"MCP-Protocol-Version": "2025-01-01"}, 400),
            ({"Accept": "application/json"}, 406),
            ({"Accept": "application/json, text/event-stream;q=0"}, 406),
            ({"Content-Type": "text/plain"}, 415),
            ({"Content-Length": "33554433"}, 413),
            ({"Transfer-Encoding": "chunked"}, 400),
            ({"Origin": "http://elsewhere.test"}, 403),
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.request("POST", "/mcp", body=body, headers={**headers, **changes})[0], expected)
        for invalid in (b"[{}]", b"\xff", b'{"jsonrpc":"2.0","id":1,"result":{}}',
                        b'{"jsonrpc":"2.0","id":1,"id":2,"method":"ping"}'):
            self.assertEqual(self.request("POST", "/mcp", body=invalid, headers=headers)[0], 400)

    def test_viewer_only_has_no_mcp_endpoint(self):
        self.server.close()
        self.server = LocalServer(self.view, self.source, ui_root=self.assets).start()
        self.addCleanup(self.server.close)
        self.view_url = urlsplit(self.server.view_url("demo"))
        self.assertIsNone(self.server.mcp_token)
        self.assertIsNone(self.server.mcp_url)
        self.assertEqual(self.request("POST", "/mcp")[0], 404)


if __name__ == "__main__":
    unittest.main()
