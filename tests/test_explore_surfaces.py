"""The explorer's page and routes on the loopback server (ADR-071), and ``koku explore``."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from koku.cli import _parser as build_parser
from koku.cli.teach_ui import TeachServer, start
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.vector.embed import HashingEmbedder
from tests.support import Corpus


@pytest.fixture
def engine(tmp_path: Path, corpus: Corpus) -> Iterator[Engine]:
    eng = Engine(
        tmp_path / "data",
        MemoryKeyStore(),
        sources={"claude_code": ClaudeCodeAdapter(corpus.claude)},
        embedder=HashingEmbedder(),
    )
    yield eng
    eng.close()


@pytest.fixture
def env_id(engine: Engine, corpus: Corpus) -> str:
    env = engine.setup(corpus.root, "general", "internal")
    engine.memory_sources(env, "claude_code", enabled=True)
    engine.memory_cycle(env)
    return env


@pytest.fixture
def ui(engine: Engine, env_id: str) -> Iterator[TeachServer]:
    server, thread = start(engine, env_id)
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _key(server: TeachServer) -> str:
    """A session key for the tests (what the page gets for the launch key)."""
    key = getattr(server, "test_key", None)
    if key is None:
        key = server.open_session(server.token)
        server.test_key = key  # type: ignore[attr-defined]
    return str(key)


def _req(
    server: TeachServer,
    path: str,
    body: object = None,
    *,
    token: str | None = None,
    headers: dict[str, str] | None = None,
    raw: bytes | None = None,
) -> tuple[int, dict[str, Any], dict[str, str]]:
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    request = urllib.request.Request(f"http://127.0.0.1:{server.port}{path}", data=data)
    request.add_header("X-Koku-Token", _key(server) if token is None else token)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=15) as answer:
            got, status, hdrs = answer.read(), answer.status, dict(answer.headers)
    except urllib.error.HTTPError as exc:
        with exc:
            got, status, hdrs = exc.read(), exc.code, dict(exc.headers)
    try:
        parsed = json.loads(got)
    except ValueError:
        parsed = {"raw": got.decode()}
    return status, parsed, hdrs


def _q(**params: object) -> str:
    return urllib.parse.urlencode(params)


def test_the_explorer_page_is_served_with_the_strict_policy(ui: TeachServer) -> None:
    status, body, headers = _req(ui, "/explore", token="")
    assert status == 200
    assert "koku" in body["raw"]
    assert 'id="about"' in body["raw"]
    assert "<script>" not in body["raw"]
    assert "unsafe-inline" not in headers["Content-Security-Policy"]
    assert headers["X-Frame-Options"] == "DENY"
    for asset in ("/explore.js", "/explore.css"):
        assert _req(ui, asset, token="")[0] == 200
    assert ui.url_of("/explore").startswith(f"http://127.0.0.1:{ui.port}/explore#t=")


def test_graph_routes_need_the_key_host_and_origin(ui: TeachServer) -> None:
    path = "/api/graph/view?" + _q(projection="overview")
    assert _req(ui, path, token="")[0] == 404
    assert _req(ui, path, token="y" * 43)[0] == 404
    assert _req(ui, path, headers={"Host": "evil.example"})[0] == 403
    assert _req(ui, path, headers={"Origin": "http://evil.example"})[0] == 404
    status, body, _ = _req(ui, path)
    assert status == 200
    assert body["nodes"]


def test_graph_routes_answer_and_refuse_bad_filters(ui: TeachServer) -> None:
    status, body, _ = _req(ui, "/api/graph/view?" + _q(projection="source", key="claude_code"))
    assert status == 200
    session = next(n for n in body["nodes"] if n["group"] == "session")
    status, around, _ = _req(ui, "/api/graph/neighbors?" + _q(id=session["id"]))
    assert status == 200
    assert any(n["group"] == "episode" for n in around["nodes"])
    status, detail, _ = _req(ui, "/api/graph/node?" + _q(id=session["id"]))
    assert status == 200
    assert detail["id"] == session["id"]
    status, line, _ = _req(ui, "/api/graph/timeline?" + _q(bucket="day"))
    assert status == 200
    assert line["buckets"]
    for bad in ("not json", "[1, 2]", json.dumps({"statuses": ["everything"]})):
        status, err, _ = _req(ui, "/api/graph/view?" + _q(projection="overview", f=bad))
        assert status == 400
        assert err["error"] == "CTX-QRY-002"


def test_explain_recall_is_a_post_with_bounded_json(ui: TeachServer) -> None:
    status, body, _ = _req(ui, "/api/recall/explain", {"query": "which logger do we use?"})
    assert status == 200
    assert body["explain"]["candidates"]
    assert "sufficiency" in body
    assert _req(ui, "/api/recall/explain")[0] == 404  # a GET has no such route
    assert _req(ui, "/api/recall/explain", {"query": "x" * 2001})[0] == 400
    assert _req(ui, "/api/recall/explain", {"query": "x", "budget": "lots"})[0] == 400
    assert _req(ui, "/api/recall/explain", raw=b"query=x")[0] == 400


def test_agent_tools_uses_the_given_inventory(
    ui: TeachServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "koku.cli.teach_ui.agent_tools",
        lambda: {"agents": [], "sources": []},
    )
    status, body, _ = _req(ui, "/api/agent-tools")
    assert status == 200
    assert body == {"agents": [], "sources": []}


def test_the_agent_demo_is_on_both_pages_and_reads_the_graph(ui: TeachServer) -> None:
    for path in ("/", "/explore"):
        status, page, _ = _req(ui, path, token="")
        assert status == 200
        assert 'id="demo"' in page["raw"]
        assert "/demo.js" in page["raw"]
    status, script, _ = _req(ui, "/demo.js", token="")
    assert status == 200
    assert "Play this turn" not in script["raw"]  # the script has no markup
    assert "/api/demo" in script["raw"]
    status, body, _ = _req(ui, "/api/demo", {"scenario": "preferences", "subject": ""})
    assert status == 200
    assert body["turns"][0]["tool"] == "ctx_pointers"
    assert _req(ui, "/api/demo", {"scenario": "record", "subject": "x"})[0] == 400
    assert _req(ui, "/api/demo", {"scenario": "why", "subject": "x" * 501})[0] == 400
    assert _req(ui, "/api/demo")[0] == 404  # a GET has no such route


def test_link_from_the_explorer_is_previewed_and_approved(
    ui: TeachServer, engine: Engine, env_id: str
) -> None:
    pointers = [n["id"] for n in engine.memory_pointers(env_id)["nodes"]][:2]
    draft = {"action": "link", "node_id": pointers[0], "other_id": pointers[1]}
    assert _req(ui, "/api/apply", {"draft": draft})[1]["error"] == "CTX-TCH-093"  # no preview
    status, seen, _ = _req(ui, "/api/preview", {"draft": draft})
    assert status == 200
    status, done, _ = _req(ui, "/api/apply", {"draft": {**draft, "base": seen["base"]}})
    assert status == 200
    assert done["action"] == "link"
    assert engine.teach_log(env_id)["entries"][0]["actor"] == "ui"


def test_koku_explore_is_a_command() -> None:
    parsed = build_parser().parse_args(["explore", "--no-browser"])
    assert parsed.command == "explore"
    assert parsed.no_browser is True


def test_the_launch_key_opens_one_session_only(ui: TeachServer) -> None:
    launch = ui.token
    assert _req(ui, "/api/graph/view", token=launch)[0] == 404  # not a session key
    status, body, _ = _req(ui, "/api/session", {}, token=launch)
    assert status == 200
    session = body["key"]
    assert session != launch
    assert _req(ui, "/api/graph/view", token=session)[0] == 200
    assert _req(ui, "/api/session", {}, token=launch)[0] == 404  # used: history holds a dead key
    assert (
        _req(ui, "/api/session", {}, token=launch, headers={"Origin": "http://evil.example"})[0]
        == 404
    )


def test_only_a_keyed_request_keeps_the_server_alive(ui: TeachServer) -> None:
    ui.last_seen = 0.0
    assert _req(ui, "/explore", token="")[0] == 200
    assert ui.last_seen == 0.0  # any web page can fetch the page; that must not keep it up
    assert _req(ui, "/api/graph/view")[0] == 200
    assert ui.last_seen > 0.0


def test_connections_beyond_the_cap_are_closed(ui: TeachServer) -> None:
    import socket  # noqa: PLC0415

    from koku.cli import teach_ui  # noqa: PLC0415

    held = []
    for _ in range(teach_ui.MAX_CONNECTIONS):
        conn = socket.create_connection(("127.0.0.1", ui.port), timeout=5)
        conn.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n" % ui.port)  # never finished
        held.append(conn)
    try:
        extra = socket.create_connection(("127.0.0.1", ui.port), timeout=5)
        extra.sendall(b"GET / HTTP/1.0\r\n\r\n")
        try:
            answer = extra.recv(64)
        except ConnectionResetError:
            answer = b""  # closed with unread data: a reset, which is a refusal too
        assert answer == b""  # closed without an answer
        extra.close()
    finally:
        for conn in held:
            conn.close()
