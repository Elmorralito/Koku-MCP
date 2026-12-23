"""Recall latency at 100k turns through the engine: direct, service layer, and IPC (ADR-068).

``test_recall_scale.py`` times ``memory.recall`` alone. This test times the same queries on the
same corpus three ways, so the cost the service layer and the socket add is visible: the
function, ``Engine.memory_recall`` (lock, handle cache, encoder lookup, ``brain``), and a
``SocketClient`` call to an ``EngineServer`` (JSON-RPC over the Unix socket). Target: p95 at or
under 400 ms on every path (docs/v2/08 §9). Opt-in:
``KOKU_PERF=1 poetry run pytest tests/perf -s``.
"""

from __future__ import annotations

import os
import random
import statistics
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from koku.engine.client import SocketClient
from koku.engine.ipc import EngineServer
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.memory.recall import Query, recall
from koku.memory.store import MemoryStore, now_utc
from koku.storage.environment import EnvironmentFile
from koku.vector.embed import HashingEmbedder
from koku.vector.index import embed_missing
from tests.perf.test_recall_scale import WORDS

pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(not os.environ.get("KOKU_PERF"), reason="set KOKU_PERF=1"),
]

TARGET_MS = 400
QUERIES = 30


def _load(env: EnvironmentFile, root: Path, n: int) -> None:
    """``n`` synthetic turns in one session, opted in and embedded with the hashing encoder."""
    rng = random.Random(3)
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    store = MemoryStore(env)
    with env.transaction():
        store.set_source("claude_code", enabled=True, root=str(root), when=now_utc())
        env.execute(
            "INSERT INTO mem_sessions VALUES ('SE-p', 'claude_code', 'p', ?, '', 'perf', "
            "NULL, NULL, 0, 'internal', 'active', now())",
            [str(root)],
        )
        env.executemany(
            "INSERT INTO mem_turns VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, now())",
            (
                (
                    f"TU-{i:08d}",
                    "SE-p",
                    i,
                    "user" if i % 2 else "assistant",
                    "text",
                    " ".join(rng.choices(WORDS, k=18)),
                    "{}",
                    f"h{i}",
                    "{}",
                    (t0 + timedelta(minutes=i)).replace(tzinfo=None),
                    "[]",
                    "",
                    "internal",
                )
                for i in range(n)
            ),
        )
    embed_missing(store, HashingEmbedder(), limit=n)


def _time(call: Callable[[str], object], queries: list[str]) -> tuple[float, float]:
    """p50 and p95 in milliseconds, after one warm-up call."""
    call(queries[0])
    latencies = []
    for query in queries:
        begin = time.perf_counter()
        call(query)
        latencies.append((time.perf_counter() - begin) * 1000)
    latencies.sort()
    return statistics.median(latencies), latencies[int(0.95 * len(latencies)) - 1]


def test_recall_p95_through_the_engine(tmp_path: Path) -> None:
    n = int(os.environ.get("KOKU_PERF_TURNS", "100000"))
    root = tmp_path / "project"
    root.mkdir()
    engine = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    socket = Path(f"/tmp/koku-perf-{os.getpid()}.sock")
    server = EngineServer(engine, socket)
    try:
        env_id = engine.setup(root, "general", "internal")
        engine.handles.with_env(env_id, lambda env: _load(env, root, n))
        rng = random.Random(7)
        queries = [" ".join(rng.choices(WORDS, k=4)) for _ in range(QUERIES)]

        def direct(query: str) -> object:
            return engine.handles.with_env(
                env_id, lambda env: recall(MemoryStore(env), Query(query), HashingEmbedder())
            )

        server.start()
        client = SocketClient(socket)
        paths = {
            "direct": direct,
            "engine": lambda query: engine.memory_recall(env_id, query),
            "ipc": lambda query: client.memory_recall(env_id, query),
        }
        found = {name: _time(call, queries) for name, call in paths.items()}
        # The three paths answer the same question the same way; only the cost differs.
        nodes = client.memory_recall(env_id, queries[0])["nodes"]
        assert nodes, "recall returned no nodes"
        assert nodes == engine.memory_recall(env_id, queries[0])["nodes"]
    finally:
        server.close()
        engine.close()
    print(
        f"\nturns={n} "
        + " ".join(f"{name}: p50={p50:.0f}ms p95={p95:.0f}ms" for name, (p50, p95) in found.items())
    )
    for name, (_p50, p95) in found.items():
        assert p95 <= TARGET_MS, f"{name} p95 {p95:.0f} ms is over {TARGET_MS} ms"
