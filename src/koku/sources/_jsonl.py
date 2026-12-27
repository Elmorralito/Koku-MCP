"""Shared incremental read-only JSONL transcript scanner for multi-host session adapters (#2).

Files are opened strictly read-only (``"rb"``). Cursors track the byte offset after the last
complete line and the SHA-256 digest of the first 4 KiB so rotated or rewritten files are re-read
cleanly from offset 0.

Sensitivity handling: lines carry raw user text in memory only; nothing is logged.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from koku.sources.base import (
    Boundary,
    CursorEntry,
    RawSession,
    RawTurn,
    ScanStats,
    SessionBatch,
    home_relative,
    sha256_hex,
)

_HEAD = 4096
_MAX_LINE = 4 * 1024 * 1024

LineParser = Callable[
    [Mapping[str, object], str, int],
    tuple[str, str, str, list[RawTurn]],
]
"""Given ``(obj, locator, line_no)`` return ``(cwd, branch, title, turns)``."""


def parse_timestamp(value: object) -> datetime | None:
    """Parse an ISO-8601 timestamp string or Unix epoch seconds/ms to UTC ``datetime``."""
    if isinstance(value, (int, float)):
        sec = float(value) / 1000.0 if float(value) > 1e12 else float(value)
        try:
            return datetime.fromtimestamp(sec, tz=UTC)
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return None


def scan_jsonl_transcript(
    path: Path,
    *,
    source: str,
    external_id: str,
    boundary: Boundary,
    cursors: Mapping[str, CursorEntry],
    stats: ScanStats,
    parse_line: LineParser,
    default_cwd: str = "",
) -> SessionBatch | None:
    """Incrementally read one JSONL transcript file and yield a ``SessionBatch`` if admitted."""
    try:
        st = path.stat()
    except OSError:
        stats.add("unreadable")
        return None
    locator = home_relative(path)
    prev = cursors.get(locator)
    try:
        with path.open("rb") as fh:
            head = fh.read(_HEAD)
            digest = sha256_hex(head)
            start_offset = 0
            if (
                prev is not None
                and prev.digest == digest
                and prev.offset <= st.st_size
                and prev.size == st.st_size
                and prev.mtime == st.st_mtime
            ):
                stats.add("unchanged")
                return None
            if prev is not None and prev.digest == digest and prev.offset <= st.st_size:
                start_offset = prev.offset
            fh.seek(start_offset)
            raw_lines = fh.readlines()
            end_offset = fh.tell()
    except OSError:
        stats.add("unreadable")
        return None

    cwd = default_cwd
    branch = ""
    title = ""
    turns: list[RawTurn] = []
    for idx, raw_bytes in enumerate(raw_lines, start=1):
        if len(raw_bytes) > _MAX_LINE or not raw_bytes.strip():
            continue
        try:
            obj = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except ValueError:
            stats.add("bad_json")
            continue
        if not isinstance(obj, Mapping):
            continue
        line_cwd, line_branch, line_title, line_turns = parse_line(obj, locator, idx)
        if line_cwd:
            cwd = line_cwd
        if line_branch:
            branch = line_branch
        if line_title and not title:
            title = line_title
        turns.extend(line_turns)

    if not cwd or not boundary.admits(cwd):
        stats.add("outside_boundary")
        return None

    stats.add("sessions")
    stats.add("turns", len(turns))
    cursor = CursorEntry(
        locator=locator,
        size=st.st_size,
        mtime=st.st_mtime,
        offset=end_offset,
        digest=digest,
    )
    session = RawSession(
        source=source,
        external_id=external_id,
        cwd=cwd,
        branch=branch,
        title=title,
    )
    return SessionBatch(session=session, turns=turns, cursor=cursor)


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def take_newest(paths: list[Path], newest: int) -> list[Path]:
    """Keep at most ``newest`` paths ordered by most recent modification time (0 = all)."""
    if newest <= 0 or len(paths) <= newest:
        return paths
    return sorted(paths, key=_mtime, reverse=True)[:newest]
