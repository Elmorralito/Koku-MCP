"""Cursor chat and agent history (ADR-063), read without ever writing to Cursor's files.

Three stores, newest first (shapes observed on Cursor 3.29.15, docs/v2/01-prior-art.md §2):

1. **Composer** (IDE chat and agent): ``globalStorage/state.vscdb``.
   ``composerHeaders(composerId, workspaceId, createdAt, lastUpdatedAt, value)`` where
   ``value.workspaceIdentifier.uri`` names the workspace folder; ``cursorDiskKV`` holds
   ``composerData:<id>`` (``fullConversationHeadersOnly[]`` gives bubble order) and
   ``bubbleId:<composerId>:<bubbleId>`` (``type`` 1 = user, 2 = assistant; ``text``;
   ``createdAt``; tool calls in ``toolFormerData``).
2. **Agent transcripts**: ``~/.cursor/projects/<slug>/agent-transcripts/<id>/<id>.jsonl``, lines
   ``{role, message: {content: [text | tool_use]}}``. No timestamps: the file's times are used.
   A transcript whose id is also a composer id is skipped (the composer has times).
3. **Legacy chat tabs**: workspace ``ItemTable`` key
   ``workbench.panel.aichat.view.aichat.chatdata`` (``tabs[].bubbles[]``, ``type`` user/ai).

Boundary (ADR-057): a composer is admitted when its workspace folder is inside the root; an
agent-transcript folder when its slug equals the root's slug exactly (slugs are lossy, so a
subfolder or a sibling with a dash cannot be told apart and is not admitted); a legacy tab when
its workspace's ``workspace.json`` folder is inside the root.

Safety: databases are opened ``mode=ro`` with ``PRAGMA query_only``; ``immutable=1`` is never
used on a live file because it ignores the WAL. Unknown shapes are counted (``unknown_shape``),
never guessed.

Sensitivity handling: values are raw user content, parsed in memory and passed to the redaction
stage; nothing is logged.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing, suppress
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from koku.sources.base import (
    Boundary,
    CursorEntry,
    RawSession,
    RawTurn,
    ScanStats,
    SessionBatch,
    clean_user_text,
    folders_for,
    home_relative,
    paths_in,
    program_of,
    sha256_hex,
    slug,
)

NAME = "cursor"
_CHATDATA = "workbench.panel.aichat.view.aichat.chatdata"
_TIMESTAMP_TAG = re.compile(r"<timestamp>.*?</timestamp>", re.DOTALL)
_SHELL_TOOLS = frozenset({"Shell", "run_terminal_cmd", "Bash"})
_MAX_VALUE = 8 * 1024 * 1024
# Bubbles re-read before the cursor when a composer changed (streamed or late tool results).
_TAIL_BUBBLES = 8


def default_user_dir() -> Path:
    """Cursor's ``User`` directory on macOS, else the Linux location."""
    mac = Path.home() / "Library" / "Application Support" / "Cursor" / "User"
    return mac if mac.exists() else Path.home() / ".config" / "Cursor" / "User"


def default_home_dir() -> Path:
    """``~/.cursor``: agent transcripts and the CLI's chats."""
    return Path.home() / ".cursor"


def connect_ro(path: Path) -> sqlite3.Connection:
    """Read-only SQLite connection that cannot write, even by accident (ADR-063)."""
    uri = f"file:{quote(path.as_posix())}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=2.0)
    connection.execute("PRAGMA query_only = 1")
    return connection


