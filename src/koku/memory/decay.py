"""Decay of behavioral memory (ADR-059).

``strength = 2 ** (-age_days / half_life)`` with ``age`` counted from the last reinforcement. A
pointer below :data:`FLOOR` becomes ``decayed`` with ``valid_to`` set; it stays in the file for
history queries. Turns and episodes never decay: they are the evidence.

Retention (ADR-072 D5): :func:`expire` forgets whole sessions whose last turn is older than
the policy's maximum age, through the same cascade as a person's forget.

Sensitivity handling: updates numbers and statuses only.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta

from koku.memory.store import MemoryStore, db_time, now_utc
from koku.security import policy

FLOOR = 0.15
_HUMAN_TIER = "human"  # pointers.generator.HUMAN_TIER; memory must not import pointers
#: Sessions one cycle may expire. The first run after an upgrade can have hundreds; the rest
#: follow on later cycles, so the engine lock is never held for long.
EXPIRE_PER_CYCLE = 10
HALF_LIFE_DAYS: Mapping[str, float] = {
    "preference": 90.0,
    "open_thread": 14.0,
    "correction": 45.0,
    "decision": 45.0,
    "who_decided": 45.0,
    "domain_fact": 120.0,
}


def strength(age_days: float, half_life: float) -> float:
    """Exponential decay; never above 1 nor below 0."""
    if age_days <= 0:
        return 1.0
    value: float = 2.0 ** (-age_days / half_life)
    return max(0.0, min(1.0, value))


def apply(
    store: MemoryStore,
    *,
    when: datetime | None = None,
    half_lives: Mapping[str, float] = HALF_LIFE_DAYS,
) -> dict[str, int]:
    """Recompute strength of active pointers and retire those below the floor. Counts only."""
    when = when or now_utc()
    updated = decayed = 0
    with store.env.transaction():
        for pointer in store.pointers():
            anchor = pointer.reinforced_at or pointer.valid_from or pointer.created_at or when
            age = (when - anchor).total_seconds() / 86_400
            value = round(strength(age, half_lives.get(pointer.kind, 45.0)), 4)
            if value < FLOOR:
                pointer.status, pointer.valid_to, pointer.strength = "decayed", when, value
                store.put_pointer(pointer, when)
                decayed += 1
            elif abs(value - pointer.strength) >= 0.01:
                pointer.strength = value
                store.put_pointer(pointer, when)
                updated += 1
    return {"strength_updated": updated, "decayed": decayed}


def forget(  # noqa: PLR0912
    store: MemoryStore,
    node_id: str,
    reason: str,
    *,
    when: datetime | None = None,
    retention: bool = False,
) -> dict[str, int]:
    """Forget a turn, an episode (its turns) or a pointer (ADR-059). CLI only.

    A turn's text and vector are deleted, its raw hash is tombstoned so re-ingestion skips it, and
    every pointer citing a forgotten turn becomes ``forgotten`` with its text and vector deleted:
    pointer text quotes the turns it cites, so keeping it would keep the forgotten words.
    Forgetting a session also clears its title, folder and branch. Every link touching a forgotten
    node goes, a person's links included (ADR-071), and the episodes that held forgotten turns
    lose their file lists and derived links until consolidation and linking rebuild them from
    what is left.

    ``retention`` (ADR-072 D5) keeps what newer sessions still back: a person's pointer loses only
    its expired evidence, and a derived pointer that newer turns also cite is forgotten (its text
    may quote the expired turns) while the episodes of those newer turns are queued for the
    pointer rules again, which rebuild it from words that are still kept.
    """
    when = when or now_utc()
    turn_ids: list[str] = []
    pointer_ids: list[str] = []
    if node_id.startswith("TU-"):
        turn_ids = [node_id]
    elif node_id.startswith("EP-"):
        turn_ids = [
            str(r[0])
            for r in store.env.execute(
                "SELECT id FROM mem_turns WHERE episode_id = ?", [node_id]
            ).fetchall()
        ]
    elif node_id.startswith("SE-"):
        turn_ids = [
            str(r[0])
            for r in store.env.execute(
                "SELECT id FROM mem_turns WHERE session_id = ?", [node_id]
            ).fetchall()
        ]
    elif node_id.startswith(("PT-", "PF-")):
        pointer_ids = [node_id]
    with store.env.transaction():
        if turn_ids:  # one statement, not one per turn
            store.env.execute(
                "INSERT OR REPLACE INTO mem_tombstones "
                "SELECT raw_hash, id, ?, ? FROM mem_turns WHERE list_contains(?, id)",
                [reason[:80], when.replace(tzinfo=None), turn_ids],
            )
        if turn_ids:
            store.env.execute(
                "UPDATE mem_turns SET text = '', files = '[]' WHERE list_contains(?, id)",
                [turn_ids],
            )
            store.env.execute("DELETE FROM mem_vectors WHERE list_contains(?, node_id)", [turn_ids])
            # Episode titles and summaries quote their turns: drop them and their vectors, and
            # let the next consolidation rebuild them from what is left.
            episodes = [
                str(r[0])
                for r in store.env.execute(
                    "SELECT DISTINCT episode_id FROM mem_turns WHERE list_contains(?, id) "
                    "AND episode_id IS NOT NULL",
                    [turn_ids],
                ).fetchall()
            ]
            if episodes:
                store.env.execute(
                    "UPDATE mem_episodes SET title = '', summary = '', files = '[]' "
                    "WHERE list_contains(?, id)",
                    [episodes],
                )
                # Their file links came from the forgotten turns too; the marker goes with them
                # so the next cycle relinks from what is left (memory.link).
                store.env.execute(
                    "DELETE FROM mem_links WHERE list_contains(?, src_id) "
                    "AND list_contains(['touched', 'cites', 'linked'], link_type)",
                    [episodes],
                )
                # A shared thread came from shared files, which the forgotten turns may have been.
                store.env.execute(
                    "DELETE FROM mem_links WHERE link_type = 'same_thread' "
                    "AND (list_contains(?, src_id) OR list_contains(?, dst_id))",
                    [episodes, episodes],
                )
                store.env.execute(
                    "DELETE FROM mem_vectors WHERE list_contains(?, node_id)", [episodes]
                )
                store.env.execute(
                    "UPDATE mem_turns SET episode_id = NULL WHERE list_contains(?, episode_id)",
                    [episodes],
                )
            gone = set(turn_ids)
            # Only the pointers that cite a forgotten turn are loaded (the evidence is searched
            # in SQL), not every pointer once per forget.
            citing = [
                str(r[0])
                for r in store.env.execute(
                    "SELECT id FROM mem_pointers WHERE status <> 'forgotten' AND json_valid("
                    "evidence) AND list_has_any(json_extract_string(evidence, '$[*].node_id'), ?)",
                    [turn_ids],
                ).fetchall()
            ]
            requeue: set[str] = set()
            for pointer in store.pointers(ids=citing):
                kept = [e for e in pointer.evidence if e["node_id"] not in gone]
                if retention and kept and pointer.tier == _HUMAN_TIER:
                    pointer.evidence = kept  # a person's words; only the expired turns go
                    store.put_pointer(pointer, when)
                    continue
                pointer_ids.append(pointer.id)
                if retention and kept:
                    requeue.update(e["node_id"] for e in kept)
            if requeue:
                store.env.execute(
                    "UPDATE mem_episodes SET pointer_pass = NULL WHERE id IN (SELECT episode_id "
                    "FROM mem_turns WHERE list_contains(?, id) AND episode_id IS NOT NULL)",
                    [sorted(requeue)],
                )
        if node_id.startswith("SE-"):
            store.env.execute(
                "UPDATE mem_sessions SET title = '', cwd = '', branch = '' WHERE id = ?",
                [node_id],
            )
        for pointer in store.pointers(ids=pointer_ids):
            pointer.status, pointer.valid_to, pointer.text = "forgotten", when, ""
            pointer.subject, pointer.object = "", ""  # both can quote the turn; key_hash stays
            store.put_pointer(pointer, when)
        if pointer_ids:
            store.env.execute(
                "DELETE FROM mem_vectors WHERE list_contains(?, node_id)", [pointer_ids]
            )
        whole = [node_id]
        if node_id.startswith("SE-"):
            whole += [
                str(r[0])
                for r in store.env.execute(
                    "SELECT id FROM mem_episodes WHERE session_id = ?", [node_id]
                ).fetchall()
            ]
        dropped = [*whole, *turn_ids, *pointer_ids]
        store.env.execute(
            "DELETE FROM mem_links WHERE list_contains(?, src_id) OR list_contains(?, dst_id)",
            [dropped, dropped],
        )
    return {"turns_forgotten": len(turn_ids), "pointers_forgotten": len(pointer_ids)}


def expire(
    store: MemoryStore,
    max_age_days: int,
    *,
    when: datetime | None = None,
    should_stop: Callable[[], bool] | None = None,
    limit: int = EXPIRE_PER_CYCLE,
) -> tuple[dict[str, int], list[str]]:
    """Forget sessions whose last turn is older than ``max_age_days`` (``0``: off), a few a cycle.

    Each session goes through :func:`forget` with ``retention``, so its words, vectors, episode
    summaries and links go and its raw hashes are tombstoned (the source is not read back in),
    while what newer sessions still back is kept or rebuilt. At most ``limit`` sessions per call,
    and ``should_stop`` is checked between them; ``remaining`` says more are due. Returns counts
    and the forgotten session ids (for the teaching log).
    """
    if max_age_days <= 0:
        return {"sessions_expired": 0}, []
    when = when or now_utc()
    cutoff = db_time(when - timedelta(days=max_age_days))
    due = [
        str(r[0])
        for r in store.env.execute(
            "SELECT s.id FROM mem_sessions s "
            "WHERE coalesce((SELECT max(coalesce(t.occurred_at, s.started_at)) FROM mem_turns t "
            # an undated session (legacy Cursor tabs) ages from when it was first read
            "WHERE t.session_id = s.id), s.ended_at, s.started_at, s.created_at) < ? "
            # not forgotten already: a forgotten session keeps neither title nor text
            "AND (s.title <> '' OR EXISTS (SELECT 1 FROM mem_turns t "
            "WHERE t.session_id = s.id AND t.text <> '')) ORDER BY s.id",
            [cutoff],
        ).fetchall()
    ]
    expired: list[str] = []
    turns = pointers = 0
    for session_id in due[:limit]:
        if should_stop is not None and should_stop():
            break
        done = forget(store, session_id, "retention", when=when, retention=True)
        expired.append(session_id)
        turns += done["turns_forgotten"]
        pointers += done["pointers_forgotten"]
    expired_decision = policy.Decision(allowed=False, code="expired")
    policy.count(policy.Gate.RETENTION, expired_decision, len(expired))
    counts = {"sessions_expired": len(expired), "turns_forgotten": turns}
    counts["pointers_forgotten"] = pointers
    counts["remaining"] = max(0, len(due) - len(expired))
    return counts, expired
