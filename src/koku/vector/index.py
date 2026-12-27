"""int8 vector index inside the environment file (ADR-058).

Vectors live in ``mem_vectors`` keyed by (node, encoder). Search is exact cosine in DuckDB with
``list_cosine_similarity`` after hard filters; no extension is needed. Nodes whose text changed
(``text_hash``) or that have no vector for the current encoder are found by :func:`missing`.

Sensitivity handling: node text is read and encoded in memory; only vectors and a hash of the
text are written.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime

from koku.memory.store import MemoryStore, db_time, now_utc
from koku.vector.embed import Embedder, quantize

#: Text of every node that recall can rank, by kind. Tool calls are not embedded.
_NODE_TEXT = """
    SELECT t.id AS node_id, t.text AS text FROM mem_turns t
     WHERE t.kind <> 'tool_call' AND t.text <> ''
    UNION ALL
    SELECT e.id, e.title || ' — ' || e.summary FROM mem_episodes e
     WHERE e.title <> '' OR e.summary <> ''
    UNION ALL
    SELECT p.id, p.text FROM mem_pointers p WHERE p.status NOT IN ('forgotten', 'closure')
"""

BATCH = 64


def text_hash(text: str) -> str:
    """16-hex hash of the text a vector was computed from."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def missing(store: MemoryStore, model_id: str, limit: int = 10_000) -> list[tuple[str, str]]:
    """``(node_id, text)`` of nodes without a current vector for ``model_id``."""
    rows = store.env.execute(
        f"WITH n AS ({_NODE_TEXT}) SELECT n.node_id, n.text FROM n LEFT JOIN mem_vectors v "  # noqa: S608
        "ON v.node_id = n.node_id AND v.model = ? WHERE v.node_id IS NULL "
        "OR v.text_hash <> substr(sha256(n.text), 1, 16) ORDER BY n.node_id LIMIT ?",
        [model_id, limit],
    ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def embed_missing(
    store: MemoryStore,
    embedder: Embedder,
    *,
    limit: int = 10_000,
    should_stop: object = None,
    when: datetime | None = None,
    acquire_write: Callable[[], AbstractContextManager[object]] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, int]:
    """Embed nodes that lack a current vector, in batches. Counts only.

    When ``acquire_write`` is provided, CPU/ONNX encoding runs outside the lock and the write
    lock is acquired only for reading the missing list and committing each quantized batch.
    """
    lock_ctx = acquire_write or nullcontext
    with lock_ctx():
        todo = missing(store, embedder.model_id, limit)
    when = when or now_utc()
    done = 0
    total = len(todo)
    if on_progress is not None:
        on_progress(0, total)
    for start in range(0, total, BATCH):
        if callable(should_stop) and should_stop():
            break
        chunk = todo[start : start + BATCH]
        # Compute vectors outside the vault write lock so interactive callers are not starved.
        vectors = embedder.encode([text[:4000] for _, text in chunk])
        rows = [
            (
                node_id,
                embedder.model_id,
                embedder.dim,
                quantize(vec),
                text_hash(text),
                db_time(when),
            )
            for (node_id, text), vec in zip(chunk, vectors, strict=True)
        ]
        with lock_ctx(), store.env.transaction():
            store.env.executemany(
                "INSERT OR REPLACE INTO mem_vectors VALUES (?, ?, ?, ?, ?, ?)",
                [list(row) for row in rows],
            )
        done += len(chunk)
        if on_progress is not None:
            on_progress(done, total)
    return {"embedded": done, "pending": total - done}


def quantize_query(vec: Sequence[float]) -> list[int]:
    """The query vector in the stored int8 form (cosine is scale-free)."""
    return quantize(vec)


def coverage(store: MemoryStore, model_id: str) -> dict[str, int]:
    """Embedded and not-yet-embedded node counts for ``model_id``."""
    row = store.env.execute(
        f"WITH n AS ({_NODE_TEXT}) SELECT count(*), count(v.node_id) FROM n LEFT JOIN "  # noqa: S608
        "mem_vectors v ON v.node_id = n.node_id AND v.model = ?",
        [model_id],
    ).fetchone()
    total, embedded = (int(row[0]), int(row[1])) if row else (0, 0)
    return {"embedded": embedded, "not_embedded": total - embedded}
