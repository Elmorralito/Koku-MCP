"""Long-running engine: the socket server plus the scheduler loop (docs/v1/04 §1, §6).

``koku engine`` runs this in the foreground until SIGINT or SIGTERM. One engine per OS
user: a second instance refuses to start while the socket answers. Socket activation through
launchd or systemd units is not shipped yet; run it from a terminal or a login item.

Sensitivity handling: nothing here sees user content beyond what ``Engine`` already handles.
Log lines carry counts and codes only.
"""

from __future__ import annotations

import contextlib
import json
import socket
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from koku.engine.errors import EngineError
from koku.engine.ipc import EngineServer
from koku.engine.service import IDLE_SECONDS, Engine

if TYPE_CHECKING:
    from koku.shim.http_transport import LoopbackMCPServer


def _loopback_answers(path: Path) -> bool:
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict) or meta.get("host") != "127.0.0.1":
            return False
        port = int(meta["port"])
    except (OSError, KeyError, TypeError, ValueError):
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        try:
            probe.connect(("127.0.0.1", port))
        except OSError:
            return False
    return True


def socket_answers(path: Path) -> bool:
    """True when something accepts connections on ``path`` (Unix socket or ``ipc.json``)."""
    if not path.exists():
        return False
    if path.suffix == ".json" or not hasattr(socket, "AF_UNIX"):
        return _loopback_answers(path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        try:
            probe.connect(str(path))
        except OSError:
            return False
    return True


def run(
    engine: Engine,
    path: Path,
    stop: threading.Event,
    *,
    poll_seconds: float = 5.0,
    idle_seconds: float = IDLE_SECONDS,
    http_port: int | None = None,
) -> None:
    """Serve ``engine`` on ``path`` (and optional loopback HTTP MCP), warm it, and tick."""
    if socket_answers(path):
        raise EngineError("CTX-ENG-001")
    server = EngineServer(engine, path)
    server.start()
    http_server: LoopbackMCPServer | None = None
    if http_port is not None:
        from koku.engine.http_mcp import build_http_mcp_server  # noqa: PLC0415

        http_server = build_http_mcp_server(engine, port=http_port)
        http_server.start()
    try:
        engine.warm(should_stop=stop.is_set)
        while not stop.is_set():
            # Last line of defence: the socket keeps serving whatever one tick raised.
            with contextlib.suppress(Exception):
                engine.tick(idle_seconds, should_stop=stop.is_set)
            stop.wait(poll_seconds)
    finally:
        if http_server is not None:
            http_server.close()
        server.close()
        if path.exists():
            path.unlink()
