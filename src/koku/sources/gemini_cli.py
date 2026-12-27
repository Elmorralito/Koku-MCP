"""Gemini CLI session transcripts (``~/.gemini/tmp/*/chats/session-*.jsonl``; #2 / M2 §4.2).

Read-only incremental JSONL adapter. Extracts user text, assistant text, and tool call names
plus touched file paths; drops tool outputs and thinking blocks per ADR-056 minimization.

Sensitivity handling: lines hold raw user text in memory only; never logged.
"""

from __future__ import annotations

import os
import sys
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

NAME = "gemini_cli"
_SHELL_TOOLS = frozenset({"run_shell_command", "shell", "bash", "run_command"})


def default_base(*, platform: str = sys.platform) -> Path:
    """Default directory holding Gemini CLI session transcripts."""
    if platform == "win32":
        appdata = os.environ.get("APPDATA")
        root = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return root / "gemini-cli" / "sessions"
    return Path.home() / ".gemini" / "tmp"


def _parse_line(
    obj: Mapping[str, object], locator: str, line_no: int
) -> tuple[str, str, str, list[RawTurn]]:
    cwd = str(obj.get("cwd") or obj.get("workingDirectory") or "")
    branch = str(obj.get("gitBranch") or obj.get("branch") or "")
    title = str(obj.get("title") or "")
    role_raw = str(obj.get("role") or obj.get("type") or "").lower()
    ts = parse_timestamp(obj.get("timestamp") or obj.get("created_at"))
    key_base = str(obj.get("id") or obj.get("uuid") or f"L{line_no}")
    turns: list[RawTurn] = []

    if role_raw in ("user", "human"):
        raw_text = _extract_text(obj)
        text = clean_user_text(raw_text)
        if text:
            turns.append(
                RawTurn(
                    key=key_base,
                    role="user",
                    kind="text",
                    text=text,
                    raw_hash=sha256_hex(raw_text.encode("utf-8")),
                    locator={"file": locator, "line": line_no},
                    at=ts,
                )
            )
    elif role_raw in ("model", "assistant"):
        raw_text = _extract_text(obj)
        if raw_text.strip():
            turns.append(
                RawTurn(
                    key=key_base,
                    role="assistant",
                    kind="text",
                    text=raw_text.strip(),
                    raw_hash=sha256_hex(raw_text.encode("utf-8")),
                    locator={"file": locator, "line": line_no},
                    at=ts,
                )
            )
        tool_calls = obj.get("toolCalls") or obj.get("tool_calls")
        if isinstance(tool_calls, list):
            for idx, call in enumerate(tool_calls):
                if not isinstance(call, Mapping):
                    continue
                tname = str(call.get("name") or "")
                args = call.get("args") or call.get("arguments") or {}
                files = paths_in(args)
                summary = tname
                if tname in _SHELL_TOOLS and isinstance(args, Mapping):
                    cmd = str(args.get("command") or args.get("CommandLine") or "")
                    prog = program_of(cmd)
                    if prog:
                        summary = f"{tname}:{prog}"
                if tname:
                    turns.append(
                        RawTurn(
                            key=f"{key_base}:tc{idx}",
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


def _extract_text(obj: Mapping[str, object]) -> str:
    content = obj.get("content")
    if isinstance(content, str):
        return content
    text = obj.get("text")
    if isinstance(text, str):
        return text
    parts = obj.get("parts") if isinstance(obj.get("parts"), list) else content
    if isinstance(parts, list):
        chunks: list[str] = []
        for part in parts:
            if isinstance(part, str):
                chunks.append(part)
            elif isinstance(part, Mapping) and not part.get("thought"):
                val = part.get("text")
                if isinstance(val, str):
                    chunks.append(val)
        return "\n".join(chunks)
    return ""


class GeminiCliAdapter:
    """Read-only adapter for Gemini CLI JSONL chat transcripts."""

    name = NAME

    def __init__(self, base: Path | None = None, *, newest: int = 0) -> None:
        self._base = base if base is not None else default_base()
        self._newest = newest

    def files(self) -> list[Path]:
        """Discover Gemini CLI session JSONL files under ``base``."""
        if not self._base.is_dir():
            return []
        found = sorted(self._base.glob("**/chats/session-*.jsonl"))
        found.extend(p for p in sorted(self._base.glob("session-*.jsonl")) if p not in found)
        return take_newest(found, self._newest)

    def scan(
        self,
        root: Path,
        cursors: Mapping[str, CursorEntry],
        stats: ScanStats,
        extra: tuple[Path, ...] = (),
    ) -> Iterator[SessionBatch]:
        """Yield admitted Gemini CLI session batches."""
        boundary = Boundary.of(root, extra)
        for path in self.files():
            batch = scan_jsonl_transcript(
                path,
                source=NAME,
                external_id=path.stem,
                boundary=boundary,
                cursors=cursors,
                stats=stats,
                parse_line=_parse_line,
            )
            if batch is not None:
                yield batch
