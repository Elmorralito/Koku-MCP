"""Default locations of the data directory and the engine socket (docs/v1/04 §5).

``KOKU_DATA_DIR`` and ``KOKU_SOCKET`` override the defaults. No DuckDB or mining imports:
the shim uses this module to find the engine.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def data_dir() -> Path:
    """Directory holding the registry and the environment files."""
    raw = os.environ.get("KOKU_DATA_DIR")
    if raw:
        directory = Path(raw)
    elif sys.platform == "darwin":
        directory = Path.home() / "Library" / "Application Support" / "koku"
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg else Path.home() / ".local" / "share"
        directory = base / "koku"
    return directory


def socket_path() -> Path:
    """Unix socket of the engine: ``$TMPDIR/koku.sock`` on macOS, the runtime dir on Linux."""
    raw = os.environ.get("KOKU_SOCKET")
    tmp = os.environ.get("TMPDIR") if sys.platform == "darwin" else None
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if raw:
        path = Path(raw)
    elif tmp:
        path = Path(tmp) / "koku.sock"
    elif runtime:
        path = Path(runtime) / "koku.sock"
    else:
        path = data_dir() / "koku.sock"
    return path