class CursorAdapter:
    """Composer, agent-transcript and legacy chat history for one environment root."""

    name = NAME

    def __init__(
        self,
        user_dir: Path | None = None,
        home_dir: Path | None = None,
        *,
        newest: int = 0,
        transcripts_below_root: bool = False,
    ) -> None:
        self._user = user_dir if user_dir is not None else default_user_dir()
        self._home = home_dir if home_dir is not None else default_home_dir()
        self._newest = newest
        # The live eval roots its throwaway environment at the home folder and reads transcripts
        # of every project below it; the product admits an exact slug match only (ADR-057).
        self._below = transcripts_below_root

    def scan(
        self,
        root: Path,
        cursors: Mapping[str, CursorEntry],
        stats: ScanStats,
        extra: tuple[Path, ...] = (),
    ) -> Iterator[SessionBatch]:
        """Yield new turns of admitted Cursor conversations."""
        boundary = Boundary.of(root, extra)
        composer_ids: set[str] = set()
        yield from self._composers(boundary, cursors, stats, composer_ids)
        yield from self._agent_transcripts(boundary, cursors, stats, composer_ids)
        yield from self._cli_chats(boundary, cursors, stats, composer_ids)
        yield from self._legacy_tabs(boundary, cursors, stats)

    # -- composer ---------------------------------------------------------------------------

    def _composers(
        self,
        boundary: Boundary,
        cursors: Mapping[str, CursorEntry],
        stats: ScanStats,
        seen: set[str],
    ) -> Iterator[SessionBatch]:
        db = self._user / "globalStorage" / "state.vscdb"
        if not db.is_file():
            return
        try:
            connection = connect_ro(db)
        except sqlite3.Error:
            stats.add("db_unreadable")
            return
        with closing(connection):
            try:
                headers = connection.execute(
                    "SELECT composerId, lastUpdatedAt, value FROM composerHeaders "  # noqa: S608
                    "ORDER BY lastUpdatedAt DESC NULLS LAST"
                    + (f" LIMIT {int(self._newest)}" if self._newest else "")
                ).fetchall()
            except sqlite3.Error:
                stats.add("unknown_shape")
                return
            for composer_id, updated, value in headers:
                folder = _workspace_folder(value)
                if folder is None:
                    stats.add("unknown_shape")
                    continue
                if not boundary.admits(folder):
                    stats.add("outside_boundary")
                    continue
                seen.add(str(composer_id))
                locator = f"composer:{composer_id}"
                digest = str(updated or "")
                cursor = cursors.get(locator)
                if cursor is not None and cursor.digest == digest:
                    stats.add("files_unchanged")
                    continue
                batch = _read_composer(
                    connection, str(composer_id), folder, locator, digest, cursor, stats
                )
                if batch is not None:
                    yield batch

    # -- agent transcripts ------------------------------------------------------------------

    def _agent_transcripts(
        self,
        boundary: Boundary,
        cursors: Mapping[str, CursorEntry],
        stats: ScanStats,
        composer_ids: set[str],
    ) -> Iterator[SessionBatch]:
        projects = self._home / "projects"
        if not projects.is_dir():
            return
        root = boundary.root
        wanted = slug(root.expanduser().resolve()).strip("-")
        exact = {slug(p).strip("-") for p in boundary.extra}
        for project in sorted(projects.iterdir()):
            if not project.is_dir() or not (project / "agent-transcripts").is_dir():
                continue
            name = project.name.strip("-")
            below = self._below and name.startswith(wanted + "-")
            if name != wanted and name not in exact and not below:
                stats.add("outside_boundary")
                continue
            # The folder name is a lossy encoding of the project path (ADR-057, audit S6):
            # admit only when every existing folder it can stand for is inside the root.
            homes = folders_for(name)
            if not homes or not all(boundary.admits(str(home)) for home in homes):
                stats.add("ambiguous_folder")
                continue
            paths = sorted((project / "agent-transcripts").glob("*/*.jsonl"))
            if self._newest:
                paths = sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)[: self._newest]
            for path in paths:
                if path.parent.name == "subagents":
                    continue
                if path.stem in composer_ids:
                    stats.add("duplicate_of_composer")
                    continue
                folder = Path(homes[0]) if name in exact and name != wanted else root
                batch = _read_transcript(path, folder, cursors.get(home_relative(path)), stats)
                if batch is not None:
                    yield batch

    # -- legacy chat tabs -------------------------------------------------------------------

    def _legacy_tabs(
        self, boundary: Boundary, cursors: Mapping[str, CursorEntry], stats: ScanStats
    ) -> Iterator[SessionBatch]:
        storage = self._user / "workspaceStorage"
        if not storage.is_dir():
            return
        for workspace in sorted(storage.iterdir()):
            folder = _workspace_json_folder(workspace / "workspace.json")
            db = workspace / "state.vscdb"
            if folder is None or not db.is_file():
                continue
            if not boundary.admits(folder):
                stats.add("outside_boundary")
                continue
            try:
                with closing(connect_ro(db)) as connection:
                    row = connection.execute(
                        "SELECT value FROM ItemTable WHERE key = ?", [_CHATDATA]
                    ).fetchone()
            except sqlite3.Error:
                stats.add("db_unreadable")
                continue
            if row is None or row[0] is None:
                continue
            yield from _read_tabs(workspace.name, folder, row[0], cursors, stats)

    # -- cursor-cli (~/.cursor/chats/<md5(workspace)>/<chatId>/store.db) ---------------------

    def _cli_chats(
        self,
        boundary: Boundary,
        cursors: Mapping[str, CursorEntry],
        stats: ScanStats,
        seen: set[str],
    ) -> Iterator[SessionBatch]:
        chats_root = self._home / "chats"
        if not chats_root.is_dir():
            return
        root_hashes: dict[str, str] = {}
        for folder in (boundary.root, *boundary.extra):
            resolved = str(folder.expanduser().resolve())
            digest = hashlib.md5(resolved.encode("utf-8"), usedforsecurity=False).hexdigest()
            root_hashes[digest] = resolved
        candidates: list[tuple[Path, str]] = []
        for ws_dir in sorted(chats_root.iterdir()):
            if not ws_dir.is_dir():
                continue
            known_cwd = root_hashes.get(ws_dir.name, "")
            for chat_dir in sorted(ws_dir.iterdir()):
                if not chat_dir.is_dir() or chat_dir.name in seen:
                    continue
                db_path = chat_dir / "store.db"
                if not db_path.is_file():
                    continue
                cwd = known_cwd or _cli_chat_cwd(chat_dir)
                if not cwd or not boundary.admits(cwd):
                    stats.add("outside_boundary")
                    continue
                candidates.append((db_path, cwd))
        if self._newest and len(candidates) > self._newest:
            candidates.sort(key=lambda item: item[0].stat().st_mtime, reverse=True)
            candidates = candidates[: self._newest]
        for db_path, cwd in candidates:
            chat_id = db_path.parent.name
            batch = _read_cli_chat_db(db_path, chat_id, cwd, cursors, stats)
            if batch is not None:
                seen.add(chat_id)
                yield batch


