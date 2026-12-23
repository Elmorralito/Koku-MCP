"""Long-running engine: the socket server plus the scheduler loop (docs/v1/04 §1, §6).

``koku engine`` runs this in the foreground until SIGINT or SIGTERM. One engine per OS
user: a second instance refuses to start while the socket answers. Socket activation through
launchd or systemd units is not shipped yet; run it from a terminal or a login item.

Sensitivity handling: nothing here sees user content beyond what ``Engine`` already handles.
Log lines carry counts and codes only.
"""

from __future__ import annotations

import contextlib
import socket
import threading
from pathlib import Path

from koku.engine.errors import EngineError
from koku.engine.ipc import EngineServer
from koku.engine.service import IDLE_SECONDS, Engine


def socket_answers(path: Path) -> bool:
    """True when something accepts connections on ``path``."""
    if not path.exists():
        return False
    af_unix: int = getattr(socket, "AF_UNIX", 1)
    with socket.socket(af_unix, socket.SOCK_STREAM) as probe:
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
) -> None:
    """Serve ``engine`` on ``path``, warm it, and tick the scheduler until ``stop`` is set."""
    if socket_answers(path):
        raise EngineError("CTX-ENG-001")
    server = EngineServer(engine, path)
    server.start()
    try:
        engine.warm(should_stop=stop.is_set)
        while not stop.is_set():
            # Last line of defence: the socket keeps serving whatever one tick raised.
            with contextlib.suppress(Exception):
                engine.tick(idle_seconds, should_stop=stop.is_set)
            stop.wait(poll_seconds)
    finally:
        server.close()
        if path.exists():
            path.unlink()
