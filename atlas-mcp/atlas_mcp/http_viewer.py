"""Local read-only Atlas viewer and optional stateless MCP HTTP transport."""

from __future__ import annotations

import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
from threading import Lock, Thread
from urllib.parse import parse_qs, urlencode, urlsplit

from .protocol import COMPATIBLE_VERSIONS, decode_request

_DEFAULT_UI_ROOT = Path(__file__).resolve().parents[2] / "atlas-ui"
_STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/atlas.js": ("atlas.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}
_JSON = "application/json; charset=utf-8"
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'none'"
)
# Match Modot's local HTTP request framing. Atlas source limits are separate.
_MAX_REQUEST_BYTES = 32 * 1024 * 1024
_REQUEST_TIMEOUT_SECONDS = 15


def _accepts_streamable_http(values):
    accepted = set()
    for value in values:
        for item in value.split(","):
            media, *parameters = item.split(";")
            quality = 1.0
            for parameter in parameters:
                name, _, setting = parameter.partition("=")
                if name.strip().lower() == "q":
                    try:
                        quality = float(setting.strip())
                    except ValueError:
                        quality = 0.0
            if 0 < quality <= 1:
                accepted.add(media.strip().lower())
    return {"application/json", "text/event-stream"} <= accepted


class LocalServer:
    """Serve bundled static files and project-scoped callbacks over loopback."""

    def __init__(self, view_data, source_data, *, protocol=None, ui_root=_DEFAULT_UI_ROOT, port=0):
        self._view_data = view_data
        self._source_data = source_data
        self._protocol = protocol
        self._ui_root = Path(ui_root).resolve()
        self._port = port
        self._viewer_token = secrets.token_urlsafe(32)
        self._mcp_token = secrets.token_urlsafe(32) if protocol is not None else None
        self._httpd = None
        self._thread = None
        self._lock = Lock()

    @property
    def mcp_token(self):
        return self._mcp_token

    @property
    def mcp_url(self):
        return self._origin + "/mcp" if self._mcp_token is not None else None

    @property
    def _authority(self):
        if self._httpd is None:
            raise RuntimeError("Start the local Atlas server first.")
        port = self._httpd.server_port
        return "127.0.0.1" if port == 80 else f"127.0.0.1:{port}"

    @property
    def _origin(self):
        return "http://" + self._authority

    def start(self):
        with self._lock:
            if self._httpd is not None:
                return self
            server = ThreadingHTTPServer(("127.0.0.1", self._port), _Handler)
            server.atlas = self
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, name="atlas-http", daemon=True)
            self._httpd = server
            self._thread = thread
            try:
                thread.start()
            except BaseException:
                self._httpd = self._thread = None
                server.server_close()
                raise
            return self

    def close(self):
        with self._lock:
            if self._httpd is not None:
                self._httpd.shutdown()
                self._httpd.server_close()
                self._thread.join()
                self._httpd = self._thread = None

    def view_url(self, run_id):
        return self._origin + "/#" + urlencode({"token": self._viewer_token, "run": run_id})


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = _REQUEST_TIMEOUT_SECONDS

    def log_message(self, _format, *_args):
        pass

    def _send(self, status, data=b"", media=None, headers=()):
        self.close_connection = True
        self.send_response(status)
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        if media:
            self.send_header("Content-Type", media)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, status, payload, headers=()):
        raw = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode("utf-8")
        self._send(status, raw, _JSON, headers)

    def _error(self, status, message, headers=()):
        self._json(status, {"error": message}, headers)

    def _method_not_allowed(self, method):
        self._error(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed.", (("Allow", method),))

    def _authorized(self, secret):
        headers = self.headers.get_all("Authorization", [])
        if len(headers) != 1:
            return False
        scheme, _, supplied = headers[0].partition(" ")
        return scheme.lower() == "bearer" and hmac.compare_digest(supplied.encode("utf-8"), secret.encode("ascii"))

    def _handle(self):
        owner = self.server.atlas
        host = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        if host != [owner._authority] or (origins and origins != [owner._origin]):
            self._error(HTTPStatus.FORBIDDEN, "Host or Origin is not allowed.")
            return
        if self.path != self.requestline.split()[1] or not self.path.startswith("/"):
            self._error(HTTPStatus.BAD_REQUEST, "Invalid request target.")
            return
        try:
            path = urlsplit(self.path)
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "Invalid request target.")
            return
        if path.scheme or path.netloc or path.fragment:
            self._error(HTTPStatus.BAD_REQUEST, "Invalid request target.")
            return

        static = _STATIC.get(self.path)
        if static:
            if self.command != "GET":
                self._method_not_allowed("GET")
                return
            name, media = static
            asset = owner._ui_root / name
            try:
                if asset.is_symlink() or asset.resolve(strict=True) != asset or not asset.is_file():
                    raise FileNotFoundError
                data = asset.read_bytes()
            except (OSError, RuntimeError):
                self._error(HTTPStatus.NOT_FOUND, "Viewer asset not found.")
                return
            self._send(HTTPStatus.OK, data, media)
            return

        if path.path in {"/api/view", "/api/source"}:
            if not self._authorized(owner._viewer_token):
                self._error(HTTPStatus.UNAUTHORIZED, "Viewer bearer token required.", (("WWW-Authenticate", "Bearer"),))
                return
            if self.command != "GET":
                self._method_not_allowed("GET")
                return
            self._read_view(owner, path.path, path.query)
            return

        if self.path == "/mcp" and owner._protocol is not None:
            if not self._authorized(owner._mcp_token):
                self._error(HTTPStatus.UNAUTHORIZED, "MCP bearer token required.", (("WWW-Authenticate", "Bearer"),))
                return
            if self.command != "POST":
                self._method_not_allowed("POST")
                return
            self._post_mcp(owner._protocol)
            return

        self._error(HTTPStatus.NOT_FOUND, "Not found.")

    do_GET = do_HEAD = do_POST = do_DELETE = do_PUT = do_PATCH = do_OPTIONS = _handle

    def _read_view(self, owner, path, query):
        fields = ("runId",) if path == "/api/view" else ("runId", "frame", "symbol")
        try:
            params = parse_qs(query, keep_blank_values=True, strict_parsing=True, errors="strict")
            if set(params) != set(fields) or any(len(values) != 1 or not values[0] for values in params.values()):
                raise ValueError("Invalid viewer parameters")
            callback = owner._view_data if path == "/api/view" else owner._source_data
            payload = callback(*(params[field][0] for field in fields))
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "Invalid viewer request.")
            return
        except LookupError:
            self._error(HTTPStatus.NOT_FOUND, "Atlas item not found.")
            return
        except Exception:
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "Unable to read Atlas item.")
            return
        self._send_payload(payload)

    def _post_mcp(self, protocol):
        versions = self.headers.get_all("MCP-Protocol-Version", [])
        if versions and (len(versions) != 1 or versions[0] not in COMPATIBLE_VERSIONS):
            self._error(HTTPStatus.BAD_REQUEST, "Unsupported MCP protocol version.")
            return
        media = self.headers.get_all("Content-Type", [])
        if len(media) != 1 or media[0].partition(";")[0].strip().lower() != "application/json":
            self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Content-Type must be application/json.")
            return
        if not _accepts_streamable_http(self.headers.get_all("Accept", [])):
            self._error(HTTPStatus.NOT_ACCEPTABLE, "Accept must include application/json and text/event-stream.")
            return
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get_all("Transfer-Encoding", []) or len(lengths) != 1 or not (
            lengths[0].isascii() and lengths[0].isdigit()
        ):
            self._error(HTTPStatus.BAD_REQUEST, "Valid Content-Length required. Transfer-Encoding is unsupported.")
            return
        try:
            length = int(lengths[0])
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "Invalid Content-Length.")
            return
        if length > _MAX_REQUEST_BYTES:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request body exceeds 32 MiB.")
            return
        try:
            body = self.rfile.read(length)
        except (TimeoutError, OSError):
            self._error(HTTPStatus.REQUEST_TIMEOUT, "Request body read timed out.")
            return
        if len(body) != length:
            self._error(HTTPStatus.BAD_REQUEST, "Incomplete request body.")
            return
        try:
            message = decode_request(body)
        except (ValueError, RecursionError):
            self._error(HTTPStatus.BAD_REQUEST, "Invalid JSON body.")
            return
        if not isinstance(message, dict):
            self._error(HTTPStatus.BAD_REQUEST, "Single JSON-RPC object required.")
            return
        if message.get("jsonrpc") == "2.0" and "method" not in message and ("result" in message or "error" in message):
            self._error(HTTPStatus.BAD_REQUEST, "No client response is expected.")
            return
        try:
            payload = protocol.dispatch(message)
        except Exception:
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "MCP processing failed.")
            return
        if payload is None:
            self._send(HTTPStatus.ACCEPTED)
        else:
            self._send_payload(payload)

    def _send_payload(self, payload):
        try:
            self._json(HTTPStatus.OK, payload)
        except (TypeError, ValueError, RecursionError):
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "Invalid Atlas response.")