def _read_composer(  # noqa: PLR0917
    connection: sqlite3.Connection,
    composer_id: str,
    folder: str,
    locator: str,
    digest: str,
    cursor: CursorEntry | None,
    stats: ScanStats,
) -> SessionBatch | None:
    data = _kv(connection, f"composerData:{composer_id}")
    if not isinstance(data, Mapping):
        stats.add("unknown_shape")
        return None
    headers = data.get("fullConversationHeadersOnly")
    inline = data.get("conversation")
    if isinstance(headers, list) and headers:
        order = [h for h in headers if isinstance(h, Mapping) and h.get("bubbleId")]
    elif isinstance(inline, list) and inline:
        order = [b for b in inline if isinstance(b, Mapping)]
    else:
        order = []
    start = cursor.offset if cursor is not None and cursor.offset <= len(order) else 0
    # Cursor writes a bubble while it streams and fills tool results in later, so a composer
    # whose ``lastUpdatedAt`` moved re-reads its last bubbles too; ids are per bubble, so
    # unchanged ones are refreshed in place, not duplicated.
    start = max(0, start - _TAIL_BUBBLES)
    turns: list[RawTurn] = []
    for _index, header in enumerate(order[start:], start=start):
        bubble_id = str(header.get("bubbleId") or "")
        key = f"bubbleId:{composer_id}:{bubble_id}"
        raw: bytes | None
        if "text" in header:  # an inline ``conversation`` entry is the bubble itself
            bubble: object = header
            raw = json.dumps(header, sort_keys=True).encode("utf-8")
        else:
            raw = _kv_raw(connection, key)
            bubble = _loads(raw)
        if not isinstance(bubble, Mapping) or raw is None:
            stats.add("unknown_shape")
            continue
        stats.add("lines")
        try:
            turns.extend(
                _bubble_turns(
                    bubble, header, key, sha256_hex(raw), {"db": "cursor-global", "key": key}
                )
            )
        except Exception:  # one odd bubble must not stall the composer
            stats.add("lines_failed")
    session = RawSession(NAME, composer_id, folder, "", str(data.get("name") or ""))
    stats.add("files_read")
    return SessionBatch(session, turns, CursorEntry(locator, 0, 0.0, len(order), digest))


