"""Cross-source links between episodes, files and v1 statements (docs/v2/04-architecture.md §4).

- ``touched``: episode → v1 asset id when the environment has an asset at that path, else
  ``path:<relative path>``.
- ``cites``: episode → v1 statements whose evidence lies in an asset the episode touched (25
  per episode at most).
- ``same_thread``: episode ↔ episode of another session that touched a common file within 72
  hours; weight = Jaccard of their file sets. This is how a Cursor chat, the ADR it produced and
  the Claude Code session that implemented it become one linked set.
- ``next``: consecutive episodes of one session.
- ``linked`` (bookkeeping, never served): ``episode → itself``, weight = the episode's
  ``last_seq``, basis = a fingerprint of the v1 assets. A cycle relinks only episodes whose
  marker is missing or stale, so an idle cycle with nothing new does no link work (audit C4).

No similarity edges (v1 03 §6): links come from shared files and order only.

Sensitivity handling: links hold ids and relative paths, no text.
"""

from __future__ import annotations

import itertools
import json
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path

from koku.memory.store import Episode, MemoryStore, now_utc
from koku.sources.base import relative_to

WINDOW = timedelta(hours=72)
CITES_PER_EPISODE = 25
#: Episodes linked per transaction so interactive callers do not wait for a whole cold backlog.
LINK_CHUNK = 25


def link(
    store: MemoryStore,
    root: Path,
    episodes: Sequence[Episode] | None = None,
    *,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, int]:
    """(Re)build links for ``episodes``; when None, for new or changed episodes only. Counts only.

    An episode is relinked when it has no ``linked`` marker, its last turn changed, or the v1
    assets it could point at changed. Work runs in chunks of :data:`LINK_CHUNK` episodes,
    yielding whenever ``should_stop`` signals a waiting interactive caller.
    """
    fingerprint = _asset_fingerprint(store)
    everyone = store.episodes()
    if episodes is None:
        fresh = _linked(store, fingerprint)
        targets = [ep for ep in everyone if fresh.get(ep.id) != ep.last_seq]
    else:
        targets = list(episodes)
    if not targets:
        return {"links": 0, "episodes_linked": 0}
    assets = _assets_by_path(store, root)
    when = now_utc()
    total_links = 0
    total_linked = 0
    for start in range(0, len(targets), LINK_CHUNK):
        if should_stop is not None and should_stop():
            break
        batch = targets[start : start + LINK_CHUNK]
        rows: list[tuple[str, str, str, float, dict[str, object]]] = []
        files_of: dict[str, set[str]] = {}
        for ep in batch:
            rel = {relative_to(path, root) for path in ep.files if path}
            files_of[ep.id] = rel
            for path in sorted(rel):
                dst = assets.get(path, f"path:{path}")
                rows.append((ep.id, dst, "touched", 1.0, {"path": path}))
            cited = _statements_for(store, [assets[p] for p in sorted(rel) if p in assets])
            for statement_id in cited[:CITES_PER_EPISODE]:
                rows.append((ep.id, statement_id, "cites", 0.5, {}))
        rows.extend(_next_links(store, batch))
        rows.extend(_same_thread(everyone, batch, files_of, root))
        batch_ids = [ep.id for ep in batch]
        with store.env.transaction():
            # A changed episode may have dropped files: its own outgoing links are rebuilt whole.
            store.env.execute(
                "DELETE FROM mem_links WHERE list_contains(?, src_id) "
                "AND list_contains(['touched', 'cites', 'linked'], link_type)",
                [batch_ids],
            )
            # Shared threads are rebuilt from the files as they are now (_same_thread re-adds
            # every pair that involves a target), so one whose shared file went goes too.
            store.env.execute(
                "DELETE FROM mem_links WHERE link_type = 'same_thread' "
                "AND (list_contains(?, src_id) OR list_contains(?, dst_id))",
                [batch_ids, batch_ids],
            )
            total_links += store.put_links(rows, when)
            store.put_links(
                (
                    (ep.id, ep.id, "linked", float(ep.last_seq), {"assets": fingerprint})
                    for ep in batch
                ),
                when,
            )
        total_linked += len(batch)
    out: dict[str, int] = {"links": total_links, "episodes_linked": total_linked}
    if total_linked < len(targets):
        out["pending"] = len(targets) - total_linked
    return out


