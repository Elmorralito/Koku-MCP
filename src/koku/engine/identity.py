"""Durable environment identity (ADR-025; docs/v1/04 §5; docs/v1/09 §1 step 1).

A root inside a git work tree is known by its repository's root commits, its ``origin`` remote
and its path inside the work tree, so a moved or freshly cloned repository is recognised at a
new path. A shallow clone's oldest commit changes as it fetches, so a shallow clone counts as a
folder. A folder carries an extended attribute, ``user.koku.env``, holding only its
environment id; a move keeps it. Where neither works the path is the identity, as before.

Sensitivity handling: paths and remote URLs are user content and are not logged. The remote is
kept only as a SHA-256 of its normalized form, so no URL or credential is stored.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from functools import cache
from pathlib import Path

MARKER = "user.koku.env"
_ENV_ID = re.compile(r"env-[0-9a-f]{16}")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
_SCP = re.compile(r"(?:[^@/]+@)?([^:/]+):(.*)")
_GIT_SECONDS = 10.0
_MARKER_BYTES = 64


@dataclass(frozen=True, slots=True)
class Identity:
    """What a root is beyond its path: ``git``, ``folder`` (a marker) or ``path``."""

    kind: str
    git_roots: str = ""
    git_remote: str = ""
    git_prefix: str = ""

    def same_source(self, other: Identity) -> bool:
        """The same repository, from the same remote, at the same place in it."""
        return self.kind == "git" and self == other

    def same_history(self, other: Identity) -> bool:
        """The same repository at the same place in it, whatever its remote is now."""
        return (
            self.kind == other.kind == "git"
            and self.git_roots == other.git_roots
            and self.git_prefix == other.git_prefix
        )


FOLDER = Identity("folder")
PATH = Identity("path")


def probe_git(root: Path) -> Identity | None:
    """The git identity of ``root``.

    ``None`` outside a work tree, in a shallow clone, before the first commit, or without git.
    Reads the repository only; no hook runs and nothing is written.
    """
    head = _git(root, "rev-parse", "--is-shallow-repository", "--show-prefix")
    if head is None:
        return None
    lines = head.split("\n")
    if lines[0] != "false":
        return None
    commits = sorted(set((_git(root, "rev-list", "--max-parents=0", "HEAD") or "").split()))
    if not commits:
        return None
    remote = _git(root, "config", "--get", "remote.origin.url") or ""
    prefix = lines[1].strip("/") if len(lines) > 1 else ""
    return Identity("git", ",".join(commits), remote_digest(remote), prefix)


def remote_digest(url: str) -> str:
    """SHA-256 of :func:`normalize_remote`, or ``""`` when there is no remote."""
    if not url.strip():
        return ""
    return hashlib.sha256(normalize_remote(url).encode("utf-8")).hexdigest()


def normalize_remote(url: str) -> str:
    """``host/path`` for a remote URL: no scheme, user, password, port, or ``.git``.

    ``git@github.com:example/repo.git`` and ``https://github.com/example/repo`` are the same
    remote. A local path is kept as a path.
    """
    text = url.strip()
    scheme = _SCHEME.match(text)
    if scheme is not None:
        authority, _slash, path = text[scheme.end() :].partition("/")
        host = authority.rpartition("@")[2].partition(":")[0]
    else:
        scp = _SCP.fullmatch(text)
        if scp is None:
            return _trim(text)
        host, path = scp.group(1), scp.group(2)
    return f"{host.lower()}/{_trim(path)}"


def read_marker(root: Path) -> str | None:
    """The environment id in ``root``'s marker; ``None`` when there is none or no support."""
    raw = _get_marker(root)
    if raw is None:
        return None
    try:
        value = raw.decode("ascii")
    except UnicodeDecodeError:
        return None
    return value if _ENV_ID.fullmatch(value) else None


def write_marker(root: Path, env_id: str) -> bool:
    """Mark ``root`` as ``env_id``'s folder. False when the folder or its file system refuses."""
    if not _ENV_ID.fullmatch(env_id):
        return False
    return _set_marker(root, env_id.encode("ascii"))


def clear_marker(root: Path, env_id: str) -> None:
    """Remove ``root``'s marker when it names ``env_id``. A failure is ignored."""
    if read_marker(root) == env_id:
        _remove_marker(root)


def _trim(path: str) -> str:
    return path.strip("/").removesuffix(".git").rstrip("/")


def _git(root: Path, *args: str) -> str | None:
    git = shutil.which("git")
    if git is None:
        return None
    # Only the root decides: GIT_DIR and friends from the caller's shell would override -C.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        result = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [git, "-C", str(root), *args],
            capture_output=True,
            check=False,
            timeout=_GIT_SECONDS,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return os.fsdecode(result.stdout).strip()


if sys.platform == "darwin":
    # Python's os module has no xattr calls on macOS; libc's take a position and options.

    @cache
    def _libc() -> ctypes.CDLL:
        lib = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        text, size, flags = ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int
        lib.getxattr.argtypes = (text, text, ctypes.c_void_p, size, ctypes.c_uint32, flags)
        lib.getxattr.restype = ctypes.c_ssize_t
        lib.setxattr.argtypes = (text, text, text, size, ctypes.c_uint32, flags)
        lib.setxattr.restype = flags
        lib.removexattr.argtypes = (text, text, flags)
        lib.removexattr.restype = flags
        return lib

    def _get_marker(path: Path) -> bytes | None:
        buffer = ctypes.create_string_buffer(_MARKER_BYTES)
        size: int = _libc().getxattr(
            os.fsencode(path), MARKER.encode(), buffer, _MARKER_BYTES, 0, 0
        )
        return None if size < 0 else buffer.raw[:size]

    def _set_marker(path: Path, value: bytes) -> bool:
        done: int = _libc().setxattr(os.fsencode(path), MARKER.encode(), value, len(value), 0, 0)
        return done == 0

    def _remove_marker(path: Path) -> None:
        _libc().removexattr(os.fsencode(path), MARKER.encode(), 0)

elif sys.platform == "linux":

    def _get_marker(path: Path) -> bytes | None:
        try:
            return os.getxattr(path, MARKER)
        except OSError:
            return None

    def _set_marker(path: Path, value: bytes) -> bool:
        try:
            os.setxattr(path, MARKER, value)
        except OSError:
            return False
        return True

    def _remove_marker(path: Path) -> None:
        try:
            os.removexattr(path, MARKER)
        except OSError:
            return

else:

    def _get_marker(_path: Path) -> bytes | None:
        return None

    def _set_marker(_path: Path, _value: bytes) -> bool:
        return False

    def _remove_marker(_path: Path) -> None:
        return
