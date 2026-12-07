"""Exercise both Atlas hosts in hidden Electron against a loopback fixture."""

from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlsplit


_UI = Path(__file__).resolve().parents[1] / "atlas-ui"
_TOKEN = "atlas-fixture-viewer-token"
_DIGEST = "8" * 64
_CHANGED_DIGEST = "9" * 64
_FILE_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/atlas.js": ("atlas.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}


def fixture_frame(status, start):
    def node(symbol_id, path, name, start_line, *, kind="function", exported=True, change="unchanged"):
        return {
            "id": symbol_id, "path": path, "name": name, "qualifiedName": name,
            "kind": kind, "language": "python", "startLine": start_line, "endLine": start_line + 1,
            "fingerprint": _CHANGED_DIGEST if change == "modified" else _DIGEST,
            "effects": [], "exported": exported, "change": change,
        }

    def anchor(symbol, fingerprint):
        return {key: symbol[key] for key in ("path", "startLine", "endLine")} | {
            "symbolId": symbol["id"], "sha256": fingerprint,
        }

    def link(source, target, kind="call"):
        return {"source": source["id"], "target": target["id"], "kind": kind,
                "path": source["path"], "line": source["startLine"], "change": "unchanged"}

    stale = status == "stale"
    ship = node("workflow.py#ship", "workflow.py", "ship", start, change="modified" if stale else "unchanged")
    module = node("workflow.py#<module>", "workflow.py", "<module>", 1, kind="module", exported=False)
    prepare = node("workflow.py#_prepare_label", "workflow.py", "_prepare_label", 8, exported=False)
    start_workflow = node("entry.py#start_workflow", "entry.py", "start_workflow", 2)
    reserve = node("quota.py#reserve", "quota.py", "reserve", 1)
    read_cache = node("quota.py#_read_cache", "quota.py", "_read_cache", 5, exported=False)
    unrelated = [node(f"unrelated{i}.py#helper", f"unrelated{i}.py", "helper", 1)
                 for i in range(50)]
    nodes = [module, start_workflow, ship, prepare, reserve, read_cache, *unrelated]
    files = [{"path": path, "fingerprint": _DIGEST, "change": "unchanged"}
             for path in sorted({item["path"] for item in nodes})]
    if stale:
        next(item for item in files if item["path"] == "workflow.py").update(
            fingerprint=_CHANGED_DIGEST, change="modified",
        )
    witness = anchor(ship | {"startLine": 1, "endLine": 2}, _DIGEST)
    return {
        "schema": "modot.atlas/1-draft", "scope": {
            "projectRoot": "/fixture", "baseRevision": _DIGEST,
            "headRevision": _CHANGED_DIGEST if stale else _DIGEST, "runId": "fixture-1",
        },
        "modules": [
            {"id": "dispatch", "name": "发货", "paths": ["workflow.py"], "change": "modified"},
            {"id": "quota", "name": "库存", "paths": ["quota.py"], "change": "unchanged"},
        ],
        "codeGraph": {
            "nodes": nodes,
            "edges": [link(module, ship), link(start_workflow, ship), link(ship, prepare),
                      link(ship, reserve), link(reserve, read_cache), link(ship, unrelated[-1], "import")],
            "unresolved": [],
            "blastRadius": [{"symbolId": start_workflow["id"], "distance": 1},
                            {"symbolId": module["id"], "distance": 1}],
            "orphanSymbols": [], "files": files,
        },
        "behaviorPlane": {
            "bindings": [{"id": "button", "target": "button.ship", "meaning": "发货按钮", "plannedLink": "ship()",
                          "evidenceRefs": [], "provenance": "ai_report"}],
            "steps": [{
                "id": "ship", "title": "登记发货", "location": "/dispatch", "status": status,
                "codeAnchors": [anchor(ship, _CHANGED_DIGEST if stale else _DIGEST)], "riskTags": [],
                "provenance": "ai_report",
                "receipt": {"id": "record-1", "evidenceRef": "check-1", "outcome": "passed",
                            "verifiedAnchors": [witness], "provenance": "run_receipt"},
            }],
            "entrypoints": [{"id": ship["id"], "name": "POST /dispatch", "kind": "http", "signature": "ship()",
                             "anchor": anchor(ship, _DIGEST), "provenance": "structure"}],
            "deliverables": [{"id": "notes", "path": "verification.txt", "kind": "file", "provenance": "structure"}],
        },
        "consistencyAlerts": [
            {"code": "stale_verification", "message": "发货逻辑已修改", "anchors": [anchor(ship, _CHANGED_DIGEST)]},
        ] if stale else [],
    }


