"""Mine stored sessions with one insight as the focus (ADR-066).

No model is called. Jira, Databricks, Slack and the repository are named so a person can ask
for them, and reported as not connected. Sessions are the sources koku can read, and only
from turns already stored.
"""

from __future__ import annotations

from datetime import datetime

from koku.contracts.budgets import REMOTE_DAY_TOKENS, REMOTE_RUN_TOKENS
from koku.engine.errors import EngineError
from koku.memory.store import Episode, MemoryStore
from koku.memory.text import STOPWORDS, content_words
from koku.pointers.generator import RunReport, _merge, template_texts
from koku.pointers.rules import PROMPT_VERSION, drafts_for
from koku.redact.redactor import Redactor

MAX_TEXT = 280
MAX_EPISODES = 24
MIN_SHARED = 2
#: A model pass on the same focus, which this function never starts (ADR-055, ADR-066), spends
#: at most ``REMOTE_RUN_TOKENS`` a run and ``REMOTE_DAY_TOKENS`` a day by default.

#: Sources a person can ask for. An empty set means the name is known and nothing reads it yet.
SOURCES: dict[str, frozenset[str]] = {
    "sessions": frozenset({"claude_code", "cursor"}),
    "claude-code": frozenset({"claude_code"}),
    "cursor": frozenset({"cursor"}),
    "jira": frozenset(),
    "databricks": frozenset(),
    "slack": frozenset(),
    "repo": frozenset(),
}

TOKEN_WARNING = (
    "This reads the sources you tick and can add questions for you to check. "
    "The local rules call no model, so this spends no model tokens. "
    "Jira, Databricks, Slack and the repo are not connected; only sessions are mined, "
    "from what is already stored. "
    "A model pass on the same focus (koku pointers run --remote) is what spends tokens: "
    f"up to {REMOTE_RUN_TOKENS:,} a run and {REMOTE_DAY_TOKENS:,} a day, "
    "and only for public or internal text."
)


def mine(
    store: MemoryStore,
    redactor: Redactor,
    text: str,
    sources: list[str],
    when: datetime,
) -> dict[str, object]:
    """Read the chosen sources for ``text`` and let the local rules propose questions.

    Counts and source names only. ``questions`` is how many new notes the rules wrote; each
    one can come back as a question to check. ``tokens`` is always 0.
    """
    chosen = _chosen(sources)
    focus = _focus_words(text)
    connected = [name for name in chosen if SOURCES[name]]
    unavailable = [name for name in chosen if not SOURCES[name]]
    wanted = set().union(*(SOURCES[name] for name in connected))
    report = RunReport()
    if focus and wanted:
        templates = template_texts(store)
        for episode in _matching(store, wanted, focus)[:MAX_EPISODES]:
            turns = [
                turn
                for turn in store.turns_of(episode.session_id)
                if episode.first_seq <= turn.seq <= episode.last_seq
            ]
            own = [turn for turn in turns if not (turn.role == "user" and turn.text in templates)]
            drafts = [(draft, "T0", "rules") for draft in drafts_for(own)]
            with store.env.transaction():
                for draft, tier, model_id in drafts:
                    _merge(store, draft, tier, model_id, turns, redactor, report, when)
                store.mark_pointer_pass(episode.id, PROMPT_VERSION)
            report.add("episodes")
    new = sum(count for name, count in report.counts.items() if name.startswith("new:"))
    return {
        "resultType": "complete",
        "tokens": 0,
        "model_calls": 0,
        "warning": TOKEN_WARNING,
        "mined": connected,
        "unavailable": unavailable,
        "episodes": report.counts.get("episodes", 0),
        "questions": new,
        "thin": len(focus) < MIN_SHARED,
    }


def _chosen(sources: list[str]) -> list[str]:
    """The requested source names, in order, once. Unknown or empty is ``CTX-QRY-002``."""
    if not sources:
        raise EngineError("CTX-QRY-002")
    chosen: list[str] = []
    for name in sources:
        key = name.strip().lower()
        if key not in SOURCES:
            raise EngineError("CTX-QRY-002")
        if key not in chosen:
            chosen.append(key)
    return chosen


def _focus_words(text: str) -> list[str]:
    """Content words of the insight, or ``[]`` when there is nothing to focus on."""
    if not text.strip() or len(text) > MAX_TEXT:
        raise EngineError("CTX-QRY-002")
    words: list[str] = []
    for word in content_words(text, min_len=4):
        if word in STOPWORDS or word in words:
            continue
        words.append(word)
    return words[:12]


def _matching(store: MemoryStore, wanted: set[str], focus: list[str]) -> list[Episode]:
    """Episodes in ``wanted`` sources that share at least two focus words, closest first."""
    rows = store.env.execute("SELECT id, source FROM mem_sessions").fetchall()
    selected = {str(row[0]) for row in rows if str(row[1]).replace("-", "_") in wanted}
    focus_set = set(focus)
    scored: list[tuple[int, str, Episode]] = []
    for episode in store.episodes():
        if episode.session_id not in selected:
            continue
        words: set[str] = set()
        for turn in store.turns_of(episode.session_id):
            if episode.first_seq <= turn.seq <= episode.last_seq:
                words.update(content_words(turn.text, min_len=4))
        shared = len(words & focus_set)
        if shared >= MIN_SHARED:
            scored.append((shared, episode.id, episode))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [episode for _, _, episode in scored]
