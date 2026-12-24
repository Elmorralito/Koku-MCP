"""Default locations of the data/config directories and the engine IPC endpoint.

Supports Linux (XDG), macOS (Application Support / TMPDIR), and Windows
(``%LOCALAPPDATA%`` / ``%APPDATA%`` + authenticated loopback ``ipc.json`` descriptor).
``KOKU_DATA_DIR``, ``KOKU_CONFIG_DIR`` and ``KOKU_SOCKET`` override the defaults. No DuckDB or
mining imports: the shim uses this module to find the engine.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path


def data_dir(*, platform: str = sys.platform, environ: Mapping[str, str] | None = None) -> Path:
    """Directory holding the registry, vaults and logs."""
    env = os.environ if environ is None else environ
    raw = env.get("KOKU_DATA_DIR")
    if raw:
        return Path(raw)
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "koku"
    if platform == "win32":
        local_app = env.get("LOCALAPPDATA")
        base = Path(local_app) if local_app else Path.home() / "AppData" / "Local"
        return base / "koku"
    xdg = env.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "koku"


def config_dir(*, platform: str = sys.platform, environ: Mapping[str, str] | None = None) -> Path:
    """Directory holding user configuration (``connectors.yaml``, plugin manifests)."""
    env = os.environ if environ is None else environ
    raw = env.get("KOKU_CONFIG_DIR")
    if raw:
        return Path(raw)
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "koku"
    if platform == "win32":
        roaming = env.get("APPDATA")
        base = Path(roaming) if roaming else Path.home() / "AppData" / "Roaming"
        return base / "koku"
    xdg = env.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "koku"


def socket_path(*, platform: str = sys.platform, environ: Mapping[str, str] | None = None) -> Path:
    """Engine IPC location: Unix socket on POSIX, loopback ``ipc.json`` descriptor on Windows."""
    env = os.environ if environ is None else environ
    raw = env.get("KOKU_SOCKET")
    if raw:
        return Path(raw)
    if platform == "win32":
        return data_dir(platform=platform, environ=env) / "ipc.json"
    tmp = env.get("TMPDIR") if platform == "darwin" else None
    if tmp:
        return Path(tmp) / "koku.sock"
    runtime = env.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "koku.sock"
    return data_dir(platform=platform, environ=env) / "koku.sock"
