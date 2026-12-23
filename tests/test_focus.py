"""A focused mine reads stored sessions and calls no model."""

from __future__ import annotations

import pytest

from koku.engine.errors import EngineError
from koku.memory.consolidate import consolidate
from koku.memory.store import MemoryStore, StoredTurn, now_utc
from koku.mining.focus import mine
from koku.redact import Redactor


def _turn(session: str, role: str, text: str, key: str) -> StoredTurn:
    when = now_utc()
    return StoredTurn(
        id=f"TU-{key}",
        session_id=session,
        role=role,
        kind="text",
        text=text,
        redactions={},
        raw_hash=f"hash-{key}",
        locator={"file": "session", "line": 1},
        at=when,
        files=(),
        tool="",
        sensitivity="internal",
    )


def test_a_focus_mines_sessions_and_reports_sources_that_are_not_connected(
    store: MemoryStore,
) -> None:
    when = now_utc()
    store.put_session(
        "S-focus",
        source="claude_code",
        external_id="ext",
        cwd="/work",
        branch="main",
        title="vectors",
        sensitivity="internal",
        when=when,
    )
    store.put_turns(
        [
            _turn(
                "S-focus",
                "assistant",
                "DuckDB is better because it is already encrypted.",
                "a",
            ),
            _turn("S-focus", "user", "Let's go with DuckDB for the vectors.", "b"),
        ],
        when,
    )
    consolidate(store)
    report = mine(
        store,
        Redactor(),
        "We keep vectors in encrypted DuckDB.",
        ["sessions", "jira"],
        when,
    )
    assert report["tokens"] == 0
    assert report["model_calls"] == 0
    assert report["mined"] == ["sessions"]
    assert report["unavailable"] == ["jira"]
    assert report["episodes"] >= 1
    assert report["questions"] >= 1
    assert "20,000" in str(report["warning"])


def test_an_unknown_source_is_refused(store: MemoryStore) -> None:
    with pytest.raises(EngineError, match="CTX-QRY-002"):
        mine(store, Redactor(), "We keep vectors in encrypted DuckDB.", ["email"], now_utc())


def test_a_thin_insight_mines_nothing(store: MemoryStore) -> None:
    report = mine(store, Redactor(), "yes please", ["sessions"], now_utc())
    assert report["thin"] is True
    assert report["episodes"] == 0
    assert report["tokens"] == 0
