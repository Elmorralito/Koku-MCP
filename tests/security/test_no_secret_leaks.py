"""Secrets planted in every fixture field never reach the database, a log, a pointer, an
output or the file's bytes (ADR-056, docs/v2/06 §2)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.memory.consolidate import consolidate
from koku.memory.ingest import ingest
from koku.memory.link import link
from koku.memory.recall import Query, recall
from koku.memory.store import MemoryStore
from koku.pointers.generator import run
from koku.redact import Redactor
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.sources.cursor import CursorAdapter
from koku.vector.embed import HashingEmbedder
from koku.vector.index import embed_missing
from tests.support import LEAK_PROBES, Corpus

pytestmark = pytest.mark.security

_TEXT_COLUMNS = {
    "mem_sessions": ("external_id", "cwd", "branch", "title"),
    "mem_turns": ("text", "redactions", "locator", "files", "tool"),
    "mem_episodes": ("title", "summary", "files"),
    "mem_pointers": ("subject", "object", "text", "evidence", "model"),
    "mem_links": ("src_id", "dst_id", "basis"),
    "mem_cursors": ("locator", "digest"),
}


def _dump(store: MemoryStore) -> str:
    parts: list[str] = []
    for table, columns in _TEXT_COLUMNS.items():
        for row in store.env.execute(f"SELECT {', '.join(columns)} FROM {table}").fetchall():
            parts.extend(str(value) for value in row)
    return "\n".join(parts)


def test_planted_secrets_never_stored_or_logged(
    store: MemoryStore,
    corpus: Corpus,
    adapters: list,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    counts = ingest(store.env, corpus.root, adapters, redactor=Redactor())
    consolidate(store)
    link(store, corpus.root)
    report = run(store, redactor=Redactor())
    embed_missing(store, HashingEmbedder())
    body = recall(store, Query("deploy token key card email billing"), HashingEmbedder())
    stored = _dump(store)
    outputs = json.dumps(body) + json.dumps(counts) + json.dumps(report.as_dict())
    logs = caplog.text + capsys.readouterr().out + capsys.readouterr().err
    for probe in LEAK_PROBES:
        assert probe not in stored, probe
        assert probe not in outputs, probe
        assert probe not in logs, probe
    assert "[REDACTED:github_token]" in stored
    assert "[REDACTED:private_key]" in stored
    assert counts["redacted:github_token"] >= 1
    for kind in (  # ADR-072 D3: the vendor formats added to the credential stage
        "atlassian_token",
        "launchdarkly_key",
        "databricks_token",
        "docker_token",
        "sentry_dsn",
    ):
        assert counts[f"redacted:{kind}"] >= 1, kind
        assert f"[REDACTED:{kind}]" in stored, kind
    personal = store.env.execute(
        "SELECT count(*) FROM mem_turns WHERE sensitivity = 'personal'"
    ).fetchone()[0]
    assert personal >= 2
    salted = store.env.execute(
        "SELECT count(*) FROM mem_turns WHERE locator LIKE '%salted%'"
    ).fetchone()[0]
    assert salted >= 1


def test_encrypted_file_holds_no_plaintext(tmp_path: Path, corpus: Corpus) -> None:
    engine = Engine(
        tmp_path / "data",
        MemoryKeyStore(),
        sources={
            "claude_code": ClaudeCodeAdapter(corpus.claude),
            "cursor": CursorAdapter(corpus.cursor_user, corpus.cursor_home),
        },
        embedder=HashingEmbedder(),
    )
    env_id = engine.setup(corpus.root, "general", "internal")
    engine.memory_sources(env_id, "claude-code", enabled=True)
    engine.memory_cycle(env_id)
    engine.close()
    for path in (tmp_path / "data").rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            for needle in (
                b"pnpm instead of npm",
                b"invoice PDFs",
                *(p.encode() for p in LEAK_PROBES),
            ):
                assert needle not in data, (path.name, needle)
