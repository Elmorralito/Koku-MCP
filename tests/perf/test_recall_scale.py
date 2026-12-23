"""Recall latency at 100k turns with the hashing encoder (docs/v2/04 §7). Opt-in:
``KOKU_PERF=1 poetry run pytest tests/perf -s``."""

from __future__ import annotations

import os
import random
import statistics
import time
from datetime import UTC, datetime, timedelta

import pytest

from koku.memory.recall import Query, recall
from koku.memory.store import MemoryStore
from koku.vector.embed import HashingEmbedder
from koku.vector.index import embed_missing

pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(not os.environ.get("KOKU_PERF"), reason="set KOKU_PERF=1"),
]
WORDS = (
    "invoice",
    "storage",
    "blob",
    "encryption",
    "retention",
    "frontend",
    "bun",
    "pnpm",
    "logger",
    "tabs",
    "makefile",
    "currency",
    "rounding",
    "totals",
    "audit",
    "tax",
    "deploy",
    "pipeline",
    "cache",
    "vector",
    "duckdb",
    "budget",
    "token",
    "pointer",
    "episode",
    "session",
    "cursor",
    "claude",
    "review",
    "schema",
    "migration",
    "index",
    "latency",
)


def test_recall_p95_at_100k(store: MemoryStore) -> None:
    n = int(os.environ.get("KOKU_PERF_TURNS", "100000"))
    rng = random.Random(3)
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    env = store.env
    env.execute(
        "INSERT INTO mem_sessions VALUES ('SE-p', 'claude_code', 'p', '/r', '', 'perf', "
        "NULL, NULL, 0, 'internal', 'active', now())"
    )
    rows = [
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
    ]
    env._db.executemany(
        "INSERT INTO mem_turns VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, now())", rows
    )
    started = time.perf_counter()
    embed_missing(store, HashingEmbedder(), limit=n)
    embed_s = time.perf_counter() - started
    latencies = []
    for _ in range(30):
        q = " ".join(rng.choices(WORDS, k=4))
        begin = time.perf_counter()
        recall(store, Query(q), HashingEmbedder())
        latencies.append((time.perf_counter() - begin) * 1000)
    latencies.sort()
    p95 = latencies[int(0.95 * len(latencies)) - 1]
    print(
        f"\nturns={n} embed_s={embed_s:.1f} p50={statistics.median(latencies):.0f}ms "
        f"p95={p95:.0f}ms"
    )
    assert p95 < 2000
