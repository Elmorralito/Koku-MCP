"""``koku teach --ui`` and ``koku explore``: two pages on one loopback-only server.

The teaching page (ADR-069 D7) and the knowledge graph explorer (ADR-071) share this server and
every defence below. The server runs in the CLI process, not in the engine (which keeps only its
Unix socket), and
talks to the engine through the same :class:`Client` the CLI uses. It exists while the command
runs and stops after :data:`IDLE_SECONDS` without a request, on ``/api/quit`` or on Ctrl-C.

Defences (docs/v2/09-teaching-loop.md §9):

- Bound to ``127.0.0.1`` on a random port; standard library only; no third-party code on the page.
- A per-launch key from :mod:`secrets`, handed to the browser in the URL *fragment* (never sent
  to a server). It is **single use**: the page trades it once at ``/api/session`` for a session
  key the server keeps in memory, and the launch key is dead from then on. A browser records the
  launch URL in its history before the page can remove it, so only a used key ever reaches
  disk (audit 2026-11-17). The session key travels as the ``X-Koku-Token`` header on every
  other ``/api`` call; the page keeps it in memory and in this tab's ``sessionStorage``, so the
  two pages share it without a key in any URL. A custom header also makes any cross-origin call
  need a CORS preflight, which this server never grants.
- ``Host`` must be the loopback address and port (DNS rebinding); ``Origin``, when sent, must be
  the page's own; ``POST`` bodies must be JSON and at most 64 KiB.
- ``Content-Security-Policy`` allows only this server's own script and style, no inline code,
  no frames, no forms, no images; ``no-store`` caching; no referrer.
- The page renders stored text with ``textContent`` only, never as HTML.
- Every write goes through ``teach.preview`` then ``teach.apply`` with the preview's ``base``
  and ``actor = "ui"``; the engine refuses ``forget`` from the UI. The explorer's own routes
  (``/api/graph/*``, ``/api/recall/explain``) are reads.

Sensitivity handling: serves redacted node text to the local browser of the person who started
it; requests are not logged.
"""

from __future__ import annotations

import hmac
import json
import secrets
import shutil
import sys
import threading
import time
import webbrowser
from collections.abc import Callable, Mapping
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from koku.cli.agent_demo import MAX_SUBJECT, play
from koku.cli.agent_inventory import agent_tools
from koku.cli.demo_page import DEMO_CSS, DEMO_JS
from koku.cli.explore_page import EXPLORE_CSS, EXPLORE_HTML, EXPLORE_JS
from koku.cli.teach_page import APP_CSS, APP_JS, PAGE_HTML
from koku.engine.client import Client
from koku.engine.errors import EngineError

HOST = "127.0.0.1"
IDLE_SECONDS = 15 * 60
MAX_BODY = 64 * 1024
POLL_SECONDS = 20.0
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
_STATIC = {
    "/": ("text/html; charset=utf-8", PAGE_HTML),
    "/app.js": ("text/javascript; charset=utf-8", APP_JS),
    "/app.css": ("text/css; charset=utf-8", APP_CSS),
    "/explore": ("text/html; charset=utf-8", EXPLORE_HTML),
    "/explore.js": ("text/javascript; charset=utf-8", EXPLORE_JS),
    "/explore.css": ("text/css; charset=utf-8", EXPLORE_CSS),
    "/demo.css": ("text/css; charset=utf-8", DEMO_CSS),
    "/demo.js": ("text/javascript; charset=utf-8", DEMO_JS),
}
#: The agent CLIs that may run a model for a remote pass (ADR-066). They are never connectors.
_MODEL_CLIS = (
    ("claude", "Claude Code"),
    ("cursor-agent", "Cursor"),
    ("copilot", "GitHub Copilot"),
    ("gemini", "Gemini CLI"),
)
#: The longest query text ``/api/recall/explain`` accepts (the engine clips at 2,000).
MAX_QUERY = 2000
#: Connections served at once; more are closed at once (a local flood cannot pile up threads).
MAX_CONNECTIONS = 32


def _model_clis() -> dict[str, object]:
    """Which agent CLIs are on this machine. Only looks the program up; it calls none."""
    return {
        "clis": [
            {"command": cmd, "name": name, "installed": shutil.which(cmd) is not None}
            for cmd, name in _MODEL_CLIS
        ]
    }


