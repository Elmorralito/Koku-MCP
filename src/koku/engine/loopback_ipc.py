"""Cross-platform authenticated ``127.0.0.1`` loopback IPC metadata (Windows + HTTP MCP).

Avoids ``pywin32`` named pipes and avoids Windows Firewall prompts by binding strictly to
``127.0.0.1`` on an ephemeral port with a random 256-bit ``X-Koku-Token`` stored in ``ipc.json``.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from koku import brand

LOOPBACK_HOST = "127.0.0.1"


@dataclass(frozen=True, slots=True)
class LoopbackEndpoint:
    """Active loopback listener coordinates and secret bearer token."""

    host: str
    port: int
    token: str
    pid: int

    def verify_token(self, candidate: str) -> bool:
        """Constant-time token check against ``X-Koku-Token`` header value."""
        if not candidate:
            return False
        return hmac.compare_digest(self.token, candidate)

    def to_dict(self) -> dict[str, object]:
        """Serialize endpoint coordinates for ``ipc.json``."""
        return {
            "host": self.host,
            "port": self.port,
            "token": self.token,
            "pid": self.pid,
        }


def ipc_meta_path(data_dir: Path) -> Path:
    """Canonical path to ``ipc.json`` inside ``data_dir``."""
    return data_dir / brand.IPC_META_FILENAME


def write_loopback_meta(data_dir: Path, port: int, *, token: str | None = None) -> LoopbackEndpoint:
    """Persist ``ipc.json`` atomically with restrictive permissions on POSIX."""
    data_dir.mkdir(parents=True, exist_ok=True)
    endpoint = LoopbackEndpoint(
        host=LOOPBACK_HOST,
        port=port,
        token=secrets.token_hex(32) if token is None else token,
        pid=os.getpid(),
    )
    target = ipc_meta_path(data_dir)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(endpoint.to_dict(), indent=2) + "\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    return endpoint


def read_loopback_meta(data_dir: Path) -> LoopbackEndpoint | None:
    """Read ``ipc.json`` when present and valid, else ``None``."""
    path = ipc_meta_path(data_dir)
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return None
    host = str(raw.get("host", ""))
    if host != LOOPBACK_HOST:
        return None
    return LoopbackEndpoint(
        host=host,
        port=int(raw["port"]),
        token=str(raw["token"]),
        pid=int(raw["pid"]),
    )
