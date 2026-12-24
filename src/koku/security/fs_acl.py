"""Cross-platform private file and directory permissions (Linux, macOS, Windows).

POSIX platforms enforce ``0o700`` directories, ``0o600`` files, and ``O_NOFOLLOW`` on exclusive
creation. Windows relies on per-user profile directories (``%LOCALAPPDATA%`` / ``%APPDATA%``)
and avoids POSIX-only ``chmod`` / directory-``fsync`` calls that fail or act as no-ops on NTFS.

Sensitivity handling: operates on paths and file descriptors only; never logs user content.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def ensure_private_dir(path: Path, *, platform: str = sys.platform) -> Path:
    """Create ``path`` (and parents) with owner-only permissions on POSIX."""
    if platform == "win32":
        path.mkdir(parents=True, exist_ok=True)
        return path
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def open_private_exclusive(path: Path, *, platform: str = sys.platform) -> int:
    """Open a new private file descriptor exclusively (``0o600`` + ``O_NOFOLLOW`` on POSIX)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if platform != "win32":
        flags |= getattr(os, "O_NOFOLLOW", 0)
        return os.open(path, flags, 0o600)
    return os.open(path, flags, 0o600)


def harden_private_file(path: Path, *, platform: str = sys.platform) -> None:
    """Set ``0o600`` on POSIX; no-op on Windows where NTFS user-profile ACLs govern."""
    if platform != "win32":
        path.chmod(0o600)


def fsync_dir(directory: Path, *, platform: str = sys.platform) -> None:
    """Flush directory metadata on POSIX; safe no-op on Windows (cannot ``os.open`` a folder)."""
    if platform == "win32":
        return
    folder = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
