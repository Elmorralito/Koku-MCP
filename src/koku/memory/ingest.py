"""Ingest: read opted-in sources, redact, store turns (docs/v2/04-architecture.md §2).

Order per session batch, in one transaction: tombstone check → redaction → session row → turns
→ cursor. If redaction raises, the turn is skipped and counted; nothing unredacted is written
(ADR-056).

Sensitivity handling: raw turn text exists in memory between the adapter and the redactor only.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from pathlib import Path

from koku.memory import ids
from koku.memory.store import MemoryStore, StoredTurn, now_utc
from koku.memory.text import clip
from koku.redact.redactor import Redactor
from koku.security import policy
from koku.sources.base import Adapter, RawTurn, ScanStats, SessionBatch, relative_to
from koku.storage.environment import EnvironmentFile

_PERSONAL = "personal"
# Lone UTF-16 surrogates (an emoji cut in half by a JS truncation) parse as JSON but DuckDB
# refuses them; they become U+FFFD before anything is redacted, hashed or stored.
_SURROGATE = re.compile("[\ud800-\udfff]")


def _clean(text: str) -> str:
    return _SURROGATE.sub("\ufffd", text)


def ingest(
    env: EnvironmentFile,
    root: Path,
    adapters: Iterable[Adapter],
    *,
    redactor: Redactor,
    sensitivity: str = "internal",
    only: str = "",
    when: datetime | None = None,
    should_stop: Callable[[], bool] | None = None,
    extra: tuple[Path, ...] = (),
) -> dict[str, int]:
    """Read every opted-in adapter for ``root`` and store new redacted turns. Counts only.

    ``extra`` lists folders admitted by exact match besides ``root`` (ADR-072 D4).

    ``should_stop`` is checked between batches (one file or conversation each): stored batches
    keep their cursors, so a deferred pass resumes where it stopped (``deferred`` is counted).
    """
    store = MemoryStore(env)
    enabled = set(store.enabled_sources())
    stats = ScanStats()
    when = when or now_utc()
    salt = ""
    clock: defaultdict[str, float] = defaultdict(float)  # seconds: read, redact, store
    for adapter in adapters:
        if adapter.name not in enabled or (only and adapter.name != only):
            stats.add(f"source_not_opted_in:{adapter.name}")
            continue
        cursors = store.cursors(adapter.name)
        if should_stop is not None and should_stop():
            stats.add("deferred")
            break
        try:
            scanned = iter(adapter.scan(root, cursors, stats, extra))
            while True:
                started = time.perf_counter()
                batch = next(scanned, None)
                clock["read"] += time.perf_counter() - started
                if batch is None:
                    break
                if should_stop is not None and should_stop():
                    stats.add("deferred")
                    break
                if not salt:
                    with env.transaction():
                        salt = store.salt()
                _store_batch(
                    store,
                    adapter.name,
                    batch,
                    redactor,
                    sensitivity,
                    salt,
                    stats,
                    root,
                    when,
                    clock=clock,
                )
        except Exception:
            # An adapter that breaks mid-scan ends this source's pass only; the batches it
            # already yielded are stored and the next cycle resumes from their cursors.
            stats.add(f"source_failed:{adapter.name}")
    for stage, seconds in clock.items():
        stats.add(f"ms_{stage}", round(seconds * 1000))
    counts = stats.as_dict()
    for code in ("outside_boundary", "ambiguous_folder"):  # the boundary gate (ADR-072 D4)
        refused = policy.Decision(allowed=False, code=code)
        policy.count(policy.Gate.BOUNDARY, refused, counts.get(code, 0))
    policy.count(policy.Gate.BOUNDARY, policy.ALLOWED, counts.get("turns_stored", 0))
    return counts


def _store_batch(  # noqa: PLR0917
    store: MemoryStore,
    source: str,
    batch: SessionBatch,
    redactor: Redactor,
    sensitivity: str,
    salt: str,
    stats: ScanStats,
    root: Path,
    when: datetime,
    *,
    clock: defaultdict[str, float] | None = None,
) -> None:
    """Store one batch atomically; if that fails, store it turn by turn and skip the bad ones.

    Either way the cursor moves past the batch, so one row the store refuses cannot hold the
    whole file back on every later cycle. ``clock`` gathers the redact and store seconds.
    """
    clock = clock if clock is not None else defaultdict(float)
    sid = ids.session_id(batch.session.source, batch.session.external_id)
    started = time.perf_counter()
    stored = _redact_all(batch.turns, sid, batch.session, redactor, sensitivity, salt, stats, root)
    clock["redact"] += time.perf_counter() - started
    started = time.perf_counter()
    try:
        _write_batch(store, source, batch, redactor, sensitivity, stored, stats, sid, when)
    finally:
        clock["store"] += time.perf_counter() - started


def _write_batch(  # noqa: PLR0917
    store: MemoryStore,
    source: str,
    batch: SessionBatch,
    redactor: Redactor,
    sensitivity: str,
    stored: list[StoredTurn],
    stats: ScanStats,
    sid: str,
    when: datetime,
) -> None:
    env = store.env
    dead = store.tombstoned(t.raw_hash for t in stored)
    if dead:
        stats.add("tombstoned", sum(1 for t in stored if t.raw_hash in dead))
        stored = [t for t in stored if t.raw_hash not in dead]

    def session_row() -> None:
        if not (stored or batch.session.cwd):
            return
        if not stored and store.session_meta([sid]):
            # Nothing new (every turn tombstoned or already kept): a forgotten session must not
            # get its title and folder back from the source.
            return
        title = _clean(batch.session.title)
        if title:
            title = clip(redactor.redact(title).text, 120)
        store.put_session(
            sid,
            source=batch.session.source,
            external_id=batch.session.external_id,
            cwd=redactor.redact(_clean(batch.session.cwd)).text,
            branch=redactor.redact(_clean(batch.session.branch)).text,
            title=title,
            sensitivity=sensitivity,
            when=when,
        )

    try:
        with env.transaction():
            session_row()
            stats.add("turns_stored", store.put_turns(stored, when))
            store.put_cursor(source, batch.cursor, when)
        return
    except Exception:
        stats.add("batch_failed")
    try:
        with env.transaction():
            session_row()
    except Exception:
        stats.add("session_failed")
    for turn in stored:
        try:
            with env.transaction():
                stats.add("turns_stored", store.put_turns([turn], when))
        except Exception:
            stats.add("turn_failed")
    with env.transaction():
        store.put_cursor(source, batch.cursor, when)


def _redact_all(  # noqa: PLR0917
    turns: Iterable[RawTurn],
    session_id: str,
    session: object,
    redactor: Redactor,
    sensitivity: str,
    salt: str,
    stats: ScanStats,
    root: Path,
) -> list[StoredTurn]:
    source = getattr(session, "source", "")
    external = getattr(session, "external_id", "")
    out: list[StoredTurn] = []
    for turn in turns:
        try:
            # Paths become relative to the root first: redacting a home folder out of an
            # absolute path would stop it from matching the same file seen by another app.
            text = _relative_text(_clean(turn.text), root)
            red = redactor.redact(text)
            files = tuple(
                redactor.redact(_clean(relative_to(path, root))).text for path in turn.files
            )
        except Exception:  # fail closed: skip the turn, never store it unredacted
            stats.add("redaction_failed")
            continue
        if not red.text.strip():
            continue
        for kind, n in red.counts.items():
            stats.add(f"redacted:{kind}", n)
        raw_hash = turn.raw_hash
        locator: dict[str, object] = {
            k: _clean(v) if isinstance(v, str) else v for k, v in turn.locator.items()
        }
        if red.credential:
            raw_hash = hashlib.sha256((salt + turn.raw_hash).encode("ascii")).hexdigest()
            locator["salted"] = True
        out.append(
            StoredTurn(
                id=ids.turn_id(source, external, turn.key),
                session_id=session_id,
                role=turn.role,
                kind=turn.kind,
                text=red.text,
                redactions=_counts(red.counts),
                raw_hash=raw_hash,
                locator=locator,
                at=turn.at,
                files=files,
                tool=_clean(turn.tool),
                sensitivity=policy.strictest(sensitivity, _PERSONAL)
                if red.personal
                else sensitivity,
            )
        )
    return out


def _counts(counts: Mapping[str, int]) -> dict[str, int]:
    return {str(k): int(v) for k, v in counts.items()}


def _relative_text(text: str, root: Path) -> str:
    """``text`` with the root's absolute path written as a relative one."""
    for prefix in {root.as_posix(), root.resolve().as_posix()}:
        text = text.replace(prefix + "/", "").replace(prefix, ".")
    return text
