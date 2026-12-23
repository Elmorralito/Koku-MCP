"""Pre-migration snapshots (docs/v1/04 §7 and §9: "restore from snapshots/" before a migrate).

A snapshot is a byte-for-byte copy of the encrypted file taken right before a forward schema
migration runs, so a migration that fails partway or turns out to be unwanted can be undone by
restoring the copy with the same data key. Snapshots follow their file: a move renames them, a
key rotation re-encrypts them and a purge deletes them (ADR-025). Otherwise nothing deletes
one; retention is future work (docs/v1/31, §32).

Sensitivity handling: this module only copies and renames bytes. It never reads, decrypts or
logs the file's content.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

_DIR_NAME = "snapshots"
_STAMP = "%Y%m%dT%H%M%S%f"


def snapshot_dir(path: Path) -> Path:
    """Where ``path``'s snapshots live: a ``snapshots/`` folder beside the file."""
    return path.parent / _DIR_NAME


def snapshot_pre_migration(path: Path, *, from_version: int) -> Path:
    """Copy ``path`` (and its ``.wal`` sidecar, if one exists) before migrating it forward.

    ``path`` must already be closed; copying a file DuckDB still has open is not attempted.
    Returns the copy's path. Raises ``OSError`` on a copy failure, same as the caller's other
    file operations; a failed snapshot should stop the migration, not run it unprotected.
    """
    directory = snapshot_dir(path)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(tz=UTC).strftime(_STAMP)
    target = directory / f"{path.stem}.v{from_version}.{stamp}{path.suffix}"
    shutil.copy2(path, target)
    wal = path.with_name(path.name + ".wal")
    if wal.exists():
        shutil.copy2(wal, target.with_name(target.name + ".wal"))
    return target


def list_snapshots(path: Path) -> tuple[Path, ...]:
    """Existing snapshots for ``path``, oldest first. Empty when none were ever taken."""
    directory = snapshot_dir(path)
    if not directory.is_dir():
        return ()
    return tuple(sorted(directory.glob(f"{path.stem}.v*{path.suffix}")))


def renamed_snapshot(snapshot: Path, source: Path, target: Path) -> Path:
    """Where ``snapshot`` of ``source`` goes when the file is copied to ``target``.

    The version and timestamp are kept, so :func:`list_snapshots` finds the copy for ``target``.
    """
    return snapshot_dir(target) / (target.stem + snapshot.name[len(source.stem) :])


def move_snapshots(source: Path, target: Path) -> tuple[Path, ...]:
    """Rename ``source``'s snapshots, and their ``.wal`` sidecars, to belong to ``target``.

    For a copy under the same key, such as a moved environment (ADR-025). A snapshot keeps
    the bytes it was taken with: restoring one brings back the file as it was then.
    """
    moved: list[Path] = []
    for snapshot in list_snapshots(source):
        renamed = renamed_snapshot(snapshot, source, target)
        renamed.parent.mkdir(parents=True, exist_ok=True)
        wal = snapshot.with_name(f"{snapshot.name}.wal")
        if wal.exists():
            wal.replace(renamed.with_name(f"{renamed.name}.wal"))
        snapshot.replace(renamed)
        moved.append(renamed)
    return tuple(moved)
