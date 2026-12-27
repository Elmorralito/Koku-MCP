"""Antigravity conversation transcripts (``~/.gemini/antigravity/brain/*/transcript.jsonl``; #2).

Read-only incremental JSONL adapter. Extracts user requests, assistant responses, and tool calls
(names + file paths) while discarding tool results and internal thoughts (ADR-056).

Sensitivity handling: raw user text stays in memory only; never logged.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path

from koku.sources._jsonl import parse_timestamp, scan_jsonl_transcript, take_newest
from koku.sources.base import (
    Boundary,
    CursorEntry,
    RawTurn,
    ScanStats,
    SessionBatch,
    clean_user_text,
    paths_in,
    program_of,
    sha256_hex,
)

NAME = "antigravity"
_SHELL_TOOLS = frozenset({"run_command", "bash", "shell"})


def default_base() -> Path:
    """Default Antigravity brain directory holding conversation transcripts."""
    return Path.home() / ".gemini" / "antigravity" / "brain"


def _parse_line(
    obj: Mapping[str, object], locator: str, line_no: int
) -> tuple[str, str, str, list[RawTurn]]:
    cwd = str(obj.get("cwd") or obj.get("workspace") or "")
    branch = str(obj.get("branch") or "")
    title = str(obj.get("title") or "")
    role = str(obj.get("role") or obj.get("type") or "").lower()
    ts = parse_timestamp(obj.get("timestamp") or obj.get("ts"))
    key = str(obj.get("id") or f"L{line_no}")
    turns: list[RawTurn] = []

    if role in ("user", "human"):
        raw_text = str(obj.get("text") or obj.get("content") or "")
        text = clean_user_text(raw_text)
        if text:
            turns.append(
                RawTurn(
                    key=key,
                    role="user",
                    kind="text",
                    text=text,
                    raw_hash=sha256_hex(raw_text.encode("utf-8")),
                    locator={"file": locator, "line": line_no},
                    at=ts,
                )
            )
    elif role in ("model", "assistant"):
        raw_text = str(obj.get("text") or obj.get("content") or "")
        if raw_text.strip():
            turns.append(
                RawTurn(
                    key=key,
                    role="assistant",
                    kind="text",
                    text=raw_text.strip(),
                    raw_hash=sha256_hex(raw_text.encode("utf-8")),
                    locator={"file": locator, "line": line_no},
                    at=ts,
                )
            )
    elif role in ("tool_call", "tool_use"):
        tname = str(obj.get("tool") or obj.get("name") or "")
        args = obj.get("args") or obj.get("arguments") or {}
        files = paths_in(args, keys=("Path", "file_path", "path"))
        summary = tname
        if tname in _SHELL_TOOLS and isinstance(args, Mapping):
            prog = program_of(str(args.get("CommandLine") or args.get("command") or ""))
            if prog:
                summary = f"{tname}:{prog}"
        if tname:
            turns.append(
                RawTurn(
                    key=key,
                    role="assistant",
                    kind="tool_call",
                    text=summary,
                    raw_hash=sha256_hex(summary.encode("utf-8")),
                    locator={"file": locator, "line": line_no},
                    at=ts,
                    files=files,
                    tool=tname,
                )
            )
    return cwd, branch, title, turns


class AntigravityAdapter:
    """Read-only adapter for Antigravity JSONL conversation transcripts."""

    name = NAME

    def __init__(self, base: Path | None = None, *, newest: int = 0) -> None:
        self._base = base if base is not None else default_base()
        self._newest = newest

    def files(self) -> list[Path]:
        """Discover Antigravity ``transcript.jsonl`` files under ``base``."""
        if not self._base.is_dir():
            return []
        found = sorted(self._base.glob("*/.system_generated/logs/transcript.jsonl"))
        found.extend(p for p in sorted(self._base.glob("*/transcript.jsonl")) if p not in found)
        return take_newest(found, self._newest)

    def scan(
        self,
        root: Path,
        cursors: Mapping[str, CursorEntry],
        stats: ScanStats,
        extra: tuple[Path, ...] = (),
    ) -> Iterator[SessionBatch]:
        """Yield admitted Antigravity conversation batches."""
        boundary = Boundary.of(root, extra)
        for path in self.files():
            # External conversation id is the brain/<conversation-id> folder name.
            conv_id = (
                path.parents[2].name
                if path.parent.name == "logs" and path.parents[1].name == ".system_generated"
                else path.parent.name
            )
            batch = scan_jsonl_transcript(
                path,
                source=NAME,
                external_id=conv_id,
                boundary=boundary,
                cursors=cursors,
                stats=stats,
                parse_line=_parse_line,
            )
            if batch is not None:
                yield batch
