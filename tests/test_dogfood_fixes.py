"""Tests for dogfood fixes: slash-command noise, fail.Keyring CTX-KEY-006, deck daemon guard."""

from __future__ import annotations

import argparse
import sys
import types
from datetime import UTC, datetime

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


def test_deck_refuses_to_open_local_engine_when_daemon_running(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(hive.daemon, "socket_answers", lambda _path: True)
    parsed = argparse.Namespace(command="deck", port=0, no_browser=True, once=True)
    code = hive.run(parsed)
    assert code == 2
    assert "CTX-ENG-001" in capsys.readouterr().err
