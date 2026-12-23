"""Shared fixtures for the v2 suite (ADR-062). Offline: no network, no model, no real home."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from hypothesis import HealthCheck, settings

import koku.security  # noqa: F401  (import order: security before storage)
from koku.memory.store import MemoryStore, now_utc
from koku.security.keys import generate_data_key
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.sources.cursor import CursorAdapter
from koku.storage.environment import EnvironmentFile
from tests.support import Corpus, materialize

settings.register_profile("ci", derandomize=True, max_examples=200, deadline=None)
settings.register_profile(
    "dev", max_examples=100, suppress_health_check=[HealthCheck.too_slow], deadline=None
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))


@pytest.fixture(autouse=True)
def _private_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep sockets, data and model caches away from the developer's machine."""
    monkeypatch.delenv("KOKU_SOCKET", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    for name in ("KOKU_CLAUDE_PROJECTS", "KOKU_CURSOR_USER", "KOKU_CURSOR_HOME"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_wall_clock_retention(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fixtures are dated 2026: keep retention (365 days by wall clock) from expiring them.

    Retention tests pass their own ``when`` and age, or mark themselves ``retention``.
    """
    if request.node.get_closest_marker("retention") is None:
        monkeypatch.setattr("koku.security.policy.MAX_AGE_DAYS", 0)


@pytest.fixture
def corpus(tmp_path: Path) -> Corpus:
    return materialize(tmp_path / "home")


@pytest.fixture
def adapters(corpus: Corpus) -> list[object]:
    return [
        ClaudeCodeAdapter(corpus.claude),
        CursorAdapter(corpus.cursor_user, corpus.cursor_home),
    ]


@pytest.fixture
def env(tmp_path: Path) -> Iterator[EnvironmentFile]:
    handle = EnvironmentFile.create(tmp_path / "env" / "env.duckdb", generate_data_key())
    try:
        yield handle
    finally:
        handle.close()


@pytest.fixture
def store(env: EnvironmentFile, corpus: Corpus) -> MemoryStore:
    """A store with both sources opted in for the corpus root."""
    mem = MemoryStore(env)
    with env.transaction():
        for source in ("claude_code", "cursor"):
            mem.set_source(source, enabled=True, root=str(corpus.root), when=now_utc())
    return mem