class TeachServer(ThreadingHTTPServer):
    """One launch: the token, the client, the environment and the idle clock."""

    daemon_threads = True

    def __init__(self, client: Client, env_id: str, port: int = 0) -> None:
        super().__init__((HOST, port), _Handler)
        self.client = client
        self.env_id = env_id
        #: The launch key, in the URL the person opens; good for one ``/api/session`` only.
        self.token = secrets.token_urlsafe(32)
        self._unused = {self.token}
        self._sessions: set[str] = set()
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.last_seen = time.monotonic()
        self.stopping = threading.Event()

    def open_session(self, launch_key: str) -> str | None:
        """Trade an unused launch key for a session key; ``None`` when it is unknown or used."""
        with self._lock:
            match = next(
                (k for k in self._unused if hmac.compare_digest(k.encode(), launch_key.encode())),
                None,
            )
            if match is None:
                return None
            self._unused.discard(match)
            session = secrets.token_urlsafe(32)
            self._sessions.add(session)
            return session

    def has_session(self, key: str) -> bool:
        """Whether ``key`` is a live session key (constant-time against each)."""
        with self._lock:
            found = False
            for session in self._sessions:
                found |= hmac.compare_digest(session.encode(), key.encode())
            return found

    def process_request(self, request: Any, client_address: Any) -> None:  # noqa: ANN401
        """Serve at most :data:`MAX_CONNECTIONS` connections at once; close the rest."""
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def handle_error(self, request: Any, client_address: Any) -> None:  # noqa: ANN401
        """A dropped or broken connection is not reported: requests are never logged."""

    def process_request_thread(self, request: Any, client_address: Any) -> None:  # noqa: ANN401
        """One connection on its own thread; its slot is freed when it ends."""
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    @property
    def port(self) -> int:
        """The port the server is bound to."""
        return int(self.server_address[1])

    @property
    def url(self) -> str:
        """The teaching page's address; the token rides in the fragment."""
        return self.url_of("/")

    def url_of(self, page: str) -> str:
        """The address of ``page`` (``/`` or ``/explore``) with the token in the fragment."""
        return f"http://{HOST}:{self.port}{page}#t={self.token}"

    def allowed_hosts(self) -> set[str]:
        """``Host`` values this server answers (DNS-rebinding defence)."""
        return {f"{HOST}:{self.port}", f"localhost:{self.port}"}


