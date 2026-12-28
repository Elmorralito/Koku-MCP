"""The engine's memory operations (docs/v2/04-architecture.md, docs/v2/05-contracts.md §2).

Each function takes an open environment file and does one IPC method's work; the engine wraps
them with its lock, its interactive marker and its file handles. The background ``cycle`` runs
the ingest pipeline at idle: ingest → consolidate → link → embed → pointers → decay.

Sensitivity handling: results of ``recall``, ``pointers`` and ``get`` hold redacted user content
and must not be logged; every other result holds counts and ids only.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import timedelta
from pathlib import Path

from koku.engine.errors import EngineError
from koku.memory import consolidate as consolidation
from koku.memory import decay, ids, teach
from koku.memory.ingest import ingest
from koku.memory.link import link
from koku.memory.recall import KINDS, Query, Reranker, parse_when, recall
from koku.memory.settings import MemorySettings, machine_age, memory_settings
from koku.memory.store import CONTENT_POLICY, MemoryStore, now_utc
from koku.memory.text import clip, estimate_tokens
from koku.pointers.generator import Budget, ModelFor
from koku.pointers.generator import run as run_pointers
from koku.redact.redactor import for_home
from koku.security import policy
from koku.sources.antigravity import AntigravityAdapter
from koku.sources.base import SOURCES, Adapter, expand, sha256_hex
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.sources.copilot_cli import CopilotCliAdapter
from koku.sources.cursor import CursorAdapter, connect_ro
from koku.sources.gemini_cli import GeminiCliAdapter
from koku.storage.environment import EnvironmentFile
from koku.vector.embed import Embedder
from koku.vector.index import embed_missing

__all__ = ["machine_age", "memory_settings"]

SOURCE_ALIASES = {
    "claude-code": "claude_code",
    "claude_code": "claude_code",
    "cursor": "cursor",
    "gemini": "gemini_cli",
    "gemini-cli": "gemini_cli",
    "gemini_cli": "gemini_cli",
    "copilot": "copilot_cli",
    "copilot-cli": "copilot_cli",
    "copilot_cli": "copilot_cli",
    "antigravity": "antigravity",
}


def default_adapters() -> dict[str, Adapter]:
    """Adapters on the user's real locations.

    ``KOKU_CLAUDE_PROJECTS``, ``KOKU_CURSOR_USER``, ``KOKU_CURSOR_HOME``,
    ``KOKU_GEMINI_SESSIONS``, ``KOKU_COPILOT_SESSIONS``, and ``KOKU_ANTIGRAVITY_BRAIN`` override
    them (tests, throwaway engines).
    """
    claude = os.environ.get("KOKU_CLAUDE_PROJECTS")
    cursor_user = os.environ.get("KOKU_CURSOR_USER")
    cursor_home = os.environ.get("KOKU_CURSOR_HOME")
    gemini = os.environ.get("KOKU_GEMINI_SESSIONS")
    copilot = os.environ.get("KOKU_COPILOT_SESSIONS")
    antigravity = os.environ.get("KOKU_ANTIGRAVITY_BRAIN")
    return {
        "claude_code": ClaudeCodeAdapter(Path(claude) if claude else None),
        "cursor": CursorAdapter(
            Path(cursor_user) if cursor_user else None, Path(cursor_home) if cursor_home else None
        ),
        "gemini_cli": GeminiCliAdapter(Path(gemini) if gemini else None),
        "copilot_cli": CopilotCliAdapter(Path(copilot) if copilot else None),
        "antigravity": AntigravityAdapter(Path(antigravity) if antigravity else None),
    }


def source_name(value: str) -> str:
    """Canonical source name, or ``CTX-MEM-103``."""
    name = SOURCE_ALIASES.get(value.strip().lower())
    if name is None or name not in SOURCES:
        raise EngineError("CTX-MEM-103")
    return name


def set_source(
    env: EnvironmentFile, root: Path, source: str, *, enabled: bool, forget: bool = False
) -> dict[str, object]:
    """Opt a source in or out for this environment (CLI only, ADR-057)."""
    store = MemoryStore(env)
    name = source_name(source)
    with env.transaction():
        store.set_source(name, enabled=enabled, root=str(root), when=now_utc())
        dropped = 0
        if not enabled and forget:
            dropped = _drop_source(env, name)
    return {"source": name, "enabled": enabled, "rows_dropped": dropped}


def _drop_source(env: EnvironmentFile, source: str) -> int:
    sessions = [
        str(r[0])
        for r in env.execute("SELECT id FROM mem_sessions WHERE source = ?", [source]).fetchall()
    ]
    if not sessions:
        return 0
    turns = [
        str(r[0])
        for r in env.execute(
            "SELECT id FROM mem_turns WHERE list_contains(?, session_id)", [sessions]
        ).fetchall()
    ]
    episodes = [
        str(r[0])
        for r in env.execute(
            "SELECT id FROM mem_episodes WHERE list_contains(?, session_id)", [sessions]
        ).fetchall()
    ]
    nodes = turns + episodes
    env.execute("DELETE FROM mem_vectors WHERE list_contains(?, node_id)", [nodes])
    env.execute(
        "DELETE FROM mem_links WHERE list_contains(?, src_id) OR list_contains(?, dst_id)",
        [nodes, nodes],
    )
    env.execute("DELETE FROM mem_turns WHERE list_contains(?, session_id)", [sessions])
    env.execute("DELETE FROM mem_episodes WHERE list_contains(?, session_id)", [sessions])
    env.execute("DELETE FROM mem_sessions WHERE source = ?", [source])
    env.execute("DELETE FROM mem_cursors WHERE source = ?", [source])
    store = MemoryStore(env)
    gone = set(turns)
    dropped: list[str] = []
    for pointer in store.pointers(
        statuses=("active", "superseded", "decayed", "closure", "deactivated", "merged")
    ):
        # Pointer text quotes its evidence: one dropped turn means the pointer goes too.
        if not any(e["node_id"] in gone for e in pointer.evidence):
            continue
        pointer.status, pointer.text, pointer.valid_to = "forgotten", "", now_utc()
        pointer.subject, pointer.object = "", ""
        store.put_pointer(pointer, now_utc())
        dropped.append(pointer.id)
    if dropped:
        env.execute("DELETE FROM mem_vectors WHERE list_contains(?, node_id)", [dropped])
    # The teaching log held the words too (ADR-069 §7; audit 2026-11-17).
    teach.scrub_forgotten(env, deleted=[*turns, *episodes, *sessions])
    return len(turns)


def cycle(
    env: EnvironmentFile,
    root: Path,
    adapters: Mapping[str, Adapter],
    embedder: Embedder,
    *,
    sensitivity: str,
    model_for: ModelFor | None = None,
    settings: MemorySettings | None = None,
    only: str = "",
    pointers: bool = True,
    should_stop: Callable[[], bool] | None = None,
    extra: tuple[Path, ...] = (),
    on_stage: Callable[[str], None] | None = None,
    on_embed_progress: Callable[[int, int], None] | None = None,
) -> dict[str, object]:
    """One pass of the memory pipeline. Counts only."""
    settings = settings or memory_settings(root)
    store = MemoryStore(env)
    if not store.enabled_sources():
        return {"skipped": "no source opted in"}
    redactor = for_home()
    result: dict[str, object] = {}
    timings: dict[str, int] = {}  # milliseconds per stage; counts, no content
    result["timings_ms"] = timings
    clock = time.perf_counter()

    def lap(stage: str) -> None:
        nonlocal clock
        now = time.perf_counter()
        timings[stage] = round((now - clock) * 1000)
        clock = now

    def mark(stage: str) -> None:
        if on_stage is not None:
            on_stage(stage)

    mark("ingest")
    result["ingest"] = ingest(
        env,
        root,
        adapters.values(),
        redactor=redactor,
        sensitivity=sensitivity,
        only=only,
        should_stop=should_stop,
        extra=extra,
    )
    lap("ingest")
    mark("consolidate")
    result["consolidate"] = consolidation.consolidate(
        store, idle_gap=timedelta(minutes=settings.idle_gap_minutes), should_stop=should_stop
    )
    lap("consolidate")
    if should_stop is not None and should_stop():
        # An interactive request is waiting: links, pointers and vectors follow next tick.
        result["deferred"] = True
        return result
    mark("link")
    result["link"] = link(store, root, should_stop=should_stop)
    lap("link")
    if pointers:
        mark("pointers")
        report = run_pointers(
            store,
            redactor=redactor,
            model_for=model_for,
            budget=Budget(run=settings.budget_run, day=settings.budget_day),
            should_stop=should_stop,
        )
        result["pointers"] = report.as_dict()
        lap("pointers")
    mark("embed")
    result["embed"] = embed_missing(
        store, embedder, should_stop=should_stop, on_progress=on_embed_progress
    )
    lap("embed")
    mark("decay")
    result["decay"] = decay.apply(store)
    lap("decay")
    expired, sessions = decay.expire(store, settings.max_age_days, should_stop=should_stop)
    if sessions:
        teach.record_forget(env, sessions, actor="retention")
        env.checkpoint()  # fold the write-ahead log, so the expired text is not left in it
    result["retention"] = expired
    lap("retention")
    return result


def recall_memory(
    env: EnvironmentFile,
    embedder: Embedder | None,
    *,
    query: str,
    budget: int,
    since: str = "",
    until: str = "",
    kinds: Sequence[str] = (),
    sources: Sequence[str] = (),
    explain: bool = False,
    reranker: Reranker | None = None,
) -> dict[str, object]:
    """``memory.recall`` (05-contracts §1.1); with ``explain``, the ranking factors too."""
    if not query.strip():
        raise EngineError("CTX-MEM-102")
    store = MemoryStore(env)
    if not store.enabled_sources() and not store.counts().get("turns"):
        raise EngineError("CTX-MEM-101")
    # A filter that cannot be applied is an error, never a silently wider search.
    if any(kind not in KINDS for kind in kinds):
        raise EngineError("CTX-MEM-104")
    start, end = parse_when(since), parse_when(until, end=True)
    if (since.strip() and start is None) or (until.strip() and end is None):
        raise EngineError("CTX-MEM-104")
    q = Query(
        text=query[:2000],
        budget=max(200, min(int(budget), 8000)),
        since=start,
        until=end,
        kinds=tuple(kinds),
        sources=tuple(source_name(s) for s in sources),
    )
    return recall(store, q, embedder, explain=explain, reranker=reranker)


def list_pointers(
    env: EnvironmentFile,
    embedder: Embedder | None,
    *,
    kind: str = "",
    topic: str = "",
    budget: int = 800,
    include_history: bool = False,
) -> dict[str, object]:
    """``memory.pointers`` (05-contracts §1.2)."""
    store = MemoryStore(env)
    if topic.strip():
        q = Query(
            text=topic,
            budget=budget,
            kinds=("pointer", "preference"),
            include_history=include_history,
        )
        body = recall(store, q, embedder)
        if kind:
            nodes = body.get("nodes")
            body["nodes"] = (
                [n for n in nodes if isinstance(n, dict) and n.get("kind") == kind]
                if isinstance(nodes, list)
                else []
            )
        return body
    statuses = ("active", "superseded", "decayed") if include_history else ("active",)
    limit = int(max(200, min(budget, 8000)) * 0.9)
    used = 0
    lines: list[dict[str, object]] = []
    for p in store.pointers(statuses=statuses, kind=kind):
        if not policy.recallable(p.sensitivity):
            continue  # a sealed pointer is listed only in its own scope (ADR-072 D1)
        line: dict[str, object] = {
            "id": p.id,
            "kind": p.kind,
            "text": p.text,
            "status": p.status,
            "at": p.valid_from.date().isoformat() if p.valid_from else None,
            "trust": round(p.trust, 3),
            "strength": round(p.strength, 3),
            "evidence": [e["node_id"] for e in p.evidence],
            "origin": "quotes_assistant" if p.quotes_assistant else "user_words",
        }
        if p.valid_to is not None:
            line["valid_to"] = p.valid_to.date().isoformat()
        cost = estimate_tokens(p.text) + 18
        if used + cost > limit:
            break
        lines.append(line)
        used += cost
    return {
        "resultType": "complete",
        "nodes": lines,
        "tokens": used,
        "content_policy": CONTENT_POLICY,
    }


def get_node(  # noqa: PLR0911, PLR0912
    env: EnvironmentFile, node_id: str, level: str = "node"
) -> dict[str, object]:
    """``memory.get`` (05-contracts §1.3). Raises ``CTX-QRY-001`` for an unknown id."""
    store = MemoryStore(env)
    if node_id.startswith("TU-"):
        turn = store.turns([node_id]).get(node_id)
        if turn is None:
            raise EngineError("CTX-QRY-001")
        if not policy.recallable(turn.sensitivity):
            return _withheld_node(turn.id, "turn")
        body: dict[str, object] = {
            "id": turn.id,
            "kind": "turn",
            "role": turn.role,
            "text": turn.text,
            "at": turn.at.isoformat() if turn.at else None,
            "session": turn.session_id,
            "files": list(turn.files),
        }
        if level == "context":
            around = [t for t in store.turns_of(turn.session_id) if abs(t.seq - turn.seq) <= 3]
            body["context"] = [_turn_view(t) for t in around]
        return body
    if node_id.startswith("EP-"):
        found = store.episodes([node_id])
        if not found:
            raise EngineError("CTX-QRY-001")
        ep = found[0]
        if not policy.recallable(ep.sensitivity):
            return _withheld_node(ep.id, "episode")
        body = {
            "id": ep.id,
            "kind": "episode",
            "title": ep.title,
            "summary": ep.summary,
            "session": ep.session_id,
            "files": list(ep.files),
            "started_at": ep.started_at.isoformat() if ep.started_at else None,
            "ended_at": ep.ended_at.isoformat() if ep.ended_at else None,
            "links": [
                {"to": dst if src == ep.id else src, "type": kind, "weight": round(w, 3)}
                for src, dst, kind, w in store.links_from([ep.id])[:25]
            ],
        }
        if level in ("context", "evidence"):
            body["turns"] = [
                _turn_view(t)
                for t in store.turns_of(ep.session_id)
                if ep.first_seq <= t.seq <= ep.last_seq and t.kind != "tool_call"
            ][:60]
        return body
    if node_id.startswith(("PT-", "PF-")):
        found_p = store.pointers(ids=[node_id])
        if not found_p:
            raise EngineError("CTX-QRY-001")
        p = found_p[0]
        if not policy.recallable(p.sensitivity):
            return _withheld_node(p.id, p.kind)
        body = {
            "id": p.id,
            "kind": p.kind,
            "text": p.text,
            "status": p.status,
            "trust": p.trust,
            "strength": p.strength,
            "tier": p.tier,
            "model": p.model,
            "valid_from": p.valid_from.isoformat() if p.valid_from else None,
            "valid_to": p.valid_to.isoformat() if p.valid_to else None,
            "superseded_by": p.superseded_by,
            "evidence": [e["node_id"] for e in p.evidence],
        }
        if level in ("evidence", "context"):
            turns = store.turns(e["node_id"] for e in p.evidence)
            body["evidence_turns"] = [_turn_view(t) for t in turns.values()]
        return body
    if node_id.startswith("SE-"):
        meta = store.session_meta([node_id]).get(node_id)
        if meta is None:
            raise EngineError("CTX-QRY-001")
        label = env.execute(
            "SELECT sensitivity FROM mem_sessions WHERE id = ?", [node_id]
        ).fetchone()
        if not policy.recallable(str(label[0]) if label else ""):
            return _withheld_node(node_id, "session")  # its title and folder are its words
        return {
            "id": node_id,
            "kind": "session",
            **{k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in meta.items()},
        }
    raise EngineError("CTX-QRY-001")


def _withheld_node(node_id: str, kind: str) -> dict[str, object]:
    """What ``ctx_get`` returns for a node its label keeps out of recall: no text at all."""
    return {"id": node_id, "kind": kind, "withheld": True, "text": ""}


def _turn_view(t: object) -> dict[str, object]:
    shown = policy.recallable(str(getattr(t, "sensitivity", "")))  # unknown: withheld
    return {
        "id": getattr(t, "id"),  # noqa: B009
        "role": getattr(t, "role"),  # noqa: B009
        "kind": getattr(t, "kind"),  # noqa: B009
        "text": clip(str(getattr(t, "text")), 600) if shown else "",  # noqa: B009
        "at": t.at.isoformat() if getattr(t, "at", None) else None,  # type: ignore[attr-defined]
    }


def status(env: EnvironmentFile, embedder: Embedder | None) -> dict[str, object]:
    """``memory.status``: counts, sources, cursors and budget. No text."""
    store = MemoryStore(env)
    sources = {
        name: {"enabled": enabled, "opted_in_at": when.isoformat() if when else None}
        for name, (enabled, _root, when) in store.sources().items()
    }
    cursors = {
        str(r[0]): int(r[1])
        for r in env.execute("SELECT source, count(*) FROM mem_cursors GROUP BY 1").fetchall()
    }
    body: dict[str, object] = {
        "sources": sources,
        "cursors": cursors,
        "counts": store.counts(),
        "tokens_today": store.tokens_used(now_utc().date()),
        "encoder": embedder.model_id if embedder is not None else "fts-only",
    }
    return body


def forget(env: EnvironmentFile, node_id: str, reason: str) -> dict[str, object]:
    """``admin.forget`` (CLI only, ADR-059)."""
    if not ids.is_memory_id(node_id):
        raise EngineError("CTX-QRY-001")
    result: dict[str, object] = dict(decay.forget(MemoryStore(env), node_id, reason or "user"))
    # Logged by id only; the teaching log loses the forgotten words too (ADR-069 §7).
    teach.record_forget(env, node_id)
    env.checkpoint()  # fold the write-ahead log, so the forgotten text is not left in it
    return result


def verify(env: EnvironmentFile, limit: int = 200) -> dict[str, int]:
    """``admin.memory_verify``: re-read sources and compare raw-span hashes. Counts only.

    Turns: the newest ``limit`` are re-read from their source (``verified``, ``changed``,
    ``unreachable``; legacy Cursor chat tabs are ``unverifiable``: their span is re-serialized
    JSON, not source bytes). Pointers: every evidence entry must still match its turn's hash
    and the turn must not be forgotten (``pointer_evidence_ok`` / ``pointer_evidence_stale``).
    """
    rows = env.execute(
        "SELECT raw_hash, locator FROM mem_turns WHERE text <> '' ORDER BY created_at DESC LIMIT ?",
        [limit],
    ).fetchall()
    salt_row = env.execute("SELECT salt FROM mem_salt WHERE id = 1").fetchone()
    salt = str(salt_row[0]) if salt_row else ""
    counts = {
        "verified": 0,
        "changed": 0,
        "unreachable": 0,
        "unverifiable": 0,
        "pointer_evidence_ok": 0,
        "pointer_evidence_stale": 0,
    }
    cache: dict[str, bytes] = {}
    for raw_hash, locator_text in rows:
        locator = json.loads(locator_text)
        if str(locator.get("db", "")).startswith("cursor-ws"):
            counts["unverifiable"] += 1
            continue
        raw = _reread(locator, cache)
        if raw is None:
            counts["unreachable"] += 1
            continue
        digest = sha256_hex(raw)
        if locator.get("salted"):
            digest = sha256_hex((salt + digest).encode("ascii"))
        counts["verified" if digest == raw_hash else "changed"] += 1
    current = {
        str(r[0]): str(r[1])
        for r in env.execute("SELECT id, raw_hash FROM mem_turns WHERE text <> ''").fetchall()
    }
    for pointer in MemoryStore(env).pointers():
        for entry in pointer.evidence:
            if entry.get("role") == "human":  # cites the teaching log (ADR-069), not a turn
                continue
            fresh = current.get(entry["node_id"]) == entry.get("raw_hash")
            counts["pointer_evidence_ok" if fresh else "pointer_evidence_stale"] += 1
    return counts


def _reread(locator: Mapping[str, object], cache: dict[str, bytes]) -> bytes | None:  # noqa: PLR0911
    path = locator.get("path")
    if isinstance(path, str):
        offset = locator.get("offset")
        if not isinstance(offset, int):
            return None
        try:
            with expand(path).open("rb") as handle:
                handle.seek(offset)
                line = handle.readline()
        except OSError:
            return None
        return line.rstrip(b"\r\n") or None
    key = locator.get("key")
    if locator.get("db") == "cursor-global" and isinstance(key, str):
        db = _cursor_global()
        try:
            connection = connect_ro(db)
            try:
                row = connection.execute(
                    "SELECT value FROM cursorDiskKV WHERE key = ?", [key]
                ).fetchone()
            finally:
                connection.close()
        except Exception:
            return None
        if row is None or row[0] is None:
            return None
        value = row[0]
        return value if isinstance(value, bytes) else str(value).encode("utf-8")
    return None


def _cursor_global() -> Path:
    user = os.environ.get("KOKU_CURSOR_USER")
    from koku.sources.cursor import default_user_dir  # noqa: PLC0415

    base = Path(user) if user else default_user_dir()
    return base / "globalStorage" / "state.vscdb"
