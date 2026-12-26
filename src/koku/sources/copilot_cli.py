"""GitHub Copilot CLI session transcripts (``~/.copilot/session-state/*/events.jsonl``; #2).

Read-only incremental JSONL adapter. Extracts user prompts, assistant replies, and tool names +
touched paths while skipping tool results and internal thinking events (ADR-056).

Sensitivity handling: raw user text stays in memory only; never logged.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path

from koku.sources._jsonl import parse_timestamp, scan_jsonl_transcript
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

NAME = "copilot_cli"
_SHELL_TOOLS = frozenset({"bash", "shell", "powershell", "run_command"})


def default_base() -> Path:
    """Default directory holding GitHub Copilot CLI session event logs."""
    return Path.home() / ".copilot" / "session-state"


def _parse_line(
    obj: Mapping[str, object], locator: str, line_no: int
) -> tuple[str, str, str, list[RawTurn]]:
    data_raw = obj.get("data")
    data: Mapping[str, object] = data_raw if isinstance(data_raw, Mapping) else obj
    cwd = str(data.get("cwd") or obj.get("cwd") or "")
    branch = str(data.get("branch") or data.get("gitBranch") or "")
    title = str(data.get("title") or "")
    etype = str(obj.get("type") or data.get("role") or "").lower()
    ts = parse_timestamp(obj.get("timestamp") or data.get("timestamp"))
    key = str(obj.get("id") or f"L{line_no}")
    turns: list[RawTurn] = []

    if etype in ("user.message", "user_message", "user"):
        raw_text = str(data.get("content") or data.get("text") or "")
        text = clean_user_text(raw_text)
        if text:
            turns.append(
                RawTurn(
                    key=key,
                    role="user",
                    kind="message",
                    text=text,
                    raw_hash=sha256_hex(raw_text.encode("utf-8")),
                    locator={"file": locator, "line": line_no},
                    at=ts,
                )
            )
    elif etype in ("assistant.message", "assistant_message", "assistant"):
        raw_text = str(data.get("content") or data.get("text") or "")
        if raw_text.strip():
            turns.append(
                RawTurn(
                    key=key,
                    role="assistant",
                    kind="message",
                    text=raw_text.strip(),
                    raw_hash=sha256_hex(raw_text.encode("utf-8")),
                    locator={"file": locator, "line": line_no},
                    at=ts,
                )
            )
    elif etype in ("tool.execution_start", "tool_call"):
        tname = str(data.get("toolName") or data.get("name") or "")
        args = data.get("arguments") or data.get("args") or {}
        files = paths_in(args)
        summary = tname
        if tname.lower() in _SHELL_TOOLS and isinstance(args, Mapping):
            prog = program_of(str(args.get("command") or ""))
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


class CopilotCliAdapter:
    """Read-only adapter for GitHub Copilot CLI ``events.jsonl`` session logs."""

    name = NAME

    def __init__(self, base: Path | None = None) -> None:
        self._base = base if base is not None else default_base()

    def files(self) -> list[Path]:
        """Discover Copilot CLI ``events.jsonl`` files under ``base``."""
        if not self._base.is_dir():
            return []
        return sorted(self._base.glob("*/events.jsonl"))

    def scan(
        self,
        root: Path,
        cursors: Mapping[str, CursorEntry],
        stats: ScanStats,
        extra: tuple[Path, ...] = (),
    ) -> Iterator[SessionBatch]:
        """Yield admitted Copilot CLI session batches."""
        boundary = Boundary.of(root, extra)
        for path in self.files():
            batch = scan_jsonl_transcript(
                path,
                source=NAME,
                external_id=path.parent.name,
                boundary=boundary,
                cursors=cursors,
                stats=stats,
                parse_line=_parse_line,
            )
            if batch is not None:
                yield batch