def _asset_fingerprint(store: MemoryStore) -> str:
    """Changes when a v1 asset is added or removed (what ``touched``/``cites`` depend on)."""
    try:
        row = store.env.execute(
            "SELECT count(*), coalesce(sum(hash(id)), 0) FROM assets"
        ).fetchone()
    except Exception:
        return "none"
    return "none" if row is None else f"{int(row[0])}:{int(row[1])}"


def _linked(store: MemoryStore, fingerprint: str) -> dict[str, int]:
    """Episode id → the ``last_seq`` it was linked at, for markers of the current assets."""
    basis = json.dumps({"assets": fingerprint}, sort_keys=True)
    rows = store.env.execute(
        "SELECT src_id, weight FROM mem_links WHERE link_type = 'linked' AND basis = ?", [basis]
    ).fetchall()
    return {str(r[0]): int(r[1]) for r in rows}


def _assets_by_path(store: MemoryStore, root: Path) -> dict[str, str]:
    """v1 asset ids by path relative to ``root`` (asset URIs are absolute, episode paths not)."""
    try:
        rows = store.env.execute("SELECT uri, id FROM assets").fetchall()
    except Exception:
        return {}
    out: dict[str, str] = {}
    for uri, asset_id in rows:
        text = str(uri).removeprefix("file://")
        out[relative_to(text, root).removeprefix("./")] = str(asset_id)
    return out


def _statements_for(store: MemoryStore, asset_ids: list[str]) -> list[str]:
    if not asset_ids:
        return []
    rows = store.env.execute(
        "SELECT DISTINCT e.statement_id FROM evidence e JOIN statements s ON s.id = e.statement_id "
        "WHERE list_contains(?, e.asset_id) AND s.status = 'active' ORDER BY 1 LIMIT ?",
        [asset_ids, CITES_PER_EPISODE],
    ).fetchall()
    return [str(r[0]) for r in rows]


def _next_links(
    store: MemoryStore, targets: Sequence[Episode]
) -> list[tuple[str, str, str, float, dict[str, object]]]:
    sessions = {ep.session_id for ep in targets}
    rows: list[tuple[str, str, str, float, dict[str, object]]] = []
    for session_id in sorted(sessions):
        found = store.env.execute(
            "SELECT id FROM mem_episodes WHERE session_id = ? ORDER BY first_seq", [session_id]
        ).fetchall()
        chain = [str(r[0]) for r in found]
        rows.extend((a, b, "next", 1.0, {}) for a, b in itertools.pairwise(chain))
    return rows


def _same_thread(
    everyone: Sequence[Episode],
    targets: Sequence[Episode],
    files_of: dict[str, set[str]],
    root: Path,
) -> list[tuple[str, str, str, float, dict[str, object]]]:
    by_file: dict[str, list[Episode]] = defaultdict(list)
    all_files: dict[str, set[str]] = dict(files_of)
    for ep in everyone:
        rel = all_files.get(ep.id)
        if rel is None:
            rel = {relative_to(path, root) for path in ep.files if path}
            all_files[ep.id] = rel
        for path in rel:
            by_file[path].append(ep)
    target_ids = {ep.id for ep in targets}
    pairs: dict[tuple[str, str], float] = {}
    for eps in by_file.values():
        if len(eps) > 200:  # a file every episode touches (README, lockfile) links nothing
            continue
        for a in eps:
            if a.id not in target_ids:
                continue
            for b in eps:
                if b.session_id == a.session_id or a.started_at is None or b.started_at is None:
                    continue
                if abs(a.started_at - b.started_at) > WINDOW:
                    continue
                key = (a.id, b.id) if a.id < b.id else (b.id, a.id)
                if key in pairs:
                    continue
                fa, fb = all_files[a.id], all_files[b.id]
                pairs[key] = len(fa & fb) / max(1, len(fa | fb))
    return [(a, b, "same_thread", w, {}) for (a, b), w in sorted(pairs.items())]
