"""Tests for dogfood fixes: slash-command noise, fail.Keyring CTX-KEY-006, deck daemon guard."""

from __future__ import annotations

import argparse
import sys
import types
from datetime import UTC, datetime
from pathlib import Path

import pytest

from koku.cli import hive
from koku.engine.errors import EngineError
from koku.engine.keys import KeyringStore
from koku.memory.store import TurnRow
from koku.pointers.rules import drafts_for


def _turn(turn_id: str, text: str) -> TurnRow:
    return TurnRow(
        id=turn_id,
        session_id="s1",
        seq=0,
        role="user",
        kind="text",
        text=text,
        at=datetime(2026, 12, 27, 12, 0, tzinfo=UTC),
        files=(),
        raw_hash=f"h-{turn_id}",
        sensitivity="internal",
    )


def test_t0_pointers_skip_slash_command_wrappers() -> None:
    assert drafts_for([_turn("t1", "/prompt-enhancer Always avoid failing workflows")]) == []
    assert drafts_for([_turn("t2", "/laziness-pr")]) == []
    kept = drafts_for([_turn("t3", "Always run mypy strict before opening a PR.")])
    assert [d.kind for d in kept] == ["preference"]


def test_keyring_store_maps_no_keyring_error_to_ctx_key_006(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _NoKeyringError(Exception):
        pass

    class _KeyringError(Exception):
        pass

    fake_errors = types.SimpleNamespace(
        NoKeyringError=_NoKeyringError,
        KeyringError=_KeyringError,
    )
    fake_keyring = types.SimpleNamespace(
        get_password=lambda _svc, _acct: (_ for _ in ()).throw(_NoKeyringError()),
        set_password=lambda _svc, _acct, _val: (_ for _ in ()).throw(_NoKeyringError()),
    )
    monkeypatch.setitem(sys.modules, "keyring", fake_keyring)
    monkeypatch.setitem(sys.modules, "keyring.errors", fake_errors)

    store = KeyringStore()
    with pytest.raises(EngineError) as exc_get:
        store.get_or_create("master")
    assert exc_get.value.code == "CTX-KEY-006"

    with pytest.raises(EngineError) as exc_set:
        store.replace("master", "a" * 64)
    assert exc_set.value.code == "CTX-KEY-006"

    # Generic KeyringError still maps to CTX-KEY-001 (e.g., locked keychain).
    locked_keyring = types.SimpleNamespace(
        get_password=lambda _svc, _acct: (_ for _ in ()).throw(_KeyringError()),
        set_password=lambda _svc, _acct, _val: (_ for _ in ()).throw(_KeyringError()),
    )
    monkeypatch.setitem(sys.modules, "keyring", locked_keyring)
    with pytest.raises(EngineError) as exc_locked:
        store.get_or_create("master")
    assert exc_locked.value.code == "CTX-KEY-001"


def test_recall_skips_bare_slash_command_turns(tmp_path: object) -> None:
    from pathlib import Path  # noqa: PLC0415

    from koku.memory.recall import Query, recall  # noqa: PLC0415
    from koku.memory.store import MemoryStore, StoredTurn  # noqa: PLC0415
    from koku.security.keys import generate_data_key  # noqa: PLC0415
    from koku.storage.environment import EnvironmentFile  # noqa: PLC0415

    assert isinstance(tmp_path, Path)
    env = EnvironmentFile.create(tmp_path / "env.duckdb", generate_data_key())
    try:
        store = MemoryStore(env)
        now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
        store.put_session(
            "s1",
            source="cursor",
            external_id="ext-1",
            cwd=str(tmp_path),
            branch="main",
            title="slash noise",
            sensitivity="internal",
            when=now,
        )
        store.put_turns(
            [
                StoredTurn(
                    id="t-slash",
                    session_id="s1",
                    role="user",
                    kind="text",
                    text="/laziness-pr",
                    redactions={},
                    raw_hash="h-slash",
                    locator={},
                    at=now,
                    files=(),
                    tool="",
                    sensitivity="internal",
                ),
                StoredTurn(
                    id="t-real",
                    session_id="s1",
                    role="user",
                    kind="text",
                    text="We use laziness-pr workflow to ship verified changes cleanly.",
                    redactions={},
                    raw_hash="h-real",
                    locator={},
                    at=now,
                    files=(),
                    tool="",
                    sensitivity="internal",
                ),
            ],
            when=now,
        )
        pack = recall(store, Query(text="laziness-pr", budget=500), embedder=None)
        items = pack.get("nodes")
        assert isinstance(items, list)
        ids = {str(item["id"]) for item in items if isinstance(item, dict)}
        assert "t-slash" not in ids
        assert "t-real" in ids
    finally:
        env.close()


def test_deck_refuses_to_open_local_engine_when_daemon_running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("KOKU_SOCKET", str(tmp_path / "missing.sock"))
    monkeypatch.setattr(hive.daemon, "socket_answers", lambda _path: True)
    parsed = argparse.Namespace(command="deck", port=0, no_browser=True, once=True)
    code = hive.run(parsed)
    assert code == 2
    assert "CTX-IPC-001" in capsys.readouterr().err
