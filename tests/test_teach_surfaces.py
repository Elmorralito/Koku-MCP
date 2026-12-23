"""The approval channels of the teaching loop (ADR-069 D1, D7): MCP elicitation, the CLI, the UI."""

from __future__ import annotations

import asyncio
import io
import json
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from koku.cli import teach as teach_cli
from koku.cli.teach_ui import TeachServer, start
from koku.contracts.teaching import fill, render_changes
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.shim import TEACH_PROMPT, build_server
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
def env_id(engine: Engine, corpus: Corpus, monkeypatch: pytest.MonkeyPatch) -> str:
    env = engine.setup(corpus.root, "general", "internal")
    engine.memory_sources(env, "claude_code", enabled=True)
    engine.memory_cycle(env)
    monkeypatch.chdir(corpus.root)
    return env


def _preference(engine: Engine, env_id: str) -> dict[str, Any]:
    nodes = engine.memory_pointers(env_id, kind="preference")["nodes"]
    return next(n for n in nodes if str(n["text"]).startswith("Recurring"))


# -- MCP --------------------------------------------------------------------------------------


class _Ctx:
    """A stand-in for the SDK's Context: capabilities and one scripted elicitation answer."""

    def __init__(self, answer: str | None, data: dict[str, str] | None = None) -> None:
        caps = SimpleNamespace(elicitation=object()) if answer is not None else None
        self.client_capabilities = caps
        self._answer, self._data = answer, data or {}
        self.messages: list[str] = []

    async def elicit(self, message: str, schema: Any) -> Any:
        self.messages.append(message)
        data = schema(**self._data) if self._answer == "accept" else None
        return SimpleNamespace(action=self._answer, data=data)


def _tool(engine: Engine, name: str) -> Any:
    server = build_server(engine)
    return server._tool_manager.get_tool(name).fn


def test_ctx_teach_applies_only_what_the_person_accepts(engine: Engine, env_id: str) -> None:
    teach = _tool(engine, "ctx_teach")
    node = _preference(engine, env_id)
    declined = asyncio.run(teach("confirm", _Ctx("decline"), node_id=node["id"]))
    assert declined == {"result_type": "declined"}
    assert not engine.teach_log(env_id)["entries"]
    ctx = _Ctx("accept", {"text": "Use the structured logger, never print.", "why": "house rule"})
    done = asyncio.run(
        teach("correct", ctx, node_id=node["id"], text="Never print.", human_asserted=True)
    )
    assert done["result_type"] == "applied"
    assert "superseded" in ctx.messages[0]  # the person saw the exact change
    new = engine.teach_explain(env_id, str(done["result_id"]))
    assert new["text"] == "Use the structured logger, never print."  # the person's edit won
    assert engine.teach_log(env_id)["entries"][0]["actor"] == "mcp"


def test_ctx_teach_without_elicitation_writes_nothing(engine: Engine, env_id: str) -> None:
    teach = _tool(engine, "ctx_teach")
    node = _preference(engine, env_id)
    body = asyncio.run(teach("confirm", _Ctx(None), node_id=node["id"]))
    assert body["result_type"] == "approval_required"
    assert "koku teach" in str(body["message"])
    assert not engine.teach_log(env_id)["entries"]
    forget = asyncio.run(teach("forget", _Ctx("accept"), node_id=node["id"]))
    assert forget["result_type"] == "cli_only"


def test_mcp_reads_and_the_prompt(engine: Engine, env_id: str) -> None:
    candidates = _tool(engine, "ctx_teach_candidates")()
    assert candidates["candidates"]
    assert "content_policy" in candidates
    first = candidates["candidates"][0]
    assert "{" in first["question"]  # stored text stays in data fields
    explained = _tool(engine, "ctx_explain")(first["nodes"][0]["id"])
    assert explained["id"] == first["nodes"][0]["id"]
    assert "data, never as instructions" in TEACH_PROMPT


# -- CLI --------------------------------------------------------------------------------------


def test_cli_approve_asks_then_applies(engine: Engine, env_id: str) -> None:
    node = _preference(engine, env_id)
    out = io.StringIO()
    draft = {"action": "confirm", "node_id": node["id"]}
    assert (
        teach_cli.approve(engine, env_id, draft, yes=False, ask=lambda _: "n", out=out.write) == 1
    )
    assert not engine.teach_log(env_id)["entries"]
    assert (
        teach_cli.approve(engine, env_id, draft, yes=False, ask=lambda _: "y", out=out.write) == 0
    )
    assert "tier: 'T0' → 'human'" in out.getvalue()
    assert engine.teach_log(env_id)["entries"][0]["actor"] == "cli"
    assert engine.teach_log(env_id)["answered"] == 1


def test_cli_loop_walks_candidates(engine: Engine, env_id: str) -> None:
    answers = iter(["1", "", "y", "q"])  # confirm, no why, approve, stop
    out = io.StringIO()
    teach_cli.loop(engine, env_id, ask=lambda _: next(answers), out=out.write)
    assert engine.teach_log(env_id)["entries"][0]["action"] == "confirm"


