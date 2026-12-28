"""Types shared by the source adapters.

Sensitivity handling: ``RawTurn.text`` is raw user content. It exists only in memory between
the adapter and the redaction stage, and is never logged or stored.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

SOURCES = ("claude_code", "cursor", "gemini_cli", "copilot_cli", "antigravity")


@dataclass(frozen=True, slots=True)
class RawTurn:
    """One message as read from a source, before redaction."""

    key: str
    role: str
    kind: str
    text: str
    raw_hash: str
    locator: Mapping[str, object]
    at: datetime | None = None
    files: tuple[str, ...] = ()
    tool: str = ""


@dataclass(frozen=True, slots=True)
class RawSession:
    """A conversation's metadata. ``cwd`` is the absolute folder the boundary is checked on."""

    source: str
    external_id: str
    cwd: str
    branch: str = ""
    title: str = ""


@dataclass(frozen=True, slots=True)
class CursorEntry:
    """Where reading stopped in one locator (a file or a database key)."""

    locator: str
    size: int
    mtime: float
    offset: int
    digest: str


@dataclass(slots=True)
class SessionBatch:
    """New turns of one session plus the cursor to store with them (one transaction)."""

    session: RawSession
    turns: list[RawTurn]
    cursor: CursorEntry


@dataclass(slots=True)
class ScanStats:
    """Counts only: what was read, admitted and skipped, by reason."""

    counts: Counter[str] = field(default_factory=Counter)

    def add(self, name: str, n: int = 1) -> None:
        """Add ``n`` to ``name``."""
        self.counts[name] += n

    def as_dict(self) -> dict[str, int]:
        """Plain dict for results and logs (counts only)."""
        return dict(sorted(self.counts.items()))


class Adapter(Protocol):
    """A source of sessions for one environment root."""

    name: str

    def scan(
        self,
        root: Path,
        cursors: Mapping[str, CursorEntry],
        stats: ScanStats,
        extra: tuple[Path, ...] = (),
    ) -> Iterator[SessionBatch]:
        """Yield batches of new turns of sessions ``Boundary(root, extra)`` admits."""


def sha256_hex(data: bytes) -> str:
    """Hex SHA-256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def inside(path: str, root: Path) -> bool:
    """Whether ``path`` is ``root`` or below it, compared on resolved absolute paths."""
    if not path:
        return False
    try:
        candidate = Path(path).expanduser().resolve()
        base = root.expanduser().resolve()
    except (OSError, RuntimeError):
        return False
    return candidate == base or base in candidate.parents


def _resolved(path: str | Path) -> Path | None:
    try:
        return Path(path).expanduser().resolve()
    except (OSError, RuntimeError):
        return None


@dataclass(frozen=True, slots=True)
class Boundary:
    """Which folders' sessions belong to an environment (ADR-057, ADR-072 D4).

    A folder is admitted when it is the root or below it, or when it is *exactly* one of the
    extra folders listed for the environment on this machine. Exact, because an extra folder is
    usually a parent of the project: "below it" would admit every sibling project too.
    """

    root: Path
    extra: frozenset[Path] = frozenset()

    @classmethod
    def of(cls, root: Path, extra: tuple[Path, ...] = ()) -> Boundary:
        """A boundary with its extra folders resolved once."""
        return cls(root, frozenset(p for p in map(_resolved, extra) if p is not None))

    def admits(self, path: str) -> bool:
        """Whether a session in ``path`` belongs to the environment."""
        if inside(path, self.root):
            return True
        if not self.extra or not path:
            return False
        return _resolved(path) in self.extra


def slug(path: str | Path) -> str:
    """A folder path as Claude Code and Cursor encode it in folder names (non-alnum → ``-``)."""
    text = str(path)
    return "".join(ch if ch.isalnum() else "-" for ch in text)


def folders_for(encoded: str, *, limit: int = 2) -> list[Path]:
    """Existing folders whose :func:`slug` (without leading/trailing ``-``) is ``encoded``.

    ``slug`` is lossy: ``/x/proj_x``, ``/x/proj.x`` and ``/x/proj/x`` all encode like
    ``/x/proj-x``. This walks the file system from ``/`` and follows only entries whose own slug
    is a prefix of what is left, so it reads a handful of directories. It stops after ``limit``
    matches: a caller only needs to know whether the name is ambiguous.
    """
    target = encoded.strip("-")
    found: list[Path] = []

    def walk(folder: Path, rest: str) -> None:
        if len(found) >= limit:
            return
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            if len(found) >= limit:
                return
            try:
                if not entry.is_dir():
                    continue
            except OSError:
                continue
            part = slug(entry.name)
            if rest == part:
                found.append(Path(entry.path))
            elif rest.startswith(part + "-"):
                walk(Path(entry.path), rest[len(part) + 1 :])

    if target:
        walk(Path("/"), target)
    return found


def paths_in(
    value: object, keys: tuple[str, ...] = ("file_path", "path", "notebook_path")
) -> tuple[str, ...]:
    """Path-like string arguments of a tool call, in order, without duplicates."""
    found: list[str] = []
    if isinstance(value, Mapping):
        for key in keys:
            item = value.get(key)
            if isinstance(item, str) and item and len(item) < 1024:
                found.append(item)
        many = value.get("paths")
        if isinstance(many, list):
            found.extend(str(item) for item in many if isinstance(item, str) and len(item) < 1024)
    return tuple(dict.fromkeys(found))


def relative_to(path: str, root: Path) -> str:
    """``path`` relative to ``root`` when it is inside, else the path unchanged."""
    try:
        candidate = Path(path)
        if not candidate.is_absolute():
            return path
        return candidate.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError, RuntimeError):
        return path


def home_relative(path: Path) -> str:
    """``path`` with the home directory written as ``~`` (the account name is personal data)."""
    text = path.as_posix()
    home = Path.home().as_posix()
    if text == home or text.startswith(home + "/"):
        return "~" + text[len(home) :]
    return text


def expand(locator: str) -> Path:
    """The path a :func:`home_relative` locator names."""
    return Path(locator).expanduser()


#: Tags whose content is what the user typed: the tags go, the words stay.
_KEEP_CONTENT = re.compile(r"</?(?:user_query|user_request|user_message)>", re.IGNORECASE)
#: A block an application injected into the user's message (attached skills, diffs, rules, links,
#: command output, reminders): a tag with ``_`` or ``-`` in its name, or a known one.
_INJECTED = re.compile(
    r"<((?:[a-z]+[_\-][a-z0-9_\-]+)|system-reminder|rules|attached_files|uploaded_documents)"
    r"(?:\s[^>]*)?>.*?</\1>",
    re.DOTALL | re.IGNORECASE,
)
_INJECTED_LINES = re.compile(r"^(?:DOM Path:|Position:|React Component:|HTML Element:).*$", re.M)


def program_of(command: str) -> str:
    """The program a shell command runs, skipping leading ``VAR=value`` words.

    Those words can carry secrets (``DB_PASS=... ./deploy``); only the program is ever stored.
    """
    for word in command.split():
        if "=" in word.split("/", 1)[0]:
            continue
        return word
    return ""


def clean_user_text(text: str) -> str:
    """The part of a user message the user wrote: injected blocks and their tags removed."""
    text = _KEEP_CONTENT.sub("", text)
    previous = None
    while previous != text:  # nested blocks
        previous = text
        text = _INJECTED.sub(" ", text)
    text = _INJECTED_LINES.sub("", text)
    return "\n".join(line.rstrip() for line in text.strip().splitlines()).strip()
