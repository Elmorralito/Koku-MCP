"""Context pushed to an agent before it edits (docs/v1/04 §13, docs/v1/10 §3, ADR-046).

``PreToolUse`` on ``Write|Edit`` and the ``UserPromptSubmit`` fallback ask the engine for the
``modify`` pack of the file about to change. This module renders that pack compactly and keeps
the *delivered set* of the host session: statements already pushed are not pushed again until the
conversation is compacted, and a push with nothing new is empty.

Sensitivity handling: pack text is user content. It is returned to the hook, which prints it to
the host as context; it is not logged. The delivered set holds statement ids and file paths of
the environment and is stored encrypted with the session row.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from datetime import datetime, timedelta

#: Session rows of the delivered set; ``session_id`` is the host's.
PREFIX = "push:"
#: What the fallback treats as a file edited recently.
RECENT = timedelta(minutes=10)
#: Files one prompt may bring in.
MAX_FILES = 3
#: Files kept in the delivered set per session.
MAX_TRACKED = 200
BUDGET = 800
#: A file-like word: relative (``src/a.py``) or absolute (``/Users/me/proj/a.py``, as a person
#: pastes it); assets are stored under absolute paths, so both resolve.
_PATHISH = re.compile(
    r"(?<![\w/.:-])(/?(?:[\w.-]+/)*[\w.-]+\.[A-Za-z0-9]{1,5})(?:#[\w.]+)?(?![\w/])"
)


def paths_in(prompt: str) -> list[str]:
    """Distinct file-like words in ``prompt``, first mentioned first (``src/a.py``, ``/x/a.md``)."""
    found: list[str] = []
    for match in _PATHISH.finditer(prompt):
        word = match.group(0).rstrip(".")
        if word and word not in found and not word.replace(".", "").isdigit():
            found.append(word)
    return found


def render(
    path: str, pack: Mapping[str, object], delivered: Collection[str]
) -> tuple[str, list[str]]:
    """The text to push for ``path`` and the ids it delivers; ``("", [])`` when nothing is new.

    Statements already delivered are listed by id only, as "already in context". A pack with no new
    statement is empty, whatever its warnings: "nothing found" is not worth the agent's context.
    """
    nodes = pack.get("nodes")
    nodes = nodes if isinstance(nodes, list) else []
    fresh = [node for node in nodes if isinstance(node, dict) and node.get("id") not in delivered]
    known = [
        str(node["id"]) for node in nodes if isinstance(node, dict) and node.get("id") in delivered
    ]
    warnings = [str(item) for item in pack.get("warnings", []) if isinstance(item, str)]  # type: ignore[attr-defined]
    if not fresh:
        return "", []
    lines = [f"koku: what the environment says about {path} (verdict {pack.get('verdict')})"]
    for node in fresh:
        lines.append(
            f"- [{node.get('id')}] {node.get('type')} trust {float(node.get('trust', 0)):.2f}: "
            f"{node.get('text')}"
        )
    if known:
        lines.append("already in context: " + ", ".join(known))
    lines.extend(f"! {item}" for item in warnings)
    return "\n".join(lines), [str(node["id"]) for node in fresh]


def recent_files(files: Mapping[str, str], now: datetime) -> list[str]:
    """Paths touched within :data:`RECENT`, most recent first."""
    stamped: list[tuple[datetime, str]] = []
    for path, when in files.items():
        try:
            at = datetime.fromisoformat(when)
        except ValueError:
            continue
        if now - at <= RECENT:
            stamped.append((at, path))
    return [path for _at, path in sorted(stamped, reverse=True)]
