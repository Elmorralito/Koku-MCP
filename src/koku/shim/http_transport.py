"""Local Streamable HTTP MCP transport (``127.0.0.1:<port>/mcp``, M2 §4.3).

Strictly binds to IPv4 loopback ``127.0.0.1`` only. Every request is checked for:

1. Loopback ``Host`` header (prevents DNS rebinding).
2. Loopback ``Origin`` header when present (prevents cross-origin browser calls).
3. ``Authorization: Bearer <agent_token>`` verified via an injected authenticator callback.

Zero storage/service/mining imports: safe for the shim boundary test.

Sensitivity handling: JSON-RPC tool bodies may carry user content and are never logged.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from koku.engine.errors import EngineError

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_MAX_BODY_BYTES = 2_000_000

Authenticator = Callable[[str], str | None]
Dispatcher = Callable[[str, str, Mapping[str, object]], Mapping[str, object]]


def is_loopback_host(host_header: str) -> bool:
    """Return True iff HTTP ``Host`` names a local loopback address."""
    raw = host_header.strip().lower()
    if not raw:
        return False
    if raw.startswith("["):
        host = raw.split("]", 1)[0].lstrip("[")
        return host in _LOOPBACK_HOSTS
    host = raw.split(":", 1)[0]
    return host in _LOOPBACK_HOSTS


def is_loopback_origin(origin_header: str | None) -> bool:
    """Return True when ``Origin`` is absent or points to a local ``http`` loopback origin."""
    if not origin_header:
        return True
    parsed = urlparse(origin_header.strip())
    if parsed.scheme != "http":
        return False
    return (parsed.hostname or "").lower() in _LOOPBACK_HOSTS


def _bearer_token(header_value: str | None) -> str:
    if not header_value:
        return ""
    parts = header_value.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()


class LoopbackMCPServer:
    """Threaded ``127.0.0.1`` Streamable HTTP MCP server for multi-agent local connections."""

    def __init__(
        self,
        *,
        authenticator: Authenticator,
        dispatcher: Dispatcher,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        if host != "127.0.0.1":
            raise EngineError("CTX-HTTP-LOOPBACK")
        self._authenticator = authenticator
        self._dispatcher = dispatcher
        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return  # Never log request lines or payloads.

            def _send_json(self, status: int, body: Mapping[str, object]) -> None:
                data = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                self.close_connection = True

            def _check_headers(self) -> str | None:
                if not is_loopback_host(self.headers.get("Host", "")):
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "CTX-HTTP-HOST"})
                    return None
                if not is_loopback_origin(self.headers.get("Origin")):
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "CTX-HTTP-ORIGIN"})
                    return None
                token = _bearer_token(self.headers.get("Authorization"))
                agent_id = server_ref._authenticator(token)
                if not agent_id:
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "CTX-HTTP-AUTH"})
                    return None
                return agent_id

            def do_GET(self) -> None:
                if self._check_headers() is None:
                    return
                if self.path == "/health":
                    self._send_json(HTTPStatus.OK, {"status": "ok"})
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

            def _read_rpc(self) -> tuple[bool, object, str, dict[str, object]] | None:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "bad_length"})
                    return None
                if length <= 0 or length > _MAX_BODY_BYTES:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "bad_body_size"})
                    return None
                try:
                    req = json.loads(self.rfile.read(length).decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                    return None
                if not isinstance(req, dict):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_rpc"})
                    return None
                method = req.get("method")
                raw_params = req.get("params")
                params = {} if raw_params is None else raw_params
                if not isinstance(method, str) or not isinstance(params, dict):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_rpc"})
                    return None
                has_id = "id" in req
                return has_id, req.get("id"), method, params

            def do_POST(self) -> None:
                agent_id = self._check_headers()
                if agent_id is None:
                    return
                if self.path != "/mcp":
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                    return
                parsed = self._read_rpc()
                if parsed is None:
                    return
                has_id, req_id, method, params = parsed
                if not has_id:
                    if not method.startswith("notifications/"):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_rpc"})
                        return
                    # JSON-RPC 2.0 notification (e.g. notifications/initialized): no response body.
                    self.send_response(HTTPStatus.ACCEPTED)
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    return
                try:
                    result = server_ref._dispatcher(agent_id, method, params)
                except EngineError as exc:
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32000, "message": exc.code},
                        },
                    )
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {"jsonrpc": "2.0", "id": req_id, "result": result},
                )

        self._httpd = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="koku-http-mcp", daemon=True
        )

    @property
    def port(self) -> int:
        """Bound local loopback TCP port."""
        return int(self._httpd.server_address[1])

    @property
    def url(self) -> str:
        """Full loopback MCP endpoint URL."""
        return f"http://127.0.0.1:{self.port}/mcp"

    def start(self) -> None:
        """Start serving loopback requests in a daemon thread."""
        self._thread.start()

    def close(self) -> None:
        """Shut down the loopback HTTP server cleanly."""
        if self._thread.is_alive():
            self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread.is_alive():
            self._thread.join(timeout=2)
