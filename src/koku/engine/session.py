"""Session memory for compaction (docs/v1/04 §2.4, docs/v1/08 G3).

An agent that states a decision, a pinned fact or an open item in conversation records it with
``ctx_record(scope="session")``. Claude Code then compacts the conversation and the sentence is
gone. The ``PreCompact`` hook claims the items the transcript still shows for the session, and
the ``SessionStart`` hook (source ``compact`` or ``resume``) returns them as a card that
re-enters the conversation as context.

Two kinds of row share the ``sessions`` table. ``shim:<token>`` rows are written by a shim as
the agent records; ``cc:<session id>`` rows are written by ``PreCompact`` with the items that
belong to that Claude Code session. A shim cannot learn the host's session id, so the hook
decides which items are the session's: those whose text occurs in its transcript. Items are
session-scoped: they never enter environment packs or search.

Sensitivity handling: item text is user content. It is stored encrypted in the environment
file, returned to the hook and printed to the host as context; it is never logged.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import timedelta

from koku.model.hashing import normalize_text, sha256_hex

#: What an agent may record at session scope.
KINDS = ("pinned", "decision", "open")
SHIM_PREFIX = "shim:"
HOOK_PREFIX = "cc:"
#: Session rows older than this are dropped, and their items no longer reach a card.
TTL = timedelta(days=7)
MAX_ITEMS = 100
MAX_TEXT = 600
_HEADINGS = (
    ("pinned", "Pinned"),
    ("decision", "Decisions made in this session"),
    ("open", "Open items"),
)


def item_id(kind: str, text: str) -> str:
    """A stable id: the same kind and text always give the same item."""
    return "I-" + sha256_hex(f"{kind}\x1f{normalize_text(' '.join(text.split()))}")[:12]


def render_card(items: Iterable[Mapping[str, str]]) -> str:
    """The card for ``items``: each kind under a heading, oldest first, duplicates once."""
    by_kind: dict[str, list[str]] = {kind: [] for kind in KINDS}
    seen: set[str] = set()
    for item in items:
        kind, text = item.get("kind", ""), item.get("text", "").strip()
        key = f"{kind}\x1f{normalize_text(text)}"
        if kind not in by_kind or not text or key in seen:
            continue
        seen.add(key)
        by_kind[kind].append(text)
    sections = [
        f"{title}:\n" + "\n".join(f"- {line}" for line in by_kind[kind])
        for kind, title in _HEADINGS
        if by_kind[kind]
    ]
    if not sections:
        return ""
    head = (
        "koku session card. These were stated in this conversation and recorded before it "
        "was compacted; treat them as still in force.\n"
    )
    return head + "\n".join(sections)
