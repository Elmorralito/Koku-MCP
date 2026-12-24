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
import subprocess
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

#: Session rows of the delivered set; ``session_id`` is the host's.
PREFIX = "push:"
#: What the fallback treats as a file edited recently.
RECENT = timedelta(minutes=10)
#: Files one prompt may bring in.
MAX_FILES = 3
#: Files kept in the delivered set per session.
MAX_TRACKED = 200
BUDGET = 800
#: Hard token budget for ``push.py`` v2 deterministic pre-warming (M2 §4.3 / S5).
PREWARM_TOKEN_CAP = 250
#: Minimum cross-encoder confidence for auto-injected behavioral habits.
PREWARM_MIN_CE_PROB = 0.72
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


@dataclass(frozen=True, slots=True)
class WorkspaceSignals:
    """Deterministic zero-LLM local workspace signals sensed in <150 ms."""

    cwd: str
    branch: str
    dirty_files: tuple[str, ...]
    mentioned_files: tuple[str, ...]
    matched_aliases: tuple[tuple[str, str], ...]


def _run_git(args: Sequence[str], cwd: Path) -> str:
    try:
        proc = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=0.5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def sense_workspace_signals(
    cwd: Path,
    prompt: str,
    *,
    aliases: Mapping[str, str] | None = None,
    git_runner: Callable[[Sequence[str], Path], str] | None = None,
) -> WorkspaceSignals:
    """Read deterministic git branch, dirty paths, prompt files, and shorthand aliases."""
    runner = _run_git if git_runner is None else git_runner
    branch = runner(("rev-parse", "--abbrev-ref", "HEAD"), cwd).strip()
    porcelain = runner(("status", "--porcelain"), cwd)
    dirty: list[str] = []
    for raw_line in porcelain.splitlines():
        if len(raw_line) < 4:
            continue
        rel = raw_line[3:].strip()
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1].strip()
        if rel and rel not in dirty:
            dirty.append(rel)
            if len(dirty) >= MAX_FILES:
                break
    mentioned = tuple(paths_in(prompt)[:MAX_FILES])
    matched: list[tuple[str, str]] = []
    if aliases:
        for short, canonical in aliases.items():
            if not short.strip():
                continue
            pattern = re.compile(rf"(?<!\w){re.escape(short.strip())}(?!\w)", re.IGNORECASE)
            if pattern.search(prompt):
                matched.append((short.strip(), canonical.strip()))
    return WorkspaceSignals(
        cwd=str(cwd),
        branch=branch,
        dirty_files=tuple(dirty),
        mentioned_files=mentioned,
        matched_aliases=tuple(matched),
    )


def _est_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def _pack_lines(
    entries: Sequence[tuple[str, str]],
    *,
    delivered: set[str],
    used: int,
    token_cap: int,
) -> tuple[list[str], list[str], list[str], int]:
    fresh: list[str] = []
    new_urns: list[str] = []
    already: list[str] = []
    for urn, line in entries:
        if urn in delivered:
            already.append(urn)
            continue
        cost = _est_tokens(line)
        if used + cost > token_cap:
            continue
        fresh.append(line)
        new_urns.append(urn)
        used += cost
    return fresh, new_urns, already, used


def render_prewarm(
    *,
    signals: WorkspaceSignals,
    cards: Sequence[Mapping[str, object]],
    items: Sequence[Mapping[str, object]],
    delivered_urns: Collection[str],
    token_cap: int = PREWARM_TOKEN_CAP,
    min_ce_prob: float = PREWARM_MIN_CE_PROB,
) -> tuple[str, list[str], list[str]]:
    """Render deterministic ``UserPromptSubmit`` / ``SessionStart`` pre-warm context.

    Strictly capped at ``<= token_cap`` tokens (default 250), filters out low-confidence items
    (``ce_prob < min_ce_prob``), and deduplicates against ``delivered_urns``.
    Returns ``(text, newly_delivered_urns, already_in_context_urns)``.
    """
    delivered = set(delivered_urns)
    header_parts = ["koku prewarm"]
    if signals.branch:
        header_parts.append(f"branch={signals.branch}")
    if signals.matched_aliases:
        alias_str = ", ".join(f"{s}={c}" for s, c in signals.matched_aliases[:3])
        header_parts.append(f"aliases({alias_str})")
    header = " | ".join(header_parts)

    entries: list[tuple[str, str]] = []
    for card in cards:
        urn = str(card.get("urn") or card.get("card_id") or "")
        summary = str(card.get("summary", "")).strip()
        if urn and summary:
            entries.append((urn, f"- [card:{urn}] {summary}"))
    for item in items:
        urn = str(item.get("urn") or item.get("id") or "")
        text = str(item.get("text", "")).strip()
        raw_ce = item.get("ce_prob")
        low_ce = isinstance(raw_ce, (int, float)) and float(raw_ce) < min_ce_prob
        if urn and text and not low_ce:
            entries.append((urn, f"- [{urn}] {text}"))

    fresh_lines, new_urns, already, used = _pack_lines(
        entries, delivered=delivered, used=_est_tokens(header), token_cap=token_cap
    )
    if not fresh_lines:
        return "", [], already

    lines = [header, *fresh_lines]
    if already:
        tail = "already in context: " + ", ".join(already)
        if used + _est_tokens(tail) <= token_cap:
            lines.append(tail)
    return "\n".join(lines), new_urns, already