def fixture_view():
    return {
        "runId": "fixture-1", "projectName": "发货图谱 <纯文本>", "activeId": "check",
        "timeline": [
            {"id": "check", "label": "首次验证", "document": fixture_frame("verified", 1)},
            {"id": "changed", "label": "代码修改", "document": fixture_frame("stale", 4)},
        ],
    }


class FixtureHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, requests, **kwargs):
        self.requests = requests
        super().__init__(*args, **kwargs)

    def log_message(self, *args):
        pass

    def respond(self, content_type, payload, status=200, *, allow_connection=True):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        connect = "'self'" if allow_connection else "'none'"
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; connect-src " + connect)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def send_value(self, value, status=200):
        self.respond("application/json; charset=utf-8", json.dumps(value, ensure_ascii=False).encode("utf-8"), status)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/embedded":
            html = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                    '<textarea id="draft">需要保留的草稿</textarea><div id="atlas-detail">宿主自己的节点</div>'
                    '<div id="host-a"></div><div id="host-b"></div>')
            self.respond("text/html; charset=utf-8", html.encode("utf-8"), allow_connection=False)
            return
        asset = _FILE_ASSETS.get(url.path)
        if asset:
            filename, content_type = asset
            self.respond(content_type, (_UI / filename).read_bytes())
            return
        if url.path not in {"/api/view", "/api/source"}:
            self.send_error(404)
            return
        params = parse_qs(url.query)
        allowed = self.headers.get("Authorization") == "Bearer " + _TOKEN
        self.requests.append((url.path, params, allowed))
        if not allowed or params.get("runId") != ["fixture-1"]:
            self.send_value({"error": "denied"}, 403)
            return
        if url.path == "/api/view":
            self.send_value(fixture_view())
            return
        if params.get("frame") != ["check"] or params.get("symbol") != ["workflow.py#ship"]:
            self.send_value({"error": "source_unavailable"}, 404)
            return
        self.send_value({"path": "workflow.py", "startLine": 1, "endLine": 2,
                         "text": "def ship():\n    return '<svg onload=fixture>'"})


class AtlasUITests(unittest.TestCase):
    def setUp(self):
        self.electron = os.environ.get("MODOT_ATLAS_ELECTRON") or os.environ.get("MODOT_ATLAS_NODE")
        if not self.electron or Path(self.electron).name.lower() not in {"electron", "electron.exe"}:
            self.skipTest("Configure trusted MODOT_ATLAS_ELECTRON for the actual hidden viewer check.")
        self.requests = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(FixtureHandler, requests=self.requests))
        serving = Thread(target=server.serve_forever, daemon=True)
        serving.start()
        self.addCleanup(serving.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.origin = f"http://127.0.0.1:{server.server_address[1]}"

    def run_electron(self, driver, *arguments):
        env = os.environ.copy()
        for name in ("ELECTRON_RUN_AS_NODE", "NODE_OPTIONS", "NODE_PATH"):
            env.pop(name, None)
        completed = subprocess.run(
            [self.electron, str(driver), *arguments],
            check=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=25, env=env,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        return completed.stdout

    def test_hidden_electron_follows_authorized_graph_and_timeline(self):
        url = f"{self.origin}/#token={_TOKEN}&run=fixture-1"
        with tempfile.TemporaryDirectory(prefix="atlas-offscreen-") as profile:
            output = self.run_electron(
                _UI / "electron-smoke.cjs", f"--atlas-url={url}", f"--atlas-profile={profile}",
            )
        self.assertIn("ATLAS_ELECTRON_SMOKE=PASS", output)
        self.assertIn(("/api/view", {"runId": ["fixture-1"]}, True), self.requests)
        self.assertIn(("/api/view", {"runId": ["fixture-1"]}, False), self.requests)
        self.assertTrue(any(path == "/api/source" and query["frame"] == ["check"] and allowed
                            for path, query, allowed in self.requests))
        self.assertTrue(any(path == "/api/source" and query["frame"] == ["changed"] and allowed
                            for path, query, allowed in self.requests))
        self.assertFalse(any("token" in query for _, query, _ in self.requests))

    def test_embedded_viewer_leaves_host_focus_and_discards_old_scope(self):
        with tempfile.TemporaryDirectory(prefix="atlas-embedded-") as directory:
            root = Path(directory)
            config = root / "fixture.json"
            config.write_text(json.dumps({
                "url": self.origin + "/embedded", "profile": str(root / "profile"), "view": fixture_view(),
            }), encoding="utf-8")
            output = self.run_electron(Path(__file__).with_name("atlas_embedded_smoke.cjs"), f"--atlas-config={config}")
        self.assertIn("ATLAS_EMBEDDED_SMOKE=PASS", output)
        self.assertEqual(self.requests, [])
