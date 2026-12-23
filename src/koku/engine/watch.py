"""File scanning for environment roots (docs/v1/04 §2.1 step 1, §11).

The engine polls each root on its scheduler tick: ``stat()`` first, and only a file whose
``(mtime_ns, size)`` changed since the last tick is handed back as a candidate. The engine then
compares the source hash with the stored ``asset_hash`` before re-mining. There are no OS
event APIs and no ``watchdog`` dependency (ADR-013). Hidden directories, ``.git``,
``node_modules`` and virtualenvs are skipped. Inside a git work tree the files are the ones git
does not ignore, and a stored file that git now ignores counts as removed (ADR-022). File
contents are not read here.

Sensitivity handling: returned paths are user content. Callers must not log them.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from stat import S_ISDIR, S_ISLNK, S_ISREG

from koku.mining.documents import DOCUMENT_SUFFIXES, documents_available

_SKIP_DIRS = frozenset({".git", ".venv", "node_modules", "__pycache__", ".hg", ".svn"})
#: ``.cursor`` holds instruction rules (docs/v1/09 step 4). Other hidden directories stay skipped.
_ALLOW_HIDDEN = frozenset({".cursor"})
#: Extra root folders a mine reads. ``docs`` is the docs folder. ``.agents/skills`` is the only
#: part of ``.agents`` that is read. A caller passes another tuple to change either.
DEFAULT_FOLDERS = ("docs", ".agents/skills")
MINEABLE = frozenset(
    {
        ".md",
        ".mdc",
        ".html",
        ".htm",
        ".csv",
        ".json",
        ".toml",
        ".yaml",
        ".yml",
        ".xlsx",
        ".sql",
        ".proto",
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
    }
)
#: PDF, Word and PowerPoint are mined only when a converter is installed (ADR-044).
if documents_available():
    MINEABLE = MINEABLE | DOCUMENT_SUFFIXES
_CAP = 2000
_SYNC_CAP = 20000
_GIT_SECONDS = 60.0


def folder_trees(folders: Sequence[str]) -> tuple[tuple[str, ...], ...]:
    """Relative folder paths as part tuples. A path that contains ``..`` is left out."""
    trees: list[tuple[str, ...]] = []
    for raw in folders:
        parts = tuple(part for part in PurePosixPath(raw.strip()).parts if part not in {"", "."})
        if parts and ".." not in parts:
            trees.append(parts)
    return tuple(trees)


#: Top-level names from :data:`DEFAULT_FOLDERS` that the ordinary walk would already enter.
#: They are read only when the mine's ``folders`` still names them.
_GATED = tuple(tree[0] for tree in folder_trees(DEFAULT_FOLDERS) if not tree[0].startswith("."))


def _walk(root: Path, cap: int, *, include: Sequence[str] = DEFAULT_FOLDERS) -> list[Path]:
    listing = _git_listing(root)
    if listing:
        return _eligible(root, listing, include=include)[:cap]
    return _walk_tree(root, cap, include=include)


def _git_listing(root: Path) -> list[str] | None:
    """Paths under ``root``, relative to it, that git tracks or does not ignore.

    ``None`` outside a work tree or without git; empty when git ignores ``root`` itself, which
    the caller then walks as a plain folder. Reads the index and the ignore rules only: no hook
    runs and nothing is written. Paths are user content and are not logged.
    """
    git = shutil.which("git")
    if git is None:
        return None
    command = [git, "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard"]
    try:
        result = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [*command, "-z"],
            capture_output=True,
            check=False,
            timeout=_GIT_SECONDS,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return [item for item in os.fsdecode(result.stdout).split("\0") if item]


def _eligible(
    root: Path, listing: list[str], *, include: Sequence[str] = DEFAULT_FOLDERS
) -> list[Path]:
    """The mineable files of a git listing, resolved and sorted, with the walk's skip rules.

    Each directory is resolved once and each file costs one ``lstat``: a ``resolve()`` per
    file stats every component of its path, which on a 120k-path monorepo took most of the
    first scan. ``include`` is the mine's folder list.
    """
    base = root.resolve()
    trees = folder_trees(include)
    directories: dict[tuple[str, ...], Path | None] = {(): base}
    found: list[Path] = []
    for item in listing:
        *folders, name = item.split("/")
        if _skipped_parts(folders, trees):
            continue
        if _suffix(name).casefold() not in MINEABLE and name != "CODEOWNERS":
            continue
        folder = _directory(tuple(folders), directories)
        if folder is None:
            continue
        path = folder / name
        try:
            mode = path.lstat().st_mode
        except OSError:
            continue
        if S_ISREG(mode):
            found.append(path)
        elif S_ISLNK(mode) and path.is_file():
            found.append(path.resolve())
    return sorted(found, key=_path_order)


def _suffix(name: str) -> str:
    """``PurePosixPath(name).suffix`` for a single path component."""
    dot = name.rfind(".")
    return name[dot:] if 0 < dot < len(name) - 1 else ""


def _path_order(path: Path) -> list[str]:
    """Sort key that orders like ``Path`` on POSIX, compared in C rather than per pair."""
    return str(path).split("/")


def _directory(parts: tuple[str, ...], seen: dict[tuple[str, ...], Path | None]) -> Path | None:
    """The resolved directory at ``parts`` below the resolved root, or ``None`` if not one."""
    if parts in seen:
        return seen[parts]
    parent = _directory(parts[:-1], seen)
    resolved: Path | None = None
    if parent is not None:
        path = parent / parts[-1]
        try:
            mode = path.lstat().st_mode
        except OSError:
            mode = 0
        if S_ISDIR(mode):
            resolved = path
        elif S_ISLNK(mode) and path.is_dir():
            resolved = path.resolve()
    seen[parts] = resolved
    return resolved


def _skipped_parts(folders: Sequence[str], trees: Sequence[tuple[str, ...]]) -> bool:
    """Whether ``folders``, relative to the walk root, is outside this mine."""
    path = tuple(folders)
    for index, part in enumerate(path):
        if part in _SKIP_DIRS:
            return True
        hidden = part.startswith(".") and part not in _ALLOW_HIDDEN
        # A hidden folder is read only at the root, and only inside one included tree.
        if hidden and (index != 0 or not _in_trees(path, trees)):
            return True
    return bool(path) and path[0] in _GATED and not _in_trees(path, trees)


def _in_trees(path: tuple[str, ...], trees: Sequence[tuple[str, ...]]) -> bool:
    """Whether ``path`` is inside one included tree, or a folder the walk must cross to reach it."""
    return any(tree[: len(path)] == path or path[: len(tree)] == tree for tree in trees)


def _walk_tree(root: Path, cap: int, *, include: Sequence[str] = DEFAULT_FOLDERS) -> list[Path]:
    trees = folder_trees(include)
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath).relative_to(root).parts
        dirnames[:] = sorted(name for name in dirnames if not _skipped_parts((*here, name), trees))
        for name in sorted(filenames):
            suffix = PurePosixPath(name).suffix.casefold()
            if suffix not in MINEABLE and name != "CODEOWNERS":
                continue
            found.append(Path(dirpath, name).resolve())
            if len(found) >= cap:
                return found
    return found


def scan_unmined(
    root: Path, known_uris: set[str], *, include: Sequence[str] = DEFAULT_FOLDERS
) -> tuple[str, ...]:
    """Mineable files under ``root`` whose resolved path is not in ``known_uris``.

    The result is sorted and capped. Paths are not logged. ``include`` is the mine's folder list.
    """
    if not root.is_dir():
        return ()
    found: list[str] = []
    for path in _walk(root, _CAP + len(known_uris), include=include):
        uri = path.as_posix()
        if uri in known_uris:
            continue
        found.append(uri)
        if len(found) >= _CAP:
            break
    return tuple(sorted(found))


@dataclass(frozen=True, slots=True)
class Changes:
    """Files whose stat changed since the last poll, and stored assets that are gone."""

    candidates: tuple[Path, ...]
    removed: tuple[str, ...]


class Watcher:
    """Remembers ``(mtime_ns, size)`` per file and environment between polls.

    The unmined list is computed on the first read and again inside :meth:`changes`.
    ``define`` and ``status`` read that cache; they do not walk the tree on every call.
    """

    def __init__(self) -> None:
        self._seen: dict[str, dict[str, tuple[int, int]]] = {}
        self._unmined: dict[str, tuple[str, ...]] = {}
        self._unmined_ready: set[str] = set()

    def poll(self, root: Path | None = None, known_uris: set[str] | None = None) -> tuple[str, ...]:
        """A fresh unmined scan. Callers that can use the cache should use :meth:`unmined`."""
        if root is None:
            return ()
        return scan_unmined(root, set() if known_uris is None else known_uris)

    def unmined(self, key: str, root: Path | None, known_uris: set[str]) -> tuple[str, ...]:
        """Cached unmined paths. The first call scans; later calls reuse the last poll.

        ``known_uris`` is applied to the cache so a file mined since the poll drops out
        without another walk. Paths are user content and are not logged.
        """
        if key not in self._unmined_ready:
            if root is None:
                return ()
            found = scan_unmined(root, known_uris)
            self._unmined[key] = found
            self._unmined_ready.add(key)
            return found
        return tuple(uri for uri in self._unmined.get(key, ()) if uri not in known_uris)

    def changes(
        self,
        key: str,
        root: Path,
        known_uris: set[str],
        *,
        include: Sequence[str] = DEFAULT_FOLDERS,
    ) -> Changes:
        """Candidates to re-mine under ``root`` and known uris that no longer exist.

        The first poll for ``key`` returns every mineable file; the engine's hash check keeps
        unchanged ones from being re-mined. ``include`` names the extra root folders this mine
        reads. Paths are not logged.
        """
        if not root.is_dir():
            return Changes((), ())
        previous = self._seen.get(key, {})
        current: dict[str, tuple[int, int]] = {}
        candidates: list[Path] = []
        listing = _git_listing(root)
        paths = (
            _eligible(root, listing, include=include)
            if listing
            else _walk_tree(root, _SYNC_CAP, include=include)
        )
        eligible = {path.as_posix() for path in paths} if listing else None
        for path in paths[:_SYNC_CAP]:
            try:
                stat = path.stat()
            except OSError:
                continue
            uri = path.as_posix()
            signature = (stat.st_mtime_ns, stat.st_size)
            current[uri] = signature
            if previous.get(uri) != signature:
                candidates.append(path)
        self._seen[key] = current
        pending = [uri for uri in sorted(current) if uri not in known_uris]
        self._unmined[key] = tuple(pending[:_CAP])
        self._unmined_ready.add(key)
        inside = root.resolve()
        removed = tuple(
            sorted(
                uri
                for uri in known_uris
                if _is_gone(uri)
                or (
                    eligible is not None
                    and uri not in eligible
                    and Path(uri).is_relative_to(inside)
                )
            )
        )
        return Changes(tuple(candidates), removed)

    def defer(self, key: str, paths: tuple[Path, ...]) -> None:
        """Forget the stats of ``paths`` so the next poll offers them again."""
        seen = self._seen.get(key)
        if seen is None:
            return
        for path in paths:
            seen.pop(path.as_posix(), None)

    def forget(self, key: str) -> None:
        """Drop what is remembered for ``key``, so the next poll re-checks every file."""
        self._seen.pop(key, None)
        self._unmined.pop(key, None)
        self._unmined_ready.discard(key)


def _is_gone(uri: str) -> bool:
    path = Path(uri)
    return path.is_absolute() and not path.exists()