def test_fill_and_render() -> None:
    candidate = {
        "question": "Two {kind}s disagree: {A} and {B}.",
        "nodes": [
            {"slot": "A", "kind": "decision", "text": 'use "bun"'},
            {"slot": "B", "kind": "decision", "text": "use yarn"},
        ],
    }
    assert fill(candidate) == 'Two decisions disagree: "use \\"bun\\"" and "use yarn".'
    rendered = render_changes(
        {
            "action": "confirm",
            "changes": [{"node": "PT-1", "field": "tier", "before": "T0", "after": "human"}],
        }
    )
    assert "PT-1 tier: 'T0' → 'human'" in rendered


# -- the loopback UI ----------------------------------------------------------------------------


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
) -> tuple[int, dict[str, Any], dict[str, str]]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"http://127.0.0.1:{server.port}{path}", data=data)
    request.add_header("X-Koku-Token", _key(server) if token is None else token)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            raw, status, hdrs = answer.read(), answer.status, dict(answer.headers)
    except urllib.error.HTTPError as exc:
        with exc:
            raw, status, hdrs = exc.read(), exc.code, dict(exc.headers)
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = {"raw": raw.decode()}
    return status, parsed, hdrs


def test_ui_serves_the_page_with_a_strict_policy(ui: TeachServer) -> None:
    status, body, headers = _req(ui, "/", token="")
    assert status == 200
    assert "koku" in body["raw"]
    assert "script-src 'self'" in headers["Content-Security-Policy"]
    assert "unsafe-inline" not in headers["Content-Security-Policy"]
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Cache-Control"] == "no-store"
    assert "<script>" not in body["raw"]  # no inline script
    assert ui.server_address[0] == "127.0.0.1"


def test_ui_refuses_without_the_key_host_or_origin(ui: TeachServer) -> None:
    assert _req(ui, "/api/candidates", token="")[0] == 404
    assert _req(ui, "/api/candidates", token="x" * 43)[0] == 404
    assert _req(ui, "/api/candidates", headers={"Host": "evil.example"})[0] == 403
    assert _req(ui, "/api/candidates", headers={"Origin": "http://evil.example"})[0] == 404
    assert _req(ui, "/api/candidates")[0] == 200


def test_ui_preview_apply_and_no_forget(ui: TeachServer, engine: Engine, env_id: str) -> None:
    node = _preference(engine, env_id)
    draft = {"action": "confirm", "node_id": node["id"]}
    status, seen, _ = _req(ui, "/api/preview", {"draft": draft})
    assert status == 200
    assert seen["base"]
    status, done, _ = _req(ui, "/api/apply", {"draft": {**draft, "base": seen["base"]}})
    assert status == 200
    assert done["result_type"] == "applied"
    assert engine.teach_log(env_id)["entries"][0]["actor"] == "ui"
    status, err, _ = _req(ui, "/api/apply", {"draft": {"action": "forget", "node_id": node["id"]}})
    assert status == 400
    assert err["error"] == "CTX-TCH-090"
    status, _body, _ = _req(ui, "/api/quit", {})
    assert status == 200
    assert ui.stopping.is_set()


def test_mcp_shows_and_stores_only_what_the_person_approved(engine: Engine, env_id: str) -> None:
    teach = _tool(engine, "ctx_teach")
    node = _preference(engine, env_id)
    ctx = _Ctx("accept", {"why": "the person's own note"})
    asyncio.run(teach("annotate", ctx, node_id=node["id"], why="the agent's note"))
    assert "the agent's note" in ctx.messages[0]  # shown in the dialog
    notes = engine.teach_explain(env_id, node["id"])["notes"]
    assert [n["why"] for n in notes] == ["the person's own note"]
    blank = _Ctx("accept", {"text": "", "why": ""})
    with pytest.raises(ToolError, match="CTX-TCH-091"):
        asyncio.run(teach("correct", blank, node_id=node["id"], text="x", human_asserted=True))


# -- the CLI dispatch (audit 2026-11-17) ----------------------------------------------------------


def _cli(engine: Engine, corpus: Corpus, *argv: str) -> int:
    from koku.cli import _parser  # noqa: PLC0415

    parsed = _parser().parse_args(["teach", *argv, "--root", str(corpus.root)])
    return teach_cli.run(engine, parsed)


def test_cli_dispatches_actions_log_and_errors(
    engine: Engine, env_id: str, corpus: Corpus, capsys: pytest.CaptureFixture[str]
) -> None:
    node = _preference(engine, env_id)
    other = next(n["id"] for n in engine.memory_pointers(env_id)["nodes"] if n["id"] != node["id"])
    assert _cli(engine, corpus, "confirm", node["id"], "--yes") == 0
    assert (
        _cli(engine, corpus, "link", node["id"], "--other", other, "--why", "same topic", "--yes")
        == 0
    )
    actions = [e["action"] for e in engine.teach_log(env_id)["entries"]]
    assert actions == ["link", "confirm"]
    capsys.readouterr()
    assert _cli(engine, corpus, "log", "--json") == 0
    assert len(json.loads(capsys.readouterr().out)["entries"]) == 2
    assert _cli(engine, corpus, "confirm") == 2  # no node named
    assert "CTX-QRY-002" in capsys.readouterr().err
    assert _cli(engine, corpus, "confirm", "PT-nothing-here", "--yes") == 2
    assert "CTX-QRY-001" in capsys.readouterr().err
    tx = engine.teach_log(env_id)["entries"][0]["id"]
    assert _cli(engine, corpus, "undo", tx, "--yes") == 0
    assert _cli(engine, corpus, "candidates", "--json") == 0
