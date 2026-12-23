"""Turns → episodes (docs/v2/04-architecture.md §4). Deterministic and causal.

A new episode starts at the first turn of a session, after an idle gap (default 30 minutes),
after a compaction summary, or when a user turn shares too few content words with the running
episode after it already has at least six turns. Because each boundary depends only on earlier
turns, re-running over a grown session changes only its last episode, whose id (session, first
sequence number) stays the same.

Sensitivity handling: works on redacted turn text in memory; titles and summaries are cut from
that redacted text.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

from koku.memory import ids
from koku.memory.store import Episode, MemoryStore, TurnRow, now_utc
from koku.memory.text import clip, content_words
from koku.security import policy

IDLE_GAP = timedelta(minutes=30)
MIN_TURNS_BEFORE_SHIFT = 6
SHIFT_OVERLAP = 0.1
_TITLE_WORDS = 12


def segment(turns: Sequence[TurnRow], *, idle_gap: timedelta = IDLE_GAP) -> list[list[TurnRow]]:
    """Split a session's ordered turns into episodes."""
    episodes: list[list[TurnRow]] = []
    current: list[TurnRow] = []
    vocabulary: Counter[str] = Counter()
    last_at: datetime | None = None
    for turn in turns:
        words = set(content_words(turn.text)) if turn.kind == "text" else set()
        boundary = not current
        if (
            current
            and turn.at is not None
            and last_at is not None
            and (turn.at - last_at >= idle_gap)
        ):
            boundary = True
        if current and turn.kind == "summary":
            boundary = True
        if (
            current
            and not boundary
            and turn.role == "user"
            and turn.kind == "text"
            and len(current) >= MIN_TURNS_BEFORE_SHIFT
            and len(words) >= 4
        ):
            overlap = len(words & set(vocabulary)) / len(words)
            if overlap < SHIFT_OVERLAP:
                boundary = True
        if boundary and current:
            episodes.append(current)
            current = []
            vocabulary = Counter()
        current.append(turn)
        vocabulary.update(words)
        if turn.at is not None:
            last_at = turn.at
    if current:
        episodes.append(current)
    return episodes


def build_episode(session_id: str, turns: Sequence[TurnRow]) -> Episode:
    """Episode row for a run of turns: deterministic title, summary and files."""
    first_user = next((t for t in turns if t.role == "user" and t.kind == "text"), None)
    head = first_user or next((t for t in turns if t.kind != "tool_call"), turns[0])
    title = clip(" ".join(head.text.split()[:_TITLE_WORDS]), 120)
    files: list[str] = []
    for turn in turns:
        files.extend(turn.files)
    file_list = tuple(dict.fromkeys(files))[:40]
    user_text = " / ".join(
        clip(t.text, 220) for t in turns if t.role == "user" and t.kind == "text"
    )
    last_answer = next(
        (t for t in reversed(turns) if t.role == "assistant" and t.kind == "text"), None
    )
    summary = clip(user_text, 600)
    if last_answer is not None:
        summary = clip(f"{summary} → {clip(last_answer.text, 240)}", 900)
    times = [t.at for t in turns if t.at is not None]
    label = policy.strictest(*(t.sensitivity for t in turns))  # never below any of its turns
    return Episode(
        id=ids.episode_id(session_id, turns[0].seq),
        session_id=session_id,
        first_seq=turns[0].seq,
        last_seq=turns[-1].seq,
        started_at=min(times) if times else None,
        ended_at=max(times) if times else None,
        title=title,
        summary=summary,
        files=file_list,
        sensitivity=label,
        turn_ids=tuple(t.id for t in turns),
    )


def consolidate(
    store: MemoryStore,
    *,
    idle_gap: timedelta = IDLE_GAP,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, int]:
    """Episode every session that has turns outside an episode. Counts only.

    ``should_stop`` is checked between sessions; the rest are episoded on a later pass.
    """
    sessions = store.sessions_to_consolidate()
    changed = 0
    total = 0
    when = now_utc()
    for session_id in sessions:
        if should_stop is not None and should_stop():
            break
        turns = store.turns_of(session_id)
        if not turns:
            continue
        episodes = [build_episode(session_id, run) for run in segment(turns, idle_gap=idle_gap)]
        with store.env.transaction():
            changed += store.put_episodes(session_id, episodes, when)
            meta = store.session_meta([session_id]).get(session_id, {})
            if not meta.get("title") and episodes:
                store.env.execute(
                    "UPDATE mem_sessions SET title = ? WHERE id = ?",
                    [episodes[0].title, session_id],
                )
        total += len(episodes)
    return {"sessions": len(sessions), "episodes": total, "episodes_changed": changed}
