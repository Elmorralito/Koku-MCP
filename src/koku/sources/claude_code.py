"""Claude Code session transcripts (``~/.claude/projects/<encoded cwd>/<session>.jsonl``).

Each line is a JSON object with ``type``, ``uuid``, ``sessionId``, ``timestamp``, ``cwd``,
``gitBranch`` and, for ``user``/``assistant`` lines, a ``message`` whose ``content`` is a string
or a list of blocks (``text``, ``thinking``, ``tool_use``, ``tool_result``). Observed on Claude
Code 2.1.299-2.1.321 (docs/v2/01-prior-art.md §2).

What becomes a turn (ADR-056 minimization):
- user ``text`` (string content or text blocks), with ``<system-reminder>`` blocks removed;
- assistant ``text`` blocks;
- each ``tool_use`` as a ``tool_call`` turn holding the tool name and the paths it touched; a
  shell command keeps its first word only;
- a compaction summary (``isCompactSummary``) as a ``summary`` turn.
Never: ``tool_result`` blocks, ``thinking`` blocks, ``isMeta`` lines, sidechain (subagent) lines,
attachments, snapshots, and every other line type.

Reading is incremental: the cursor holds the byte offset after the last complete line. A file
that shrank or whose first 4 KiB changed is read again from the start; turn ids are derived from
the line's ``uuid``, so a re-read rewrites the same rows.

Sensitivity handling: lines are raw user content. They are parsed in memory; only the redaction
stage's output is stored. Nothing here logs.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path

from koku.sources.base import (
    Boundary,
    CursorEntry,
    RawSession,
    RawTurn,
    ScanStats,
    SessionBatch,
    clean_user_text,
    home_relative,
    paths_in,
    program_of,
    sha256_hex,
    slug,
)

NAME = "claude_code"
_HEAD = 4096
_MAX_LINE = 4 * 1024 * 1024
_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
_SHELL_TOOLS = frozenset({"Bash", "Shell", "PowerShell", "run_terminal_cmd"})


def default_base() -> Path:
    """Where Claude Code keeps project transcripts."""
    return Path.home() / ".claude" / "projects"


class ClaudeCodeAdapter:
    """Reads the JSONL transcripts of sessions whose working directory is inside the root."""

    name = NAME

    def __init__(
        self, base: Path | None = None, *, include_subagents: bool = False, newest: int = 0
    ) -> None:
        self._base = base if base is not None else default_base()
        self._subagents = include_subagents
        self._newest = newest

    def files(self, root: Path, extra: tuple[Path, ...] = ()) -> list[Path]:
        """Transcript files whose project directory could hold sessions inside ``root``.

        An extra folder adds only its own project directory (sessions started exactly there).
        """
        if not self._base.is_dir():
            return []
        prefix = slug(root.expanduser().resolve())
        exact = {slug(p) for p in Boundary.of(root, extra).extra}
        found: list[Path] = []
        for directory in sorted(self._base.iterdir()):
            if not directory.is_dir():
                continue
            # The directory name encodes the session's cwd; an encoded root is a prefix of the
            # encoded name of every folder inside it, so this filter never drops an admitted
            # session. The cwd check on each line decides admission.
            if not directory.name.startswith(prefix) and directory.name not in exact:
                continue
            found.extend(sorted(directory.glob("*.jsonl")))
            if self._subagents:
                found.extend(sorted(directory.glob("*/subagents/*.jsonl")))
        if self._newest:  # the live eval samples the most recent sessions (ADR-062)
            found = sorted(found, key=_mtime, reverse=True)[: self._newest]
        return found

    def scan(
        self,
        root: Path,
        cursors: Mapping[str, CursorEntry],
        stats: ScanStats,
        extra: tuple[Path, ...] = (),
    ) -> Iterator[SessionBatch]:
        """Yield new turns of every admitted session file, one batch per file."""
        boundary = Boundary.of(root, extra)
        for path in self.files(root, extra):
            batch = self._read(path, boundary, cursors.get(_locator(path)), stats)
            if batch is not None:
                yield batch

    def _read(  # noqa: PLR0912, PLR0915
        self, path: Path, boundary: Boundary, cursor: CursorEntry | None, stats: ScanStats
    ) -> SessionBatch | None:
        try:
            info = path.stat()
            with path.open("rb") as handle:
                head = handle.read(_HEAD)
                digest = sha256_hex(head)  # stored: covers min(4 KiB, size now)
                # Compared: the bytes the cursor saw, so a file that only grew still matches.
                seen = sha256_hex(head[: cursor.size]) if cursor is not None else digest
                start = 0
                if cursor is not None and cursor.digest == seen and cursor.offset <= info.st_size:
                    if cursor.offset == info.st_size:
                        stats.add("files_unchanged")
                        return None
                    start = cursor.offset
                elif cursor is not None:
                    stats.add("files_reread")
                handle.seek(start)
                data = handle.read()
        except OSError:
            stats.add("files_unreadable")
            return None
        end = data.rfind(b"\n") + 1  # only complete lines; the rest is read next time
        lines = data[:end]
        stats.add("files_read")
        session: RawSession | None = None
        turns: list[RawTurn] = []
        offset = start
        for number, raw in enumerate(lines.splitlines(keepends=True)):
            line_offset = offset
            offset += len(raw)
            if len(raw) > _MAX_LINE or not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                stats.add("lines_unparsable")
                continue
            if not isinstance(obj, dict):
                continue
            stats.add("lines")
            cwd = obj.get("cwd")
            if not (isinstance(cwd, str) and cwd):
                # Admission is decided per line by its cwd (ADR-057); a line without one could
                # belong to any folder whose encoded name shares the root's prefix.
                stats.add("lines_without_cwd")
                continue
            try:
                if not boundary.admits(cwd):
                    stats.add("outside_boundary")
                    continue
                locator = {"path": _locator(path), "offset": line_offset, "line": number}
                found = _turns(obj, sha256_hex(raw.rstrip(b"\r\n")), locator, stats)
            except Exception:
                # One malformed line (odd types, a NUL in a path) is skipped, not fatal: the
                # cursor still moves past it so the file is not stuck on it forever.
                stats.add("lines_failed")
                continue
            if session is None:
                session = RawSession(
                    NAME,
                    str(obj.get("sessionId") or path.stem),
                    cwd,
                    str(obj.get("gitBranch") or ""),
                )
            turns.extend(found)
        new_cursor = CursorEntry(_locator(path), info.st_size, info.st_mtime, start + end, digest)
        if session is None:
            if cursor is None and not turns:
                stats.add("sessions_without_cwd")
            if not turns:
                # Remember the offset so an unchanged file is not parsed again.
                return SessionBatch(RawSession(NAME, path.stem, ""), [], new_cursor)
            session = RawSession(NAME, path.stem, "")
        return SessionBatch(session, turns, new_cursor)


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _locator(path: Path) -> str:
    return home_relative(path)


def _turns(  # noqa: PLR0911, PLR0912
    obj: Mapping[str, object], raw_hash: str, locator: Mapping[str, object], stats: ScanStats
) -> list[RawTurn]:
    kind = obj.get("type")
    if kind not in ("user", "assistant"):
        return []
    if obj.get("isSidechain") or obj.get("isMeta"):
        stats.add("lines_skipped_meta")
        return []
    message = obj.get("message")
    if not isinstance(message, Mapping):
        return []
    at = _time(obj.get("timestamp"))
    uuid = str(obj.get("uuid") or raw_hash[:16])
    content = message.get("content")
    if kind == "user":
        text = _user_text(content, stats)
        if not text:
            return []
        turn_kind = "summary" if obj.get("isCompactSummary") else "text"
        return [RawTurn(f"{uuid}:u", "user", turn_kind, text, raw_hash, locator, at)]
    turns: list[RawTurn] = []
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return []
    texts: list[str] = []
    for index, block in enumerate(content):
        if not isinstance(block, Mapping):
            continue
        block_type = block.get("type")
        if block_type == "text" and isinstance(block.get("text"), str):
            texts.append(str(block["text"]))
        elif block_type == "tool_use":
            name = str(block.get("name") or "tool")
            tool_input = block.get("input")
            files = paths_in(tool_input)
            text = name
            if name in _SHELL_TOOLS and isinstance(tool_input, Mapping):
                program = program_of(str(tool_input.get("command") or ""))
                if program:
                    text = f"{name} {program}"
            if files:
                text = f"{text} {' '.join(files)}"
            turns.append(
                RawTurn(
                    f"{uuid}:t{index}",
                    "assistant",
                    "tool_call",
                    text,
                    raw_hash,
                    locator,
                    at,
                    files,
                    name,
                )
            )
        elif block_type in ("thinking", "redacted_thinking"):
            stats.add("thinking_dropped")
    if texts:
        turns.insert(
            0, RawTurn(f"{uuid}:a", "assistant", "text", "\n".join(texts), raw_hash, locator, at)
        )
    return turns


def _user_text(content: object, stats: ScanStats) -> str:
    parts: list[str] = []
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for block in content:
            if not isinstance(block, Mapping):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(str(block["text"]))
            elif block.get("type") == "tool_result":
                stats.add("tool_results_dropped")
    return clean_user_text(_REMINDER.sub("", "\n".join(parts)))


def _time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
