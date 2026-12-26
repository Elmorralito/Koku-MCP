"""A lost engine reply is tried again. A write that was already sent is not."""

from __future__ import annotations

import os
import socket
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from koku.engine.client import SocketClient
from koku.engine.errors import EngineError

pytestmark = pytest.mark.skipif(
    not hasattr(socket, "AF_UNIX"), reason="AF_UNIX not available on Windows"
)


def _read(conn: socket.socket) -> None:
    buf = b""
    while b"\n" not in buf:
        chunk = conn.recv(65536)
        if not chunk:
            break
        buf += chunk


def _serve(
    path: Path, on_accept: Callable[[socket.socket], None]
) -> tuple[socket.socket, threading.Thread]:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    if path.exists():
        path.unlink()
    listener.bind(str(path))
    listener.listen(8)
    listener.settimeout(0.2)

    def loop() -> None:
        while True:
            try:
                conn, _addr = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                _read(conn)
                on_accept(conn)

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return listener, thread


def test_a_lost_read_is_sent_again() -> None:
    # macOS rejects an AF_UNIX path longer than 104 bytes.
    path = Path(f"/tmp/koku-retry-r-{os.getpid()}.sock")
    seen: list[int] = []
    answer = b'{"jsonrpc":"2.0","id":1,"result":{"env_id":"env-1"}}\n'

    def on_accept(conn: socket.socket) -> None:
        seen.append(1)
        if len(seen) == 3:
            conn.sendall(answer)

    listener, _thread = _serve(path, on_accept)
    try:
        found = SocketClient(path, timeout=0.2).resolve(Path("/tmp"))
    finally:
        listener.close()
        path.unlink(missing_ok=True)
    assert found == "env-1"
    assert len(seen) == 3


def test_a_sent_write_is_not_repeated() -> None:
    path = Path(f"/tmp/koku-retry-w-{os.getpid()}.sock")
    seen: list[int] = []
    hold = threading.Event()

    def on_accept(conn: socket.socket) -> None:
        seen.append(1)
        hold.wait(1)

    listener, _thread = _serve(path, on_accept)
    try:
        with pytest.raises(EngineError, match="CTX-IPC-001"):
            SocketClient(path, timeout=0.1)._call("admin.sync", {"env_id": "env-1"}, timeout=0.1)
    finally:
        hold.set()
        listener.close()
        path.unlink(missing_ok=True)
    assert len(seen) == 1
