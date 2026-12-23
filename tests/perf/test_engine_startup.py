"""Engine cold start: from spawning ``koku engine`` to the socket answering (docs/v2/08 §10).

The target is v1 G1, a 1.5 s cold start. The service layer builds every service at start, so
this pins that the composition root stays cheap: heavy objects (encoders, adapters, redaction
models) must stay lazy. Each run is a new interpreter, timed until ``admin.ping`` answers.
Opt-in: ``KOKU_PERF=1 poetry run pytest tests/perf -s``.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(not os.environ.get("KOKU_PERF"), reason="set KOKU_PERF=1"),
]

TARGET_MS = 1500
RUNS = 5
_START = "import sys; from koku.cli import main; sys.exit(main(['engine', '--idle', '600']))"


def _answers(path: Path) -> bool:
    request = {"jsonrpc": "2.0", "id": 1, "method": "admin.ping", "params": {"api_version": 1}}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(1)
            sock.connect(str(path))
            sock.sendall(json.dumps(request).encode("utf-8") + b"\n")
            return b"api_version" in sock.recv(4096)
    except OSError:
        return False


def _start_once(data: Path, path: Path) -> float:
    path.unlink(missing_ok=True)
    env = {
        **os.environ,
        "KOKU_DATA_DIR": str(data),
        "KOKU_SOCKET": str(path),
        "KOKU_MASTER_KEY": secrets.token_hex(32),
    }
    started = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, "-c", _START],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        while not _answers(path):
            assert proc.poll() is None, f"the engine exited with {proc.returncode}"
            assert time.monotonic() - started < 30, "the engine did not answer in 30 s"
            time.sleep(0.005)
        return (time.monotonic() - started) * 1000
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_engine_cold_start_is_under_target(tmp_path: Path) -> None:
    path = Path(f"/tmp/koku-start-{os.getpid()}.sock")  # AF_UNIX paths are short
    try:
        times = [_start_once(tmp_path / f"data-{run}", path) for run in range(RUNS)]
    finally:
        path.unlink(missing_ok=True)
    median = statistics.median(times)
    print(f"engine cold start: median {median:.0f} ms, max {max(times):.0f} ms (n={RUNS})")
    assert median <= TARGET_MS
