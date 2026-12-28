"""``koku hook <event>``: the Claude Code hooks that carry a session through compaction.

``PreToolUse`` (Write, Edit, MultiEdit, NotebookEdit) prints the ``modify`` context of the file
about to change as ``additionalContext`` and ``UserPromptSubmit`` prints the context of files the
prompt names or edited lately (ADR-046); both skip what the session already received.
``SessionEnd`` claims the items the same way and promotes the decisions and pinned ones (ADR-045).
``PreCompact`` claims, for the host session, the session items the transcript still shows, and
prints nothing. ``SessionStart`` with source ``compact`` or ``resume`` prints the session card
as ``additionalContext`` (docs/v1/10 §3). Every other event does nothing.

A hook never blocks the agent: it exits 0 whatever happens, prints nothing when the engine is
not running or answers with an error, and never starts an engine of its own. The hook reads the
host's JSON on stdin (``session_id``, ``cwd``, ``transcript_path``, ``source``).

Sensitivity handling: the transcript and the card are user content. The transcript is read to
test whether an item's text occurs in it and is neither stored nor printed; the card goes to
stdout, which is the host's context, and nowhere else. Nothing is logged.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

from koku.engine.client import Client, SocketClient
from koku.engine.errors import EngineError
from koku.engine.paths import socket_path

_EDIT_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
_HOST_EDIT_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "StrReplace",
    }
)
_ALL_EDIT_TOOLS = _EDIT_TOOLS | _HOST_EDIT_TOOLS
_EVENT_ALIASES: Mapping[str, str] = {
    "PreToolUse": "PreToolUse",
    "preToolUse": "PreToolUse",  # Cursor
    "BeforeTool": "PreToolUse",  # Gemini CLI
    "UserPromptSubmit": "UserPromptSubmit",
    "BeforeAgent": "UserPromptSubmit",  # Gemini CLI
    "SessionStart": "SessionStart",
    "PreCompact": "PreCompact",
    "SessionEnd": "SessionEnd",
}
_PUSH_EVENTS = frozenset({"PreToolUse", "UserPromptSubmit"})
_EVENTS = frozenset({"PreCompact", "SessionStart", "SessionEnd", *_PUSH_EVENTS})
#: docs/v1/04 §13: a push waits at most this long for the engine.
PUSH_TIMEOUT = 0.5
#: A transcript larger than this is not scanned: the hook must stay fast.
MAX_TRANSCRIPT = 64 * 1024 * 1024


def run(
    args: list[str],
    stdin: TextIO,
    stdout: TextIO,
    client: Client | None = None,
) -> int:
    """Handle one hook event (Claude Code, Cursor, or Gemini CLI). Always returns 0."""
    raw_event = args[0] if args else ""
    event = _EVENT_ALIASES.get(raw_event, "")
    try:
        payload = _payload(stdin)
        if event not in _EVENTS or payload is None:
            return 0
        engine = client if client is not None else _socket_client(fast=event in _PUSH_EVENTS)
        if engine is None:
            return 0
        cwd = Path(str(payload.get("cwd") or os.getcwd()))
        env_id = engine.resolve(cwd)
        session = str(payload.get("session_id") or "")
        if env_id is None or not session:
            return 0
        if event == "PreCompact":
            _save(engine, env_id, session, payload)
        elif event == "PreToolUse":
            _push(engine, env_id, session, payload, stdout, event_name=raw_event)
        elif event == "UserPromptSubmit":
            _prompt(engine, env_id, session, payload, stdout, event_name=raw_event)
        elif event == "SessionEnd":
            _save(engine, env_id, session, payload)
        else:
            _start(engine, env_id, session, str(payload.get("source") or ""), stdout)
    except (EngineError, OSError, ValueError):
        return 0
    return 0


def _socket_client(*, fast: bool = False) -> Client | None:
    path = socket_path()
    if not path.exists():
        return None
    client = SocketClient(path, timeout=PUSH_TIMEOUT if fast else 2.0)
    return client if client.ping() else None


def _payload(stdin: TextIO) -> Mapping[str, object] | None:
    raw = stdin.read(1_000_000)
    try:
        parsed: object = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _save(engine: Client, env_id: str, session: str, payload: Mapping[str, object]) -> None:
    items = engine.session_items(env_id).get("items")
    path = payload.get("transcript_path")
    if not isinstance(items, list) or not items or not isinstance(path, str):
        return
    transcript = _read(Path(path))
    if not transcript:
        return
    shown = [
        str(item["id"])
        for item in items
        if isinstance(item, dict) and _occurs(str(item.get("text", "")), transcript)
    ]
    if shown:
        engine.session_save(env_id, session, shown)


def _emit(stdout: TextIO, event: str, text: object) -> None:
    if isinstance(text, str) and text:
        body = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
        stdout.write(json.dumps(body, ensure_ascii=False) + "\n")


def _push(
    engine: Client,
    env_id: str,
    session: str,
    payload: Mapping[str, object],
    stdout: TextIO,
    *,
    event_name: str = "PreToolUse",
) -> None:
    tool = payload.get("tool_name")
    args = payload.get("tool_input")
    if tool not in _ALL_EDIT_TOOLS or not isinstance(args, dict):
        return
    target = (
        args.get("file_path")
        or args.get("notebook_path")
        or args.get("Path")
        or args.get("path")
        or args.get("TargetFile")
    )
    if isinstance(target, str) and target:
        _emit(stdout, event_name, engine.push_context(env_id, session, [target]).get("text"))


def _prompt(
    engine: Client,
    env_id: str,
    session: str,
    payload: Mapping[str, object],
    stdout: TextIO,
    *,
    event_name: str = "UserPromptSubmit",
) -> None:
    prompt = payload.get("prompt")
    if isinstance(prompt, str) and prompt:
        _emit(stdout, event_name, engine.push_for_prompt(env_id, session, prompt).get("text"))


def _start(engine: Client, env_id: str, session: str, source: str, stdout: TextIO) -> None:
    card = engine.session_start(env_id, session, source).get("card")
    if isinstance(card, str) and card:
        stdout.write(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "SessionStart",
                        "additionalContext": card,
                    }
                },
                ensure_ascii=False,
            )
            + "\n"
        )


def _read(path: Path) -> str:
    try:
        if path.stat().st_size > MAX_TRANSCRIPT:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _occurs(text: str, transcript: str) -> bool:
    """Whether ``text`` appears in the transcript, plain or as it sits inside a JSON string."""
    if not text:
        return False
    return text in transcript or json.dumps(text, ensure_ascii=False)[1:-1] in transcript
