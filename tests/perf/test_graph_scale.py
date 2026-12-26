"""The explorer's views on a 100k-turn environment (ADR-071 "scale"). Opt-in:
``KOKU_PERF=1 poetry run pytest tests/perf/test_graph_scale.py -s``.

Shape: 500 sessions of 200 turns over a year, 10 episodes each (5,000), one pointer per two
episodes (2,500, some superseded), ``touched`` links to 300 files and ``next``/``same_thread``
links. Every view must answer within :data:`BUDGET_MS` and stay within its node cap.
"""

from __future__ import annotations

import json
import os
import random
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from koku.memory import graph
from koku.memory.recall import Query, recall
from koku.memory.store import MemoryStore
from koku.vector.embed import HashingEmbedder

pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(not os.environ.get("KOKU_PERF"), reason="set KOKU_PERF=1"),
]
BUDGET_MS = 1500.0
WORDS = ("invoice", "storage", "retention", "frontend", "bun", "pnpm", "logger", "deploy", "cache")
KINDS = ("decision", "preference", "correction", "open_thread", "who_decided", "domain_fact")


def _fill(store: MemoryStore, turns: int) -> None:
    rng = random.Random(7)
    t0 = datetime(2025, 11, 1)
    db = store.env._db
    per_session, per_episode = 200, 20
    sessions = turns // per_session
    db.executemany(
        "INSERT INTO mem_sessions VALUES "
        "(?, ?, ?, '/r', '', ?, ?, ?, ?, 'internal', 'active', now())",
        [
            (
                f"SE-{s:06d}",
                "claude_code" if s % 3 else "cursor",
                f"x{s}",
                f"session {s}",
                t0 + timedelta(hours=17 * s),
                t0 + timedelta(hours=17 * s + 3),
                per_session,
            )
            for s in range(sessions)
        ],
    )
    db.executemany(
        "INSERT INTO mem_turns VALUES (?, ?, ?, ?, 'text', ?, '{}', ?, '{}', ?, '[]', '', "
        "'internal', ?, now())",
        [
            (
                f"TU-{i:08d}",
                f"SE-{i // per_session:06d}",
                i % per_session,
                "user" if i % 2 else "assistant",
                " ".join(rng.choices(WORDS, k=14)),
                f"h{i}",
                t0 + timedelta(hours=17 * (i // per_session), seconds=i % per_session),
                f"EP-{i // per_episode:07d}",
            )
            for i in range(turns)
        ],
    )
    episodes = turns // per_episode
    db.executemany(
        "INSERT INTO mem_episodes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'internal', 'active', "
        "'v', now())",
        [
            (
                f"EP-{e:07d}",
                f"SE-{e * per_episode // per_session:06d}",
                (e * per_episode) % per_session,
                (e * per_episode) % per_session + per_episode - 1,
                t0 + timedelta(hours=17 * (e * per_episode // per_session), minutes=e % 10),
                t0 + timedelta(hours=17 * (e * per_episode // per_session), minutes=e % 10 + 9),
                f"episode {e} about {rng.choice(WORDS)}",
                " ".join(rng.choices(WORDS, k=20)),
                json.dumps([f"/r/src/file{rng.randrange(300)}.py"]),
            )
            for e in range(episodes)
        ],
    )
    links = []
    for e in range(episodes):
        links.append((f"EP-{e:07d}", f"path:src/file{(e * 7) % 300}.py", "touched", 1.0))
        if (e + 1) % (per_session // per_episode):
            links.append((f"EP-{e:07d}", f"EP-{e + 1:07d}", "next", 1.0))
        if e > 15 and e % 5 == 0:
            links.append((f"EP-{e - 15:07d}", f"EP-{e:07d}", "same_thread", 0.4))
    db.executemany("INSERT INTO mem_links VALUES (?, ?, ?, ?, '{}', now())", links)
    pointers = []
    for p in range(episodes // 2):
        turn = p * 2 * per_episode
        superseded = p % 10 == 0 and p + 1 < episodes // 2
        pointers.append(
            (
                f"PT-{p:07d}",
                KINDS[p % len(KINDS)],
                "subject",
                "object",
                f"pointer {p}: " + " ".join(rng.choices(WORDS, k=8)),
                "+",
                rng.random(),
                0.5 + rng.random() / 2,
                "T0",
                "rules",
                "v",
                json.dumps(
                    [
                        {
                            "node_id": f"TU-{turn:08d}",
                            "raw_hash": "",
                            "session": f"SE-{turn // per_session:06d}",
                            "role": "user",
                        }
                    ]
                ),
                f"k{p}",
                t0 + timedelta(hours=17 * (turn // per_session)),
                "superseded" if superseded else "active",
                f"PT-{p + 1:07d}" if superseded else None,
            )
        )
    db.executemany(
        "INSERT INTO mem_pointers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, "
        "NULL, 'internal', now(), now(), NULL, NULL)",
        pointers,
    )


def _timed(label: str, call: object, timings: dict[str, float]) -> dict[str, object]:
    started = time.perf_counter()
    body = call()  # type: ignore[operator]
    timings[label] = (time.perf_counter() - started) * 1000
    return body  # type: ignore[no-any-return]


def test_views_answer_fast_at_100k_turns(store: MemoryStore, tmp_path: Path) -> None:
    n = int(os.environ.get("KOKU_PERF_TURNS", "100000"))
    started = time.perf_counter()
    _fill(store, n)
    load_s = time.perf_counter() - started
    root = Path("/r")
    every = graph.Filters()
    timings: dict[str, float] = {}
    over = _timed("overview", lambda: graph.overview(store, root, every), timings)
    source = _timed(
        "source", lambda: graph.view(store, root, "source", "claude_code", every), timings
    )
    session = _timed(
        "session", lambda: graph.view(store, root, "session", "SE-000250", every), timings
    )
    episode = _timed(
        "episode", lambda: graph.view(store, root, "episode", "EP-0002500", every), timings
    )
    kind = _timed("kind", lambda: graph.view(store, root, "kind", "decision", every), timings)
    widest = _timed(
        "kind@1000",
        lambda: graph.view(store, root, "kind", "decision", every, limit=graph.MAX_LIMIT),
        timings,
    )
    files = _timed(
        "file", lambda: graph.view(store, root, "file", "path:src/file7.py", every), timings
    )
    line = _timed("timeline", lambda: graph.timeline(store, every, bucket="week"), timings)
    near = _timed(
        "neighbors(pointer)", lambda: graph.neighbors(store, root, "PT-0000100", every), timings
    )
    _timed("detail(pointer)", lambda: graph.detail(store, root, "PT-0000100"), timings)
    _timed("detail(episode)", lambda: graph.detail(store, root, "EP-0002500"), timings)
    _timed(
        "explain recall",
        lambda: recall(store, Query("bun frontend deploy"), HashingEmbedder(), explain=True),
        timings,
    )
    for body in (over, source, session, episode, kind, widest, files, near):
        assert int(body["shown"]) <= int(body["limit"]) + 1  # +1: the cluster that holds the rest
    assert int(kind["folded"]) > 0  # 417 decision pointers do not fit in 300
    assert line["buckets"]
    report = " ".join(f"{k}={v:.0f}ms" for k, v in timings.items())
    print(f"\nturns={n} load_s={load_s:.1f} {report}")
    slow = {k: round(v) for k, v in timings.items() if v > BUDGET_MS}
    assert not slow, slow
