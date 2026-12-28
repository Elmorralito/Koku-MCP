"""Tests for cursor-cli chats, gemini .json sessions, koku up, shim auto-start, and hooks."""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import sqlite3
from pathlib import Path

import pytest

from koku.cli import hook
from koku.cli import main as cli_main
from koku.cli.progress import StageProgress
from koku.cli.ui_server import FlightDeckServer
from koku.engine import vault
from koku.engine.client import _mining_timeout
from koku.engine.errors import EngineError
from koku.engine.ipc import EngineServer
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.memory.candidates import _repeated_doc_reread
from koku.memory.store import MemoryStore
from koku.shim import _ensure_engine
from koku.sources.base import ScanStats
from koku.sources.cursor import CursorAdapter
from koku.sources.gemini_cli import GeminiCliAdapter
from koku.storage.environment import EnvironmentFile
from koku.storage.errors import StorageError
from koku.vector.embed import HashingEmbedder


def test_cursor_cli_chats_read_only_and_boundary(tmp_path: Path) -> None:
    proj = tmp_path / "my-app"
    proj.mkdir()
    ws_hash = hashlib.md5(str(proj.resolve()).encode("utf-8"), usedforsecurity=False).hexdigest()
    chat_dir = tmp_path / "cursor_home" / "chats" / ws_hash / "chat-uuid-1"
    chat_dir.mkdir(parents=True)
    db_path = chat_dir / "store.db"

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("CREATE TABLE blobs (id TEXT PRIMARY KEY, data BLOB)")
        meta_hex = json.dumps({"name": "CLI Auth Fix", "createdAt": 1735000000000}).encode().hex()
        conn.execute("INSERT INTO meta VALUES ('0', ?)", (meta_hex,))
        conn.execute(
            "INSERT INTO blobs VALUES (?, ?)",
            ("b1", json.dumps({"role": "user", "content": "Switch auth to PKCE"}).encode()),
        )
        conn.execute(
            "INSERT INTO blobs VALUES (?, ?)",
            (
                "b2",
                json.dumps(
                    {
                        "role": "assistant",
                        "content": [
                            {"type": "text", "text": "Switched auth flow to PKCE."},
                            {
                                "type": "tool_use",
                                "name": "edit_file",
                                "input": {"path": "src/auth.py"},
                            },
                        ],
                    }
                ).encode(),
            ),
        )
        # Binary/protobuf blob must be skipped cleanly without error.
        conn.execute("INSERT INTO blobs VALUES (?, ?)", ("b3", b"\x0a\x02\x08\x01"))
        conn.commit()
    finally:
        conn.close()

    adapter = CursorAdapter(user_dir=tmp_path / "no_user", home_dir=tmp_path / "cursor_home")
    stats = ScanStats()
    batches = list(adapter.scan(proj, {}, stats))
    assert len(batches) == 1
    batch = batches[0]
    assert batch.session.external_id == "cli-chat-uuid-1"
    assert batch.session.title == "CLI Auth Fix"
    texts = [t.text for t in batch.turns]
    assert "Switch auth to PKCE" in texts
    assert "Switched auth flow to PKCE." in texts
    assert any(t.kind == "tool_call" and t.tool == "edit_file" for t in batch.turns)

    # Incremental cursor skips unchanged store.db on second pass.
    cursors = {batch.cursor.locator: batch.cursor}
    stats2 = ScanStats()
    assert list(adapter.scan(proj, cursors, stats2)) == []
    assert stats2.counts["unchanged"] == 1


def test_gemini_cli_reads_json_session_format(tmp_path: Path) -> None:
    proj = tmp_path / "repo"
    proj.mkdir()
    chats = tmp_path / "gemini_tmp" / "proj" / "chats"
    chats.mkdir(parents=True)
    session_file = chats / "session-2026-12-27.json"
    session_file.write_text(
        json.dumps(
            {
                "sessionId": "gem-json-1",
                "cwd": str(proj),
                "messages": [
                    {"id": "m1", "role": "user", "content": "Always run mypy strict on src/"},
                    {"id": "m2", "role": "model", "content": "Noted, running mypy strict."},
                ],
            }
        ),
        encoding="utf-8",
    )

    adapter = GeminiCliAdapter(tmp_path / "gemini_tmp")
    stats = ScanStats()
    batches = list(adapter.scan(proj, {}, stats))
    assert len(batches) == 1
    assert batches[0].session.external_id == "gem-json-1"
    assert [t.text for t in batches[0].turns] == [
        "Always run mypy strict on src/",
        "Noted, running mypy strict.",
    ]


