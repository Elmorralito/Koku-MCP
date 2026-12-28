"""Intelligent Workspace Flight Deck loopback server (M4 §6.2 & §6.3).

Hardened local-only HTTP server (``127.0.0.1``) serving the Flight Deck SPA and JSON API:

- Strictly binds ``127.0.0.1`` on an ephemeral or configured local port.
- ``Host`` allowlist accepts only ``127.0.0.1:<port>`` and ``localhost:<port>`` (DNS rebinding).
- Strict ``Origin`` validation and ``OPTIONS -> 403`` (zero CORS).
- Single-use launch key traded once via ``POST /api/session`` for an in-memory ``X-Hive-Token``
  verified with :func:`hmac.compare_digest`.
- Strict CSP (``default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self';``
  ``img-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'``) and
  ``Cache-Control: no-store``.

Sensitivity handling: serves redacted summaries to the local browser only; never logs payloads,
never exposes raw bearer tokens, and never shows withheld/sealed node text.
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
from collections.abc import Mapping
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from koku.contracts.teaching import fill
from koku.engine.errors import EngineError
from koku.engine.service import Engine

HOST = "127.0.0.1"
MAX_BODY = 64 * 1024
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
_UI_DIST = Path(__file__).resolve().parents[1] / "ui_dist"
_SPA_PREFIXES = ("/", "/workspaces", "/projects", "/memory", "/graph", "/inbox", "/connections")


def _load_asset(name: str) -> bytes:
    path = _UI_DIST / name
    return path.read_bytes() if path.is_file() else b""


class FlightDeckServer(ThreadingHTTPServer):
    """Loopback Control Plane HTTP server backed by one local :class:`Engine`."""

    daemon_threads = True

    def __init__(self, engine: Engine, port: int = 0) -> None:
        self.engine = engine
        self.launch_key = secrets.token_urlsafe(32)
        self.session_token = secrets.token_urlsafe(32)
        self._key_used = False
        self._key_lock = threading.Lock()
        super().__init__((HOST, port), _FlightDeckHandler)
        self._thread = threading.Thread(
            target=self.serve_forever, name="koku-flight-deck", daemon=True
        )

    @property
    def port(self) -> int:
        """Bound local loopback TCP port."""
        return int(self.server_address[1])

    @property
    def launch_url(self) -> str:
        """Local URL carrying the single-use launch key in the URL fragment."""
        return f"http://{HOST}:{self.port}/#t={self.launch_key}"

    def reissue_launch_url(self) -> str:
        """Mint a fresh single-use launch key for another ``koku deck`` invocation."""
        with self._key_lock:
            self.launch_key = secrets.token_urlsafe(32)
            self._key_used = False
            key = self.launch_key
        return f"http://{HOST}:{self.port}/#t={key}"

    def allowed_hosts(self) -> frozenset[str]:
        """Exact loopback ``Host`` values accepted by this server instance."""
        return frozenset({f"127.0.0.1:{self.port}", f"localhost:{self.port}"})

    def allowed_origins(self) -> frozenset[str]:
        """Exact loopback ``Origin`` values accepted by this server instance."""
        return frozenset({f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"})

    def exchange_launch_key(self, candidate: str) -> str | None:
        """Consume the single-use launch key once and return the session token, else ``None``."""
        with self._key_lock:
            if self._key_used or not candidate:
                return None
            if not hmac.compare_digest(candidate, self.launch_key):
                return None
            self._key_used = True
            return self.session_token

    def verify_session(self, token: str) -> bool:
        """Verify ``X-Hive-Token`` in constant time."""
        return bool(token) and hmac.compare_digest(token, self.session_token)

    def start(self) -> None:
        """Start serving loopback requests in a daemon thread."""
        self._thread.start()

    def close(self) -> None:
        """Shut down cleanly without hanging if never started."""
        if self._thread.is_alive():
            self.shutdown()
        self.server_close()
        if self._thread.is_alive():
            self._thread.join(timeout=2)


class _FlightDeckHandler(BaseHTTPRequestHandler):
    server: FlightDeckServer

    def log_message(self, format: str, *args: object) -> None:
        return  # Never log request paths or payloads.

    def _send_bytes(self, status: int, content_type: str, data: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def _send_json(self, status: int, body: Mapping[str, object]) -> None:
        self._send_bytes(status, "application/json", json.dumps(body).encode("utf-8"))

    def _check_origin_and_host(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in self.server.allowed_hosts():
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "CTX-UI-HOST"})
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin and origin not in self.server.allowed_origins():
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "CTX-UI-ORIGIN"})
            return False
        return True

    def _check_auth(self) -> bool:
        token = (self.headers.get("X-Hive-Token") or "").strip()
        if not self.server.verify_session(token):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "CTX-UI-AUTH"})
            return False
        return True

    def _read_json_body(self) -> dict[str, object] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "bad_length"})
            return None
        if length < 0 or length > MAX_BODY:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "body_too_large"})
            return None
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
            return None
        if not isinstance(parsed, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_body"})
            return None
        return parsed

    def do_OPTIONS(self) -> None:
        self._send_json(HTTPStatus.FORBIDDEN, {"error": "cors_disabled"})

    def _serve_static(self, route: str) -> bool:
        if route == "/app.js":
            self._send_bytes(HTTPStatus.OK, "text/javascript; charset=utf-8", _load_asset("app.js"))
            return True
        if route == "/app.css":
            self._send_bytes(HTTPStatus.OK, "text/css; charset=utf-8", _load_asset("app.css"))
            return True
        if not route.startswith("/api/"):
            if route == "/" or any(route.startswith(p) for p in _SPA_PREFIXES[1:]):
                self._send_bytes(
                    HTTPStatus.OK, "text/html; charset=utf-8", _load_asset("index.html")
                )
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return True
        return False

    def do_GET(self) -> None:
        if not self._check_origin_and_host():
            return
        parsed = urlsplit(self.path)
        if self._serve_static(parsed.path) or not self._check_auth():
            return
        query = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}
        try:
            payload = _dispatch_get(self.server.engine, parsed.path, query)
        except EngineError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": exc.code})
            return
        except (KeyError, TypeError, ValueError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_params"})
            return
        status = HTTPStatus.OK if payload is not None else HTTPStatus.NOT_FOUND
        self._send_json(status, payload if payload is not None else {"error": "not_found"})

    def do_POST(self) -> None:
        if not self._check_origin_and_host():
            return
        route = urlsplit(self.path).path
        body = self._read_json_body()
        if body is None:
            return
        if route == "/api/session":
            token = self.server.exchange_launch_key(str(body.get("key", "")))
            if token is None:
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "CTX-UI-LAUNCH"})
            else:
                self._send_json(HTTPStatus.OK, {"token": token})
            return
        if not self._check_auth():
            return
        try:
            payload = _dispatch_post(self.server.engine, route, body)
        except EngineError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": exc.code})
            return
        except (KeyError, TypeError, ValueError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_params"})
            return
        status = HTTPStatus.OK if payload is not None else HTTPStatus.NOT_FOUND
        self._send_json(status, payload if payload is not None else {"error": "not_found"})

    def do_DELETE(self) -> None:
        if not self._check_origin_and_host():
            return
        if not self._check_auth():
            return
        route = urlsplit(self.path).path
        if route.startswith("/api/authz/grants/"):
            grant_id = route.removeprefix("/api/authz/grants/").strip("/")
            revoked = self.server.engine.services.authz.revoke_grant(grant_id)
            self._send_json(HTTPStatus.OK, {"grant_id": grant_id, "revoked": revoked})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})


# -- API route dispatchers -------------------------------------------------------------------


def _dispatch_get(  # noqa: PLR0911, PLR0912
    eng: Engine, route: str, query: Mapping[str, str]
) -> Mapping[str, object] | None:
    parts = [p for p in route.strip("/").split("/") if p]
    if parts == ["api", "environments"]:
        return _api_list_environments(eng)
    if len(parts) == 4 and parts[:2] == ["api", "env"] and parts[3] == "recall":
        q = query.get("q", "").strip()
        budget = min(max(int(query.get("budget", "1200")), 100), 8000)
        return eng.memory_recall(parts[2], q, budget, "", "", [], []) if q else {"nodes": []}
    if len(parts) == 4 and parts[:2] == ["api", "env"] and parts[3] == "pointers":
        return eng.memory_pointers(
            parts[2], query.get("kind", ""), query.get("topic", ""), 4000, False
        )
    if len(parts) == 5 and parts[:2] == ["api", "env"] and parts[3:] == ["teach", "candidates"]:
        limit = min(max(int(query.get("limit", "20")), 1), 100)
        return eng.teach_candidates(parts[2], limit)
    if len(parts) == 4 and parts[:2] == ["api", "env"] and parts[3] == "graph":
        limit = min(max(int(query.get("limit", "120")), 10), 300)
        return eng.graph_view(
            parts[2],
            projection=query.get("projection", "overview"),
            key=query.get("key", ""),
            limit=limit,
        )
    if parts == ["api", "workspaces"]:
        return _api_list_workspaces(eng)
    if len(parts) == 4 and parts[:2] == ["api", "workspaces"] and parts[3] == "cockpit":
        return _api_workspace_cockpit(eng, parts[2])
    if len(parts) == 4 and parts[:2] == ["api", "workspaces"] and parts[3] == "cross-deps":
        return _api_workspace_cross_deps(eng, parts[2])
    if parts == ["api", "projects"]:
        return _api_list_projects(eng)
    if len(parts) == 4 and parts[:2] == ["api", "orch"] and parts[3] == "board":
        return eng.services.orchestration.board(parts[2], view="status")
    if len(parts) == 3 and parts[:2] == ["api", "graph"]:
        return _api_graph(eng, parts[2], query.get("project_id", ""))
    if parts == ["api", "inbox"]:
        return _api_inbox(eng, query.get("project_id", ""))
    if parts == ["api", "agents"]:
        return _api_agents(eng)
    if parts == ["api", "authz", "grants"]:
        return _api_grants(eng)
    if parts == ["api", "connectors"]:
        return {"connectors": eng.services.plugins.list_connectors()}
    if parts == ["api", "metrics", "tokens"]:
        return _api_token_metrics(eng, query.get("vault_id"))
    if parts == ["api", "events"]:
        after = int(query.get("after", "0"))
        timeout = min(max(float(query.get("timeout", "0")), 0.0), 5.0)
        return eng.services.events.poll(after_seq=after, timeout_s=timeout)
    return None


def _dispatch_post(  # noqa: PLR0911
    eng: Engine, route: str, body: Mapping[str, object]
) -> Mapping[str, object] | None:
    parts = [p for p in route.strip("/").split("/") if p]
    if len(parts) == 5 and parts[:2] == ["api", "env"] and parts[3:] == ["teach", "apply"]:
        return _api_env_teach_apply(eng, parts[2], body)
    if len(parts) == 4 and parts[:2] == ["api", "workspaces"] and parts[3] == "activate":
        return eng.services.authz.activate_workspace(parts[2])
    if parts == ["api", "orch", "steps"]:
        return eng.services.orchestration.create_step(
            str(body["project_id"]),
            work_item_id=str(body["work_item_id"]),
            seq_order=int(body.get("seq_order", 1)),  # type: ignore[call-overload]
            title=str(body["title"]),
            instructions=str(body.get("instructions", "")),
        )
    if len(parts) == 5 and parts[:3] == ["api", "orch", "steps"] and parts[4] == "transition":
        return eng.services.orchestration.update_step(
            str(body["project_id"]),
            step_id=parts[3],
            agent_id=str(body.get("agent_id", "ui")),
            outcome=str(body["outcome"]),
            summary=str(body.get("summary", "")),
        )
    if len(parts) == 5 and parts[:3] == ["api", "orch", "leases"] and parts[4] == "release":
        return eng.services.orchestration.release_step(
            str(body["project_id"]),
            step_id=parts[3],
            agent_id=str(body.get("agent_id", "ui")),
        )
    if len(parts) == 5 and parts[:3] == ["api", "orch", "plans"] and parts[4] == "approve":
        return eng.services.orchestration.approve_plan(
            str(body["project_id"]),
            approval_id=parts[3],
            resolved_by="ui",
        )
    if parts == ["api", "authz", "resolve"]:
        return eng.services.authz.resolve_approval(
            str(body["approval_id"]),
            approved=bool(body.get("approved", False)),
            resolved_by="ui",
            share_with_hive=bool(body.get("share_with_hive", False)),
        )
    if parts == ["api", "learn"]:
        return _api_learn(eng, body)
    if parts == ["api", "cards", "distill"]:
        return _api_distill_card(eng, body)
    return None


# -- Endpoint implementations ----------------------------------------------------------------


def _api_list_environments(eng: Engine) -> dict[str, object]:
    items: list[dict[str, object]] = []
    for rec in eng.handles.registry.list_environments():
        try:
            st = eng.status(rec.env_id)
            mem = eng.memory_status(rec.env_id)
            cands = eng.teach_candidates(rec.env_id, 20)
        except EngineError:
            continue
        raw_sources = mem.get("sources")
        enabled_sources = (
            [
                str(name)
                for name, meta in raw_sources.items()
                if isinstance(meta, Mapping) and meta.get("enabled") is True
            ]
            if isinstance(raw_sources, Mapping)
            else []
        )
        counts = mem.get("counts")
        counts_map = counts if isinstance(counts, Mapping) else {}
        cand_list = cands.get("candidates")
        pending = len(cand_list) if isinstance(cand_list, list) else 0
        items.append(
            {
                "env_id": rec.env_id,
                "name": Path(rec.root).name or rec.root,
                "root": rec.root,
                "domain": rec.domain,
                "sensitivity": rec.sensitivity,
                "files": st.get("files", 0),
                "statements": st.get("statements", 0),
                "sessions": counts_map.get("sessions", 0),
                "turns": counts_map.get("turns", 0),
                "pointers": counts_map.get("pointers", 0),
                "enabled_sources": enabled_sources,
                "pending_teach": pending,
            }
        )
    return {"environments": items}


def _api_env_teach_apply(eng: Engine, env_id: str, body: Mapping[str, object]) -> dict[str, object]:
    draft = dict(body)
    preview = eng.teach_preview(env_id, draft)
    return dict(eng.teach_apply(env_id, {**draft, "base": preview.get("base", "")}, "ui"))


def _api_list_workspaces(eng: Engine) -> dict[str, object]:
    return eng.services.orchestration.list_workspaces()


def _api_list_projects(eng: Engine) -> dict[str, object]:
    return eng.services.orchestration.list_projects()


def _api_workspace_cross_deps(eng: Engine, ws_id: str) -> dict[str, object]:
    return {
        "workspace_id": ws_id,
        "cross_deps": eng.services.orchestration.workspace_cross_deps(ws_id),
    }


def _api_workspace_cockpit(eng: Engine, ws_id: str) -> dict[str, object]:
    cockpit = eng.services.orchestration.workspace_cockpit(ws_id)
    cockpit["token_economy"] = _api_token_metrics(eng, None)
    return cockpit


def _api_graph(eng: Engine, view: str, project_id: str) -> dict[str, object]:
    return eng.services.orchestration.graph_view(view, project_id)


def _api_inbox(eng: Engine, project_id: str) -> dict[str, object]:
    approvals = [
        {
            "approval_id": a.approval_id,
            "agent_id": a.agent_id,
            "kind": a.kind,
            "vault_id": a.vault_id,
            "status": a.status,
            "expires_at": a.expires_at.isoformat(),
        }
        for a in eng.services.authz.pending_approvals()
    ]
    cands: list[dict[str, object]] = []
    if project_id:
        if eng.handles.registry.get(project_id) is not None:
            raw_cands = eng.teach_candidates(project_id, 20).get("candidates")
            if isinstance(raw_cands, list):
                for item in raw_cands:
                    if not isinstance(item, Mapping):
                        continue
                    enriched = dict(item)
                    enriched["rendered_question"] = fill(item)
                    raw_nodes = item.get("nodes")
                    nodes = (
                        [n for n in raw_nodes if isinstance(n, Mapping)]
                        if isinstance(raw_nodes, list)
                        else []
                    )
                    if nodes:
                        enriched["node_id"] = str(nodes[0].get("id") or "")
                        enriched["node_text"] = str(nodes[0].get("text") or "")
                    if len(nodes) > 1:
                        enriched["other_id"] = str(nodes[1].get("id") or "")
                    cands.append(enriched)
        elif eng.services.authz.workspace_allows_vault(project_id):
            cands = eng.services.knowledge.vault_candidates(project_id, active_project=True)
    return {"approvals": approvals, "candidates": cands}


def _api_agents(eng: Engine) -> dict[str, object]:
    return {
        "agents": [
            {
                "agent_id": a.agent_id,
                "display_name": a.display_name,
                "host_kind": a.host_kind,
                "trust_group": a.trust_group,
            }
            for a in eng.services.authz.list_agents()
        ]
    }


def _api_grants(eng: Engine) -> dict[str, object]:
    return {"grants": eng.services.authz.list_grants()}


def _api_token_metrics(eng: Engine, vault_id: str | None) -> dict[str, object]:
    return eng.services.recall.token_economy(vault_id=vault_id)


def _api_learn(eng: Engine, body: Mapping[str, object]) -> dict[str, object]:
    vault_id = str(body.get("vault_id") or "brain")
    summary = str(body.get("summary") or "").strip()
    kind = str(body.get("kind") or "domain_fact")
    sensitivity = str(body.get("sensitivity") or "internal")
    if eng.handles.registry.get(vault_id) is None and not eng.services.authz.workspace_allows_vault(
        vault_id
    ):
        raise EngineError("CTX-AUTHZ-WS")
    return eng.services.knowledge.learn(
        vault_id,
        summary=summary,
        detail=str(body.get("detail") or ""),
        kind=kind,
        sensitivity=sensitivity,
    )


def _api_distill_card(eng: Engine, body: Mapping[str, object]) -> dict[str, object]:
    vault_id = str(body.get("vault_id") or "brain")
    if eng.handles.registry.get(vault_id) is None and not eng.services.authz.workspace_allows_vault(
        vault_id
    ):
        raise EngineError("CTX-AUTHZ-WS")
    raw_sources = body.get("source_urns", [])
    sources = [str(s) for s in raw_sources] if isinstance(raw_sources, list) else []
    return eng.services.knowledge.distill_card(
        vault_id,
        card_id=str(body.get("card_id") or f"card-{secrets.token_hex(4)}"),
        card_kind=str(body.get("card_kind") or "doc_digest"),
        summary=str(body.get("summary") or ""),
        source_urns=sources,
    )
