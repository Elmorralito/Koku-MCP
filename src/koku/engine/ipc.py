"""Unix-socket JSON-RPC server. Mode 0600. Nothing listens on the network.

The dispatch table is generated from :data:`koku.contracts.METHODS`: each wire name maps to
one verb on one service of the engine. One request runs on a worker so the accept loop stays
free. A long poll (``events.poll``, ``mine.progress``) is answered on its own worker (at most
:data:`MAX_POLLERS` at once; past that it returns at once instead of waiting), so a mine can
report progress without holding up the poll. A second ordinary request, while one is already
running, is answered on the accept loop and waits for the writer lock.

Sensitivity handling: a request may carry query text, and an ``admin.recovery_key`` answer
carries the new recovery key for the CLI to show once. The bytes are parsed and dispatched and
are not logged. Error responses carry a code only.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import threading
from collections.abc import Mapping
from pathlib import Path

from koku.contracts import API_VERSION, MethodSpec, by_wire
from koku.engine.client import decode_message
from koku.engine.errors import EngineError
from koku.engine.service import Engine
from koku.security import fs_acl

#: The generated dispatch table: wire name → method spec (ADR-068).
_METHODS: dict[str, MethodSpec] = by_wire()
#: Long polls answered at the same time; one more is answered at once with what is there.
MAX_POLLERS = 8


class EngineServer:
    """Accepts one JSON-RPC request per connection and answers it."""

    def __init__(self, engine: Engine, path: Path) -> None:
        self._engine = engine
        self._path = path
        self._stop = threading.Event()
        self._pollers = threading.BoundedSemaphore(MAX_POLLERS)
        self._busy = threading.BoundedSemaphore(1)
        self._ipc_token: str | None = None
        use_loopback = path.suffix == ".json" or not hasattr(socket, "AF_UNIX")
        path.parent.mkdir(parents=True, exist_ok=True)
        if use_loopback:
            self._ipc_token = secrets.token_hex(32)
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                self._sock.bind(("127.0.0.1", 0))
                port = int(self._sock.getsockname()[1])
                self._sock.listen(8)
                self._sock.settimeout(0.2)
                self._write_loopback_descriptor(path, port, self._ipc_token)
            except OSError:
                self._sock.close()
                raise
        else:
            self._sock = socket.socket(getattr(socket, "AF_UNIX"), socket.SOCK_STREAM)  # noqa: B009
            if path.exists():
                path.unlink()
            try:
                self._sock.bind(str(path))
                fs_acl.harden_private_file(path)
                self._sock.listen(8)
                self._sock.settimeout(0.2)
            except OSError:
                self._sock.close()
                raise
        self._thread = threading.Thread(target=self._serve, name="koku-engine", daemon=True)

    @staticmethod
    def _write_loopback_descriptor(path: Path, port: int, token: str) -> None:
        payload = json.dumps({"host": "127.0.0.1", "port": port, "token": token}).encode("utf-8")
        scratch = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
        fd = fs_acl.open_private_exclusive(scratch)
        try:
            os.write(fd, payload)
            os.fsync(fd)
        except Exception:
            os.close(fd)
            scratch.unlink(missing_ok=True)
            raise
        os.close(fd)
        os.replace(scratch, path)
        fs_acl.fsync_dir(path.parent)

    def start(self) -> None:
        """Begin accepting connections."""
        self._thread.start()

    def close(self) -> None:
        """Stop accepting and close the socket."""
        self._stop.set()
        self._sock.close()
        self._thread.join(timeout=2)
        if self._ipc_token is not None and self._path.exists():
            self._path.unlink(missing_ok=True)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _addr = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            try:
                raw = _read(conn)
            except (OSError, EngineError):
                conn.close()
                continue
            if _blocking(raw) and self._pollers.acquire(blocking=False):
                worker = threading.Thread(
                    target=self._answer_poll, args=(conn, raw), name="koku-poll", daemon=True
                )
                worker.start()
                continue
            if self._busy.acquire(blocking=False):
                worker = threading.Thread(
                    target=self._answer_one, args=(conn, raw), name="koku-request", daemon=True
                )
                worker.start()
                continue
            self._answer(conn, raw, may_block=False)

    def _answer(self, conn: socket.socket, raw: bytes, *, may_block: bool) -> None:
        with conn:
            try:
                reply = _dispatch(
                    self._engine,
                    raw,
                    may_block=may_block,
                    expected_token=self._ipc_token,
                )
                conn.sendall(reply + b"\n")
            except (OSError, EngineError):
                return

    def _answer_poll(self, conn: socket.socket, raw: bytes) -> None:
        try:
            self._answer(conn, raw, may_block=True)
        finally:
            self._pollers.release()

    def _answer_one(self, conn: socket.socket, raw: bytes) -> None:
        try:
            self._answer(conn, raw, may_block=False)
        finally:
            self._busy.release()


def _read(conn: socket.socket) -> bytes:
    buf = b""
    while b"\n" not in buf:
        chunk = conn.recv(65536)
        if not chunk:
            break
        buf += chunk
        if len(buf) > 8_000_000:
            raise EngineError("CTX-IPC-001")
    if b"\n" not in buf:
        raise EngineError("CTX-IPC-001")
    return buf.split(b"\n", 1)[0]


def _blocking(raw: bytes) -> bool:
    """Whether ``raw`` asks for a method that may wait (a long poll)."""
    if b"events.poll" not in raw and b"mine.progress" not in raw:
        return False
    try:
        method = decode_message(raw).get("method")
    except EngineError:
        return False
    spec = _METHODS.get(method) if isinstance(method, str) else None
    return spec is not None and spec.blocking


def _dispatch(
    engine: Engine,
    raw: bytes,
    *,
    may_block: bool = True,
    expected_token: str | None = None,
) -> bytes:
    try:
        request = decode_message(raw)
    except EngineError as exc:
        return _error(None, exc.code)
    req_id = request.get("id")
    if expected_token is not None:
        supplied = request.get("ipc_token")
        if not isinstance(supplied, str) or not hmac.compare_digest(supplied, expected_token):
            return _error(req_id, "CTX-IPC-AUTH")
    method = request.get("method")
    params_raw = request.get("params", {})
    if not isinstance(method, str) or not isinstance(params_raw, dict):
        return _error(req_id, "CTX-IPC-001")
    params = {str(key): value for key, value in params_raw.items()}
    if params.get("api_version") != API_VERSION:
        return _error(req_id, "CTX-API-001")
    spec = _METHODS.get(method)
    if spec is not None and spec.blocking and not may_block:
        params["timeout_s"] = 0
    try:
        if spec is not None and spec.background:
            result = _invoke(engine, spec, params)
        else:
            with engine.interactive():
                result = _invoke(engine, spec, params)
    except EngineError as exc:
        return _error(req_id, exc.code)
    return json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}).encode("utf-8")


def _invoke(
    engine: Engine, spec: MethodSpec | None, params: Mapping[str, object]
) -> Mapping[str, object]:
    if spec is None:
        raise EngineError("CTX-IPC-002")
    call = spec.parse(params)
    target = getattr(getattr(engine.services, spec.service), spec.verb)
    return spec.shape(target(*call.args, **call.kwargs))


def _error(req_id: object, code: str) -> bytes:
    body = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": code}}
    return json.dumps(body).encode("utf-8")
