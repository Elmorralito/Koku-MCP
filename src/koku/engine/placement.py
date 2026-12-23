"""Where an environment lives: its id, file names and whether a root is still its own (ADR-025).

These are the decisions ``Engine`` makes when a root is set up, moved or cloned. They read the
registry record and the root, and write nothing except a folder's marker file.
"""

from __future__ import annotations

import re
import secrets
from pathlib import Path

from koku.engine.identity import FOLDER, PATH, Identity, probe_git, read_marker, write_marker
from koku.engine.registry import EnvironmentRecord


def new_env_id() -> str:
    """A random id. A path hash would collide when a new repository takes a moved one's path."""
    return "env-" + secrets.token_hex(8)


def next_file_name(record: EnvironmentRecord) -> str:
    """``env-….duckdb`` becomes ``env-….1.duckdb``, then ``.2``: one name per data key."""
    match = re.fullmatch(rf"{re.escape(record.env_id)}(?:\.(\d+))?\.duckdb", record.file_name)
    generation = int(match.group(1)) + 1 if match is not None and match.group(1) else 1
    return f"{record.env_id}.{generation}.duckdb"


def identity_here(where: Path, env_id: str, git: Identity | None) -> Identity:
    """The identity to record for ``env_id`` at ``where``; a folder gets its marker written."""
    if git is not None:
        return git
    return FOLDER if write_marker(where, env_id) else PATH


def carries(record: EnvironmentRecord, git: Identity | None, marker: str | None) -> bool:
    """Whether the root being set up is ``record``'s repository or folder (ADR-025)."""
    known = record.identity
    if known is None:
        return False
    if known.kind == "git":
        return git is not None and known.same_source(git)
    return known.kind == "folder" and marker == record.env_id


def is_gone(record: EnvironmentRecord) -> bool:
    """Whether ``record``'s own root no longer holds it: a move, not a second clone."""
    root = Path(record.root)
    if not root.is_dir():
        return True
    known = record.identity
    if known is not None and known.kind == "git":
        here = probe_git(root)
        return here is None or not here.same_history(known)
    return read_marker(root) != record.env_id


def is_replaced(record: EnvironmentRecord, where: Path, git: Identity | None) -> bool:
    """Whether ``record``'s registered root now holds a different repository or folder.

    Only positive evidence counts: another history in git, or a marker naming another
    environment. A root git can no longer describe, or one without a marker, keeps its
    environment, as the path did before identities were recorded.
    """
    known = record.identity
    if known is None or known.kind == "path":
        return False
    if known.kind == "git":
        return git is not None and not git.same_history(known)
    marker = read_marker(where)
    return marker is not None and marker != record.env_id