class _Handler(BaseHTTPRequestHandler):
    server: TeachServer
    server_version = "koku"
    sys_version = ""
    #: A slow or idle client is dropped (the long poll answers within ``POLL_SECONDS``).
    timeout = POLL_SECONDS + 10

    def log_message(self, format: str, *args: object) -> None:
        """Requests are never logged."""

    # -- routing --------------------------------------------------------------------------------

    def do_GET(self) -> None:
        if not self._host_ok():
            return
        path = urlsplit(self.path).path
        if path in _STATIC:  # no key needed, so it does not keep the server alive either
            kind, body = _STATIC[path]
            self._send(HTTPStatus.OK, body.encode("utf-8"), kind)
            return
        if not path.startswith("/api/") or not self._api_ok():
            self._fail(HTTPStatus.NOT_FOUND, "not_found")
            return
        if path == "/api/model-clis":
            self._send(HTTPStatus.OK, json.dumps(_model_clis()).encode("utf-8"), "application/json")
            return
        if path == "/api/agent-tools":
            # Names and status from the agent CLIs. No model call, no address, no command.
            self._send(HTTPStatus.OK, json.dumps(agent_tools()).encode("utf-8"), "application/json")
            return
        query = {k: v[-1] for k, v in parse_qs(urlsplit(self.path).query).items()}
        routes: dict[str, Callable[[], Mapping[str, object]]] = {
            "/api/candidates": lambda: self.server.client.teach_candidates(
                self.server.env_id, _int(query.get("limit"), 5), []
            ),
            "/api/explain": lambda: self.server.client.teach_explain(
                self.server.env_id, query.get("id", "")
            ),
            "/api/log": lambda: self.server.client.teach_log(
                self.server.env_id, query.get("id", ""), _int(query.get("limit"), 50)
            ),
            "/api/events": lambda: self.server.client.events_poll(
                _int(query.get("after"), 0),
                0.0 if query.get("now") == "1" else POLL_SECONDS,  # now=1: where the feed is
                self.server.env_id,
            ),
            "/api/graph/view": lambda: self.server.client.graph_view(
                self.server.env_id,
                query.get("projection", "overview"),
                query.get("key", ""),
                _filters(query.get("f")),
                _int(query.get("limit"), 300),
                _int(query.get("offset"), 0),
            ),
            "/api/graph/timeline": lambda: self.server.client.graph_timeline(
                self.server.env_id,
                _filters(query.get("f")),
                query.get("bucket", "week"),
                _int(query.get("limit"), 300),
            ),
            "/api/graph/neighbors": lambda: self.server.client.graph_neighbors(
                self.server.env_id,
                query.get("id", ""),
                _filters(query.get("f")),
                _int(query.get("limit"), 300),
            ),
            "/api/graph/node": lambda: self.server.client.graph_node(
                self.server.env_id, query.get("id", "")
            ),
        }
        self._answer(routes.get(path))

    def do_POST(self) -> None:  # noqa: PLR0911
        if not self._host_ok():
            return
        path = urlsplit(self.path).path
        if path == "/api/session":
            self._open_session()
            return
        if not path.startswith("/api/") or not self._api_ok():
            self._fail(HTTPStatus.NOT_FOUND, "not_found")
            return
        body = self._json_body()
        if body is None:
            return
        draft = body.get("draft")
        if path == "/api/quit":
            self.server.stopping.set()
            self._send(HTTPStatus.OK, b"{}", "application/json")
            return
        if path == "/api/demo":
            # Read-only: one agent turn against the live graph. Nothing is stored.
            scenario = body.get("scenario")
            subject = body.get("subject", "")
            if (
                not isinstance(scenario, str)
                or not isinstance(subject, str)
                or len(subject) > MAX_SUBJECT
            ):
                self._fail(HTTPStatus.BAD_REQUEST, "CTX-QRY-002")
                return
            self._answer(lambda: play(self.server.client, self.server.env_id, scenario, subject))
            return
        if path == "/api/recall/explain":
            # A POST so the question never sits in a URL (history, a proxy, a log).
            text = body.get("query")
            budget = body.get("budget", 1200)
            if (
                not isinstance(text, str)
                or len(text) > MAX_QUERY
                or isinstance(budget, bool)
                or not isinstance(budget, int)
            ):
                self._fail(HTTPStatus.BAD_REQUEST, "CTX-QRY-002")
                return
            self._answer(
                lambda: self.server.client.memory_explain(self.server.env_id, text, budget)
            )
            return
        if path == "/api/mine":
            focus = body.get("text")
            sources = body.get("sources")
            if (
                not isinstance(focus, str)
                or len(focus) > 280
                or not isinstance(sources, list)
                or not all(isinstance(item, str) for item in sources)
            ):
                self._fail(HTTPStatus.BAD_REQUEST, "CTX-QRY-002")
                return
            self._answer(lambda: self.server.client.teach_mine(self.server.env_id, focus, sources))
            return
        if not isinstance(draft, dict):
            self._fail(HTTPStatus.BAD_REQUEST, "CTX-QRY-002")
            return
        routes: dict[str, Callable[[], Mapping[str, object]]] = {
            "/api/preview": lambda: self.server.client.teach_preview(self.server.env_id, draft),
            "/api/apply": lambda: self.server.client.teach_apply(self.server.env_id, draft, "ui"),
        }
        self._answer(routes.get(path))

    def do_OPTIONS(self) -> None:  # a CORS preflight is never granted
        self._fail(HTTPStatus.FORBIDDEN, "forbidden")

    # -- checks ---------------------------------------------------------------------------------

    def _host_ok(self) -> bool:
        if self.headers.get("Host", "") not in self.server.allowed_hosts():
            self._fail(HTTPStatus.FORBIDDEN, "forbidden")  # DNS rebinding or a stray client
            return False
        return True

    def _api_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is not None and origin not in {
            f"http://{h}" for h in self.server.allowed_hosts()
        }:
            return False
        if not self.server.has_session(self.headers.get("X-Koku-Token", "")):
            return False
        self.server.last_seen = time.monotonic()  # only the page with a key keeps it alive
        return True

    def _open_session(self) -> None:
        """``POST /api/session``: the launch key, once, for a session key."""
        origin = self.headers.get("Origin")
        if origin is not None and origin not in {
            f"http://{h}" for h in self.server.allowed_hosts()
        }:
            self._fail(HTTPStatus.NOT_FOUND, "not_found")
            return
        session = self.server.open_session(self.headers.get("X-Koku-Token", ""))
        if session is None:
            self._fail(HTTPStatus.NOT_FOUND, "not_found")
            return
        self.server.last_seen = time.monotonic()
        self._send(HTTPStatus.OK, json.dumps({"key": session}).encode(), "application/json")

    def _json_body(self) -> dict[str, object] | None:
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            self._fail(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "json_only")
            return None
        length = _int(self.headers.get("Content-Length"), -1)
        if length < 0 or length > MAX_BODY:
            self._fail(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "too_large")
            return None
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            self._fail(HTTPStatus.BAD_REQUEST, "CTX-QRY-002")
            return None
        return body

    # -- answers --------------------------------------------------------------------------------

    def _answer(self, call: Callable[[], Mapping[str, object]] | None) -> None:
        if call is None:
            self._fail(HTTPStatus.NOT_FOUND, "not_found")
            return
        try:
            body = dict(call())
        except EngineError as exc:
            self._fail(HTTPStatus.BAD_REQUEST, exc.code)
            return
        except Exception:
            self._fail(HTTPStatus.INTERNAL_SERVER_ERROR, "internal")
            return
        self._send(HTTPStatus.OK, json.dumps(body, default=str).encode("utf-8"), "application/json")

    def _fail(self, status: HTTPStatus, code: str) -> None:
        self._send(status, json.dumps({"error": code}).encode("utf-8"), "application/json")

    def _send(self, status: HTTPStatus, body: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        self.wfile.write(body)


def _filters(value: str | None) -> dict[str, object]:
    """The explorer's filters, sent as JSON in the ``f`` query parameter (no user content)."""
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except ValueError:
        raise EngineError("CTX-QRY-002") from None
    if not isinstance(parsed, dict):
        raise EngineError("CTX-QRY-002")
    return {str(k): v for k, v in parsed.items()}


def _int(value: object, default: int) -> int:
    try:
        return int(str(value)) if value is not None else default
    except ValueError:
        return default


def start(client: Client, env_id: str, port: int = 0) -> tuple[TeachServer, threading.Thread]:
    """Start the server on a background thread (tests and :func:`serve`)."""
    server = TeachServer(client, env_id, port)
    thread = threading.Thread(target=server.serve_forever, name="koku-teach-ui", daemon=True)
    thread.start()
    return server, thread


def serve(
    client: Client,
    env_id: str,
    *,
    open_browser: bool = True,
    idle: float = IDLE_SECONDS,
    page: str = "/",
    name: str = "teach",
) -> int:
    """Run until idle, ``/api/quit`` or Ctrl-C. Prints the address; opens ``page``."""
    server, thread = start(client, env_id)
    # Warm the agent inventory now: the first form open then needs no wait for the CLIs.
    threading.Thread(target=agent_tools, name="koku-agent-tools", daemon=True).start()
    url = server.url_of(page)
    # The key is printed only when no browser is opened: an agent reading this terminal's
    # output should not learn it (ADR-069 "Residual risk").
    if open_browser and webbrowser.open(url):
        sys.stdout.write(f"koku {name}: opened in your browser (127.0.0.1:{server.port}).")
    else:
        sys.stdout.write(
            f"koku {name}: open {url}\n"
            "  (local only; the link holds a one-time key — do not share it)."
        )
    sys.stdout.write(" Ctrl-C to stop.\n")
    sys.stdout.flush()
    try:
        while not server.stopping.wait(1.0):
            if time.monotonic() - server.last_seen > idle:
                sys.stdout.write(f"koku {name}: stopped after being idle\n")
                break
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    return 0
