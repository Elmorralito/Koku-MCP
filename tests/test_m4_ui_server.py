from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest

from koku import brand
from koku.cli.ui_server import STRICT_CSP, ControlPlaneServer


@pytest.fixture
def server() -> Iterator[ControlPlaneServer]:
    srv = ControlPlaneServer(port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


def _req(
    srv: ControlPlaneServer,
    path: str,
    *,
    body: object | None = None,
    token: str | None = None,
    headers: dict[str, str] | None = None,
    method: str | None = None,
) -> tuple[int, dict[str, Any], dict[str, str]]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{srv.port}{path}",
        data=data,
        method=method or ("POST" if data is not None else "GET"),
    )
    if token is not None:
        req.add_header(brand.TOKEN_HEADER, token)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw, status, hdrs = resp.read(), resp.status, dict(resp.headers)
    except urllib.error.HTTPError as exc:
        with exc:
            raw, status, hdrs = exc.read(), exc.code, dict(exc.headers)
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = {"raw": raw.decode("utf-8")}
    return status, parsed, hdrs


def test_ui_server_serves_ac2_assets_with_strict_csp(server: ControlPlaneServer) -> None:
    for route in ("/", "/projects", "/graph", "/inbox", "/connections"):
        status, body, headers = _req(server, route)
        assert status == 200
        assert "koku" in body["raw"]
        assert "<script>" not in body["raw"]
        assert headers["Content-Security-Policy"] == STRICT_CSP
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["Cache-Control"] == "no-store"

    assert _req(server, "/app.js")[0] == 200
    assert _req(server, "/app.css")[0] == 200


def test_ui_server_enforces_host_origin_cors_and_session_learn(
    server: ControlPlaneServer,
) -> None:
    # Unauthenticated API returns 404; foreign Host -> 403; foreign Origin -> 404; OPTIONS -> 403
    assert _req(server, "/api/projects")[0] == 404
    assert _req(server, "/api/projects", headers={"Host": "evil.example"})[0] == 403
    assert _req(server, "/api/projects", headers={"Origin": "http://evil.example"})[0] == 404
    assert _req(server, "/api/projects", method="OPTIONS")[0] == 403

    # Exchange launch_key for session_token (single-use: second exchange must fail 404)
    status, tok_body, _ = _req(server, "/api/session", body={"launch_key": server.launch_key})
    assert status == 200
    token = str(tok_body["session_token"])
    assert _req(server, "/api/session", body={"launch_key": server.launch_key})[0] == 404

    assert _req(server, "/api/projects", token=token)[0] == 200
    assert _req(server, "/api/metrics/tokens", token=token)[0] == 200

    # Save Quick-Learn entry
    learned_status, learned_body, _ = _req(
        server,
        "/api/learn",
        token=token,
        body={"summary": "Prefer compact L0 briefs", "detail": "Save tokens across agents"},
    )
    assert learned_status == 200
    assert learned_body == {"stored": True, "count": 1}
    assert server.learned_entries[0].summary == "Prefer compact L0 briefs"