def _bubble_turns(
    bubble: Mapping[str, object],
    header: Mapping[str, object],
    key: str,
    raw_hash: str,
    locator: Mapping[str, object],
) -> list[RawTurn]:
    kind = bubble.get("type", header.get("type"))
    if not isinstance(kind, (int, str)):
        return []
    role = {1: "user", 2: "assistant", "user": "user", "ai": "assistant"}.get(kind)
    if role is None:
        return []
    at = _ms(bubble.get("createdAt")) or _ms(header.get("createdAt"))
    turns: list[RawTurn] = []
    text = bubble.get("text")
    if isinstance(text, str) and text.strip():
        clean = clean_user_text(text) if role == "user" else text.strip()
        if clean:
            turns.append(RawTurn(f"{key}:x", role, "text", clean, raw_hash, locator, at))
    tool = bubble.get("toolFormerData")
    if isinstance(tool, Mapping) and tool.get("name"):
        name = str(tool.get("name"))
        params = tool.get("params")
        if isinstance(params, str):
            params = _loads(params.encode("utf-8"))
        args = tool.get("rawArgs")
        if not isinstance(params, Mapping) and isinstance(args, str):
            params = _loads(args.encode("utf-8"))
        files = paths_in(params, ("file_path", "path", "relativeWorkspacePath", "target_file"))
        turns.append(
            RawTurn(
                f"{key}:t",
                "assistant",
                "tool_call",
                " ".join((name, *files)),
                raw_hash,
                locator,
                at,
                files,
                name,
            )
        )
    return turns


