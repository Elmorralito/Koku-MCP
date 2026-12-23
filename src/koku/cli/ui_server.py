"""Hardened local loopback Control Plane UI server (``127.0.0.1`` only, strict CSP)."""

from __future__ import annotations

import hmac
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from koku import brand
from koku.memory.teaching_v2 import QuickLearnEntry, build_quick_learn_entry

UI_DIST_DIR = Path(__file__).resolve().parent.parent / "ui_dist"

STRICT_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

_MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}

_UI_ROUTES = frozenset({"/", "/projects", "/graph", "/inbox", "/connections"})


class ControlPlaneServer(ThreadingHTTPServer):
    """Loopback-only HTTP server holding single-use launch key and active session token."""

    def __init__(self, port: int = 0) -> None:
        self.launch_key = secrets.token_urlsafe(24)
        self._launch_lock = threading.Lock()
        self._launch_consumed = False
        self.session_token = secrets.token_urlsafe(32)
        self.learned_entries: list[QuickLearnEntry] = []
        super().__init__(("127.0.0.1", port), _ControlPlaneHandler)

    def consume_launch_key(self, candidate: str) -> bool:
        """Verify and consume the single-use launch key (returns True once)."""
        if not candidate:
            return False
        with self._launch_lock:
            if self._launch_consumed or not hmac.compare_digest(candidate, self.launch_key):
                return False
            self._launch_consumed = True
            return True

    @property
    def port(self) -> int:
        """Bound local TCP port."""
        return int(self.server_address[1])

    def url_of(self, route: str = "/") -> str:
        """Return the authenticated launch URL carrying the single-use ``#t=`` fragment."""
        return f"http://127.0.0.1:{self.port}{route}#t={self.launch_key}"


class _ControlPlaneHandler(BaseHTTPRequestHandler):
    server: ControlPlaneServer

    def log_message(self, format: str, *args: object) -> None:
        return

    def _guard_request(self) -> bool:
        port = self.server.port
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            self._send_json(403, {"error": "invalid_host"})
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin and origin not in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}:
            self._send_json(404, {"error": "invalid_origin"})
            return False
        return True

    def _authorized(self) -> bool:
        candidate = self.headers.get(brand.TOKEN_HEADER, "")
        return bool(candidate) and hmac.compare_digest(candidate, self.server.session_token)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", STRICT_CSP)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

    def do_OPTIONS(self) -> None:
        self._send_json(403, {"error": "cors_forbidden"})

    def do_GET(self) -> None:
        if not self._guard_request():
            return
        path = self.path.split("?", 1)[0]
        if path in _UI_ROUTES:
            self._send(200, (UI_DIST_DIR / "index.html").read_bytes(), _MIME[".html"])
            return
        if path in {"/app.js", "/app.css"}:
            asset = UI_DIST_DIR / path.lstrip("/")
            self._send(200, asset.read_bytes(), _MIME[asset.suffix])
            return
        if not self._authorized():
            self._send_json(404, {"error": "not_found"})
            return
        self._dispatch_api_get(path)

    def _dispatch_api_get(self, path: str) -> None:
        if path == "/api/projects":
            self._send_json(200, {"projects": []})
        elif path == "/api/inbox":
            self._send_json(200, {"items": []})
        elif path == "/api/metrics/tokens":
            self._send_json(
                200,
                {
                    "tokens_delivered": 0,
                    "dedup_saved": 0,
                    "cutoff_saved": 0,
                    "est_source_avoided": 0,
                },
            )
        else:
            self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        if not self._guard_request():
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(400, {"error": "invalid_content_length"})
            return
        if length < 0 or length > 65536:
            self._send_json(400, {"error": "invalid_content_length"})
            return
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            self._send_json(400, {"error": "invalid_json"})
            return

        path = self.path.split("?", 1)[0]
        if path == "/api/session":
            key = str(body.get("launch_key", ""))
            if not self.server.consume_launch_key(key):
                self._send_json(404, {"error": "invalid_launch_key"})
            else:
                self._send_json(200, {"session_token": self.server.session_token})
            return
        if not self._authorized():
            self._send_json(404, {"error": "not_found"})
            return
        self._dispatch_api_post(path, body)

    def _dispatch_api_post(self, path: str, body: dict[str, Any]) -> None:
        if path != "/api/learn":
            self._send_json(404, {"error": "not_found"})
            return
        try:
            entry = build_quick_learn_entry(
                str(body.get("summary", "")),
                detail=str(body.get("detail", "")),
            )
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self.server.learned_entries.append(entry)
        self._send_json(200, {"stored": True, "count": len(self.server.learned_entries)})