def test_koku_up_end_to_end_and_nested_repo_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("KOKU_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KOKU_MASTER_KEY", "ab" * 32)
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    (home / ".gemini" / "antigravity").mkdir(parents=True)

    # Parent folder with two nested git repos triggers a warning.
    parent = tmp_path / "Projects"
    (parent / "repo-a" / ".git").mkdir(parents=True)
    (parent / "repo-b" / ".git").mkdir(parents=True)
    (parent / "README.md").write_text("# Workspace\n\nAlways use pytest.\n", encoding="utf-8")

    rc = cli_main(["up", str(parent), "--home", str(home), "--no-index", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["env_id"]
    assert "cursor" in out["detected_hosts"]
    assert "antigravity" in out["detected_hosts"]
    assert "cursor" in out["enabled_sources"]
    assert "antigravity" in out["enabled_sources"]
    assert "cursor" in out["synced_hosts"]
    assert out["warnings"]


def test_hook_supports_cursor_and_gemini_aliases(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    try:
        env_id = eng.setup(root, "eng", "internal")
        eng.services.handles.with_env(
            env_id,
            lambda env: MemoryStore(env).put_context_card(
                card_id="card-gemini",
                card_kind="project_snapshot",
                scope_id=env_id,
                summary="Use loopback HTTP MCP on 41900.",
                token_est=10,
            ),
        )
        # Gemini CLI BeforeAgent alias
        payload = json.dumps({"session_id": "s-gem-1", "cwd": str(root), "prompt": "check mcp"})
        out = io.StringIO()
        assert hook.run(["BeforeAgent"], io.StringIO(payload), out, client=eng) == 0
        body = json.loads(out.getvalue())
        assert body["hookSpecificOutput"]["hookEventName"] == "BeforeAgent"
        assert "loopback HTTP MCP" in body["hookSpecificOutput"]["additionalContext"]

        # Cursor preToolUse alias (exits 0 cleanly)
        cur_payload = json.dumps(
            {
                "session_id": "s-cur-1",
                "cwd": str(root),
                "tool_name": "edit_file",
                "tool_input": {"path": "src/app.py"},
            }
        )
        out2 = io.StringIO()
        assert hook.run(["preToolUse"], io.StringIO(cur_payload), out2, client=eng) == 0
    finally:
        eng.close()


def test_shim_ensure_engine_respects_no_autostart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _DeadClient:
        def ping(self) -> bool:
            return False

    monkeypatch.setenv("KOKU_NO_AUTOSTART", "1")
    assert _ensure_engine(tmp_path / "missing.sock", _DeadClient()) is False  # type: ignore[arg-type]


def test_koku_status_includes_sources_and_memory_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("KOKU_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KOKU_MASTER_KEY", "cd" * 32)
    root = tmp_path / "app"
    root.mkdir()
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)

    assert (
        cli_main(
            ["up", str(root), "--home", str(home), "--sources", "cursor", "--no-index", "--no-sync"]
        )
        == 0
    )
    capsys.readouterr()

    assert cli_main(["status", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "sources: cursor" in out
    assert "memory: 0 sessions, 0 turns, 0 pointers" in out


def test_stage_progress_notes_and_bar() -> None:
    buf = io.StringIO()
    prog = StageProgress(buf, disable=False, mininterval=0.0)
    on_stage, on_embed, finish = prog.memory_cycle_callbacks()
    on_stage("ingest")
    on_stage("embed")
    on_embed(0, 4)
    on_embed(4, 4)
    finish()
    text = buf.getvalue()
    assert "ingesting agent sessions" in text
    assert "embedding memory nodes" in text
    assert "embedding:" in text
    assert "4/4" in text

    quiet = StageProgress(None)
    q_stage, q_embed, q_finish = quiet.memory_cycle_callbacks()
    q_stage("ingest")
    q_embed(1, 2)
    q_finish()


def test_koku_up_and_ingest_progress_and_quiet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "README.md").write_text("# Demo\n\nKoku progress test.\n", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    monkeypatch.setenv("KOKU_DATA_DIR", str(data))
    monkeypatch.setenv("KOKU_MASTER_KEY", "a" * 64)

    assert cli_main(["up", str(root), "--home", str(home), "--sources", "cursor", "--no-sync"]) == 0
    captured = capsys.readouterr()
    assert "koku up: registering environment" in captured.err
    assert "koku up: indexing project files" in captured.err
    assert "koku: ingesting agent sessions" in captured.err

    assert (
        cli_main(
            ["up", str(root), "--home", str(home), "--sources", "cursor", "--no-sync", "--quiet"]
        )
        == 0
    )
    assert capsys.readouterr().err == ""

    assert cli_main(["ingest", "--root", str(root)]) == 0
    ing_captured = capsys.readouterr()
    assert "koku: ingesting agent sessions" in ing_captured.err
    assert json.loads(ing_captured.out)

    assert cli_main(["ingest", "--root", str(root), "--quiet"]) == 0
    assert capsys.readouterr().err == ""


def test_koku_up_works_against_running_engine_ipc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "README.md").write_text("# Live\n\nIPC test.\n", encoding="utf-8")
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    data = tmp_path / "data"
    sock = tmp_path / "engine.sock"

    engine = Engine(data, MemoryKeyStore())
    server = EngineServer(engine, sock)
    server.start()
    try:
        monkeypatch.setenv("KOKU_DATA_DIR", str(data))
        monkeypatch.setenv("KOKU_SOCKET", str(sock))
        assert (
            cli_main(["up", str(root), "--home", str(home), "--sources", "cursor", "--json"]) == 0
        )
        payload = json.loads(capsys.readouterr().out)
        assert payload["env_id"].startswith("env-")
        assert "cursor" in payload["synced_hosts"]
        assert (home / ".cursor" / "mcp.json").is_file()

        assert cli_main(["sync-hosts", "--host", "cursor", "--home", str(home)]) == 0
        sync_payload = json.loads(capsys.readouterr().out)
        assert sync_payload["ok"] is True
        assert "cursor" in sync_payload["checked"]
    finally:
        server.close()
        engine.close()


def test_handles_duckdb_lock_conflict_raises_ctx_eng_001(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _raise_lock(_data_dir: Path, _master: str) -> object:
        raise StorageError("Could not set lock on file registry.duckdb")

    monkeypatch.setattr(vault, "open_registry", _raise_lock)
    with pytest.raises(EngineError) as exc_info:
        Engine(tmp_path / "data", MemoryKeyStore())
    assert exc_info.value.code == "CTX-ENG-001"


def test_mining_timeout_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KOKU_MINING_TIMEOUT", raising=False)
    assert _mining_timeout() == 3600.0

    monkeypatch.setenv("KOKU_MINING_TIMEOUT", "1800")
    assert _mining_timeout() == 1800.0

    monkeypatch.setenv("KOKU_MINING_TIMEOUT", "0")
    assert _mining_timeout() == 0.0

    monkeypatch.setenv("KOKU_MINING_TIMEOUT", "not-a-number")
    assert _mining_timeout() == 3600.0


def test_koku_deck_and_learn_work_against_running_engine_ipc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "README.md").write_text("# Deck\n\nLive IPC deck test.\n", encoding="utf-8")
    data = tmp_path / "data"
    sock = tmp_path / "engine.sock"

    engine = Engine(data, MemoryKeyStore())
    env_id = engine.setup(root, "general", "internal")
    server = EngineServer(engine, sock)
    server.start()
    try:
        monkeypatch.setenv("KOKU_DATA_DIR", str(data))
        monkeypatch.setenv("KOKU_SOCKET", str(sock))

        assert cli_main(["deck", "--no-browser"]) == 0
        out1 = capsys.readouterr().out.strip()
        assert out1.startswith("koku deck: http://127.0.0.1:")
        assert "/#t=" in out1

        assert cli_main(["deck", "--no-browser"]) == 0
        out2 = capsys.readouterr().out.strip()
        assert out2.split("/#t=")[0] == out1.split("/#t=")[0]
        assert out2 != out1  # fresh single-use launch key on re-launch

        assert (
            cli_main(
                [
                    "learn",
                    "Use ruff and mypy before pushing",
                    "--vault",
                    env_id,
                    "--kind",
                    "preference",
                ]
            )
            == 0
        )
        learned = json.loads(capsys.readouterr().out)
        assert str(learned.get("id", "")).startswith("PF-")
        assert learned.get("kind") == "preference"
    finally:
        server.close()
        engine.close()


def test_flight_deck_serves_registered_environments_memory_and_learn(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "README.md").write_text("# Demo\n\nKoku uses DuckDB.\n", encoding="utf-8")
    eng = Engine(tmp_path / "data", MemoryKeyStore())
    env_id = eng.setup(root, "general", "internal")
    eng.refresh(env_id)
    srv = FlightDeckServer(eng)
    srv.start()

    def _req(
        method: str,
        path: str,
        body: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, object]]:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
        try:
            hdrs = dict(headers or {})
            raw = None
            if body is not None:
                raw = json.dumps(body).encode("utf-8")
                hdrs["Content-Type"] = "application/json"
            conn.request(method, path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    try:
        st, sess = _req("POST", "/api/session", {"key": srv.launch_key})
        assert st == 200
        headers = {"X-Hive-Token": str(sess["token"])}

        st, envs_body = _req("GET", "/api/environments", headers=headers)
        assert st == 200
        envs = envs_body["environments"]
        assert isinstance(envs, list)
        assert len(envs) == 1
        assert envs[0]["env_id"] == env_id
        assert envs[0]["name"] == "repo"

        st, learned = _req(
            "POST",
            "/api/learn",
            {"vault_id": env_id, "summary": "Always run ruff before push", "kind": "preference"},
            headers=headers,
        )
        assert st == 200
        assert str(learned.get("id", "")).startswith("PF-")

        st, ptrs = _req("GET", f"/api/env/{env_id}/pointers", headers=headers)
        assert st == 200
        assert "nodes" in ptrs

        st, graph = _req("GET", f"/api/env/{env_id}/graph", headers=headers)
        assert st == 200
        assert "nodes" in graph

        st, pref_graph = _req(
            "GET", f"/api/env/{env_id}/graph?projection=kind&key=preference", headers=headers
        )
        assert st == 200
        assert any(
            isinstance(n, dict) and n.get("kind") == "preference"
            for n in (pref_graph.get("nodes") or [])
        )

        st, card = _req(
            "POST",
            "/api/cards/distill",
            {
                "vault_id": env_id,
                "card_id": "card-readme",
                "summary": "Demo repo using DuckDB.",
                "source_urns": ["README.md"],
            },
            headers=headers,
        )
        assert st == 200
        assert card.get("card_id") == "card-readme"
    finally:
        srv.close()
        eng.close()


def test_repeated_doc_reread_resolves_asset_uri(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    doc = root / "ARCHITECTURE.md"
    doc.write_text("# Architecture\n\nSingle-writer DuckDB.\n", encoding="utf-8")

    eng = Engine(tmp_path / "data", MemoryKeyStore())
    try:
        env_id = eng.setup(root, "general", "internal")
        eng.refresh(env_id)

        def _check(env: object) -> None:
            assert isinstance(env, EnvironmentFile)
            row = env.execute("SELECT id, uri FROM assets LIMIT 1").fetchone()
            assert row is not None
            asset_id, asset_uri = str(row[0]), str(row[1])
            for idx in range(3):
                sid = f"SES-{idx}"
                eid = f"EP-{idx}"
                env.execute(
                    "INSERT INTO mem_sessions "
                    "(id, source, external_id, cwd, branch, title, started_at, turn_count, "
                    "sensitivity, status, created_at) "
                    "VALUES (?, 'cursor', ?, ?, 'main', 's', TIMESTAMP '2026-12-01 00:00:00', "
                    "1, 'internal', 'active', TIMESTAMP '2026-12-01 00:00:00')",
                    [sid, sid, str(root)],
                )
                env.execute(
                    "INSERT INTO mem_episodes "
                    "(id, session_id, first_seq, last_seq, started_at, ended_at, title, "
                    "summary, files, sensitivity, status, created_at) "
                    "VALUES (?, ?, 0, 1, TIMESTAMP '2026-12-01 00:00:00', "
                    "TIMESTAMP '2026-12-01 00:01:00', 'ep', '', '[]', 'internal', 'active', "
                    "TIMESTAMP '2026-12-01 00:00:00')",
                    [eid, sid],
                )
                env.execute(
                    "INSERT INTO mem_links "
                    "(src_id, dst_id, link_type, weight, basis, created_at) "
                    "VALUES (?, ?, 'touched', 1.0, 'test', TIMESTAMP '2026-12-01 00:00:00')",
                    [eid, asset_id],
                )
            found = _repeated_doc_reread(MemoryStore(env))
            assert len(found) == 1
            node = found[0].nodes[0]
            assert node["id"] == asset_id
            assert node["text"] == asset_uri
            assert node["n"] == 3

        eng.handles.with_env(env_id, _check)
    finally:
        eng.close()