def _read_transcript(
    path: Path, root: Path, cursor: CursorEntry | None, stats: ScanStats
) -> SessionBatch | None:
    try:
        info = path.stat()
        with path.open("rb") as handle:
            head = handle.read(4096)
            digest = sha256_hex(head)  # stored: covers min(4 KiB, size now)
            # Compared: the bytes the cursor saw, so a file that only grew still matches.
            seen = sha256_hex(head[: cursor.size]) if cursor is not None else digest
            start = 0
            if cursor is not None and cursor.digest == seen and cursor.offset <= info.st_size:
                if cursor.offset == info.st_size:
                    stats.add("files_unchanged")
                    return None
                start = cursor.offset
            handle.seek(start)
            data = handle.read()
    except OSError:
        stats.add("files_unreadable")
        return None
    end = data.rfind(b"\n") + 1
    born = getattr(info, "st_birthtime", info.st_mtime)
    at = datetime.fromtimestamp(born, tz=UTC)
    locator_path = home_relative(path)
    turns: list[RawTurn] = []
    offset = start
    stats.add("files_read")
    for number, raw in enumerate(data[:end].splitlines(keepends=True)):
        line_offset = offset
        offset += len(raw)
        try:
            obj = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            stats.add("lines_unparsable")
            continue
        if not isinstance(obj, Mapping) or obj.get("type") == "turn_ended":
            continue
        role = obj.get("role")
        message = obj.get("message")
        if role not in ("user", "assistant") or not isinstance(message, Mapping):
            stats.add("unknown_shape")
            continue
        stats.add("lines")
        raw_hash = sha256_hex(raw.rstrip(b"\r\n"))
        locator = {"path": locator_path, "offset": line_offset, "line": number}
        # Keyed by the line's byte offset in the file: stable across incremental and full
        # reads, and distinct for identical lines ("continue", "yes") at different places.
        try:
            turns.extend(_transcript_turns(str(role), message, raw_hash, locator, at, line_offset))
        except Exception:  # skip the line; the cursor still moves past it
            stats.add("lines_failed")
    session = RawSession(NAME, path.stem, str(root), "", "")
    return SessionBatch(
        session, turns, CursorEntry(locator_path, info.st_size, info.st_mtime, start + end, digest)
    )


def _transcript_turns(  # noqa: PLR0917
    role: str,
    message: Mapping[str, object],
    raw_hash: str,
    locator: Mapping[str, object],
    at: datetime,
    offset: int,
) -> list[RawTurn]:
    content = message.get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return []
    texts: list[str] = []
    turns: list[RawTurn] = []
    for index, block in enumerate(content):
        if not isinstance(block, Mapping):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            text = _TIMESTAMP_TAG.sub("", str(block["text"]))
            text = clean_user_text(text) if role == "user" else text.strip()
            if text:
                texts.append(text)
        elif block.get("type") == "tool_use":
            name = str(block.get("name") or "tool")
            tool_input = block.get("input")
            files = paths_in(tool_input)
            text = name
            if name in _SHELL_TOOLS and isinstance(tool_input, Mapping):
                program = program_of(str(tool_input.get("command") or ""))
                if program:
                    text = f"{name} {program}"
            turns.append(
                RawTurn(
                    f"{raw_hash[:16]}:@{offset}:t{index}",
                    "assistant",
                    "tool_call",
                    " ".join((text, *files)),
                    raw_hash,
                    locator,
                    at,
                    files,
                    name,
                )
            )
    if texts:
        turns.insert(
            0,
            RawTurn(
                f"{raw_hash[:16]}:@{offset}:x",
                role,
                "text",
                "\n".join(texts),
                raw_hash,
                locator,
                at,
            ),
        )
    return turns


def _read_tabs(
    workspace: str,
    folder: str,
    value: object,
    cursors: Mapping[str, CursorEntry],
    stats: ScanStats,
) -> Iterator[SessionBatch]:
    raw = value if isinstance(value, bytes) else str(value).encode("utf-8")
    data = _loads(raw)
    tabs = data.get("tabs") if isinstance(data, Mapping) else None
    if not isinstance(tabs, list):
        stats.add("unknown_shape")
        return
    for tab in tabs:
        if not isinstance(tab, Mapping):
            continue
        tab_id = str(tab.get("tabId") or "")
        bubbles = tab.get("bubbles")
        if not tab_id or not isinstance(bubbles, list):
            stats.add("unknown_shape")
            continue
        locator = f"chattab:{workspace}:{tab_id}"
        tab_raw = json.dumps(tab, sort_keys=True).encode("utf-8")
        digest = sha256_hex(tab_raw)
        cursor = cursors.get(locator)
        if cursor is not None and cursor.digest == digest:
            stats.add("files_unchanged")
            continue
        turns: list[RawTurn] = []
        for bubble in bubbles:
            if not isinstance(bubble, Mapping):
                continue
            key = f"{locator}:{bubble.get('id') or len(turns)}"
            bubble_raw = json.dumps(bubble, sort_keys=True).encode("utf-8")
            stats.add("lines")
            turns.extend(
                _bubble_turns(
                    bubble,
                    {},
                    key,
                    sha256_hex(bubble_raw),
                    {"db": f"cursor-ws:{workspace}", "key": _CHATDATA, "tab": tab_id},
                )
            )
        stats.add("files_read")
        yield SessionBatch(
            RawSession(NAME, f"tab-{tab_id}", folder, "", str(tab.get("chatTitle") or "")),
            turns,
            CursorEntry(locator, len(tab_raw), 0.0, len(bubbles), digest),
        )


def _kv_raw(connection: sqlite3.Connection, key: str) -> bytes | None:
    try:
        row = connection.execute("SELECT value FROM cursorDiskKV WHERE key = ?", [key]).fetchone()
    except sqlite3.Error:
        return None
    if row is None or row[0] is None:
        return None
    value = row[0]
    raw = value if isinstance(value, bytes) else str(value).encode("utf-8")
    return raw if len(raw) <= _MAX_VALUE else None


def _kv(connection: sqlite3.Connection, key: str) -> object:
    raw = _kv_raw(connection, key)
    return None if raw is None else _loads(raw)


def _loads(raw: bytes | None) -> object:
    if raw is None:
        return None
    with suppress(json.JSONDecodeError, UnicodeDecodeError):
        return json.loads(raw)
    return None


def _workspace_folder(value: object) -> str | None:
    data = _loads(value if isinstance(value, bytes) else str(value or "").encode("utf-8"))
    if not isinstance(data, Mapping):
        return None
    ident = data.get("workspaceIdentifier")
    if not isinstance(ident, Mapping):
        return None
    return _uri_path(ident.get("uri"))


def _workspace_json_folder(path: Path) -> str | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return _uri_path(data.get("folder")) if isinstance(data, Mapping) else None


def _uri_path(uri: object) -> str | None:
    if isinstance(uri, Mapping):
        for key in ("fsPath", "path"):
            value = uri.get(key)
            if isinstance(value, str) and value:
                return value
        external = uri.get("external")
        uri = external if isinstance(external, str) else None
    if not isinstance(uri, str) or not uri:
        return None
    parts = urlsplit(uri)
    if parts.scheme not in ("file", ""):
        return None  # remote workspaces (ssh, wsl, dev containers) are outside the boundary
    return unquote(parts.path) or None


def _ms(value: object) -> datetime | None:
    if isinstance(value, (int, float)) and value > 0:
        seconds = value / 1000 if value > 10_000_000_000 else value
        with suppress(OverflowError, OSError, ValueError):
            return datetime.fromtimestamp(seconds, tz=UTC)
    if isinstance(value, str) and value:
        with suppress(ValueError):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def _cli_chat_cwd(chat_dir: Path) -> str:
    """Read workspace/cwd from ``meta.json`` next to ``store.db`` if present."""
    meta_file = chat_dir / "meta.json"
    if not meta_file.is_file():
        return ""
    try:
        raw = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(raw, Mapping):
        return ""
    for key in ("cwd", "workspace", "workspacePath", "root"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _cli_blob_turns(
    blob_id: str, idx: int, msg: Mapping[str, object], locator: str, at: datetime | None
) -> list[RawTurn]:
    role = str(msg.get("role") or "").lower()
    if role not in ("user", "assistant"):
        return []
    content = msg.get("content")
    turns: list[RawTurn] = []
    if isinstance(content, str):
        text = clean_user_text(content) if role == "user" else content.strip()
        if text:
            turns.append(
                RawTurn(
                    key=f"{blob_id}:{idx}",
                    role=role,
                    kind="text",
                    text=text,
                    raw_hash=sha256_hex(content.encode("utf-8")),
                    locator={"store": locator, "blob": blob_id},
                    at=at,
                )
            )
        return turns
    if not isinstance(content, list):
        return turns
    for bidx, block in enumerate(content):
        if not isinstance(block, Mapping):
            continue
        btype = str(block.get("type") or "")
        if btype == "text":
            raw_t = str(block.get("text") or "")
            text = clean_user_text(raw_t) if role == "user" else raw_t.strip()
            if text:
                turns.append(
                    RawTurn(
                        key=f"{blob_id}:{idx}:{bidx}",
                        role=role,
                        kind="text",
                        text=text,
                        raw_hash=sha256_hex(raw_t.encode("utf-8")),
                        locator={"store": locator, "blob": blob_id},
                        at=at,
                    )
                )
        elif btype in ("tool_use", "tool-call") and role == "assistant":
            tname = str(block.get("name") or block.get("toolName") or "")
            targs = block.get("input") or block.get("args") or {}
            if tname:
                turns.append(
                    RawTurn(
                        key=f"{blob_id}:{idx}:{bidx}",
                        role="assistant",
                        kind="tool_call",
                        text=tname,
                        raw_hash=sha256_hex(tname.encode("utf-8")),
                        locator={"store": locator, "blob": blob_id},
                        at=at,
                        files=paths_in(targs),
                        tool=tname,
                    )
                )
    return turns


def _read_cli_chat_db(
    db_path: Path,
    chat_id: str,
    cwd: str,
    cursors: Mapping[str, CursorEntry],
    stats: ScanStats,
) -> SessionBatch | None:
    """Read one ``cursor-agent`` ``store.db`` (``meta`` + JSON ``blobs``) read-only."""
    try:
        st = db_path.stat()
    except OSError:
        stats.add("db_unreadable")
        return None
    size, mtime = st.st_size, st.st_mtime
    wal = db_path.with_name(db_path.name + "-wal")
    with suppress(OSError):
        wst = wal.stat()
        size += wst.st_size
        mtime = max(mtime, wst.st_mtime)
    locator = f"cursor-cli:{home_relative(db_path)}"
    prev = cursors.get(locator)
    if prev is not None and prev.size == size and prev.mtime == mtime:
        stats.add("unchanged")
        return None
    try:
        conn = connect_ro(db_path)
    except sqlite3.Error:
        stats.add("db_unreadable")
        return None
    try:
        title = ""
        created_at: datetime | None = None
        with suppress(sqlite3.Error, ValueError):
            row = conn.execute("SELECT value FROM meta WHERE key = '0'").fetchone()
            if row and isinstance(row[0], str):
                meta_obj = json.loads(bytes.fromhex(row[0]).decode("utf-8"))
                if isinstance(meta_obj, Mapping):
                    title = str(meta_obj.get("name") or "")[:200]
                    created_at = _ms(meta_obj.get("createdAt"))
        try:
            blob_rows = conn.execute("SELECT id, data FROM blobs ORDER BY rowid").fetchall()
        except sqlite3.Error:
            stats.add("unknown_shape")
            return None
        turns: list[RawTurn] = []
        for idx, (blob_id, data) in enumerate(blob_rows):
            if not isinstance(data, (bytes, bytearray, str)):
                continue
            raw_bytes = data.encode("utf-8") if isinstance(data, str) else bytes(data)
            if not raw_bytes.lstrip().startswith(b"{"):
                continue  # protobuf/binary node; skip safely per ADR-063
            msg = _loads(raw_bytes)
            if isinstance(msg, Mapping):
                turns.extend(_cli_blob_turns(str(blob_id), idx, msg, locator, created_at))
        if not turns:
            return None
        stats.add("sessions")
        digest = sha256_hex(f"{chat_id}:{len(turns)}".encode())
        return SessionBatch(
            RawSession(NAME, f"cli-{chat_id}", cwd, title=title),
            turns,
            CursorEntry(locator, size, mtime, len(turns), digest),
        )
    finally:
        conn.close()
