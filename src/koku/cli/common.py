"""What every command shares: the engine client, the key store and the error phrases."""

from __future__ import annotations

import os
import sys

from koku.engine import daemon
from koku.engine.client import Client, SocketClient
from koku.engine.errors import EngineError
from koku.engine.keys import KeyringStore, KeyStore, StaticKeyStore
from koku.engine.paths import data_dir, socket_path
from koku.engine.service import Engine

PHRASES = {
    "CTX-ENV-001": "no environment for this directory; run `koku setup <root>`, "
    "which also picks up a moved one",
    "CTX-ENV-002": "domain or sensitivity is not valid",
    "CTX-ENV-003": "more than one moved environment matches this root; "
    "run `koku setup <root> --env <id>`",
    "CTX-ENV-004": "this root conflicts with a registered environment; set that one up where "
    "its files are now, purge it, or pass --env <id>",
    "CTX-QRY-001": "statement not found",
    "CTX-QRY-002": "query parameters are not valid",
    "CTX-KEY-001": "environment key was rejected; if the keychain entry was lost, "
    "`koku recover` restores it with the recovery key",
    "CTX-KEY-002": "the master key comes from KOKU_MASTER_KEY, which koku cannot replace",
    "CTX-KEY-003": "no recovery key was issued for this data directory",
    "CTX-KEY-004": "the recovery key was rejected: mistyped, or issued for another data directory",
    "CTX-KEY-005": "a recovery key is already issued; run again with --yes to replace it",
    "CTX-KEY-006": "no OS keychain backend available; set KOKU_MASTER_KEY or unlock SecretService",
    "CTX-STO-070": "a data file is missing or damaged; restore the data directory from a backup",
    "CTX-STO-072": "a data file could not be copied (is the disk full?); nothing changed",
    "CTX-SEC-061": "models run through your Claude Code or Cursor CLI and the text leaves this "
    "machine; add --remote (only public and internal content is sent)",
    "CTX-MIN-040": "the claude, cursor-agent, copilot or gemini CLI is not installed or not "
    "signed in (cursor-agent also needs CURSOR_API_KEY)",
    "CTX-SEC-062": "models run only through the claude, cursor-agent, copilot or gemini CLI "
    "(ADR-073)",
    "CTX-AUTHZ-TTY": "this action requires an interactive terminal or local UI approval",
    "CTX-AUTHZ-PRESENCE": "OS user-presence verification failed or is unavailable "
    "(KOKU_REQUIRE_USER_PRESENCE is enabled)",
    "CTX-MIN-041": "source was rejected",
    "CTX-MIN-042": "source is too large",
    "CTX-MIN-043": "source type is not supported in phase 1",
    "CTX-IPC-001": "engine is not reachable or its response was not understood",
    "CTX-IPC-002": "unknown engine method",
    "CTX-API-001": "api version mismatch",
    "CTX-ENG-001": "an engine is already running on this socket",
}


def open_client() -> Client:
    """The running engine when its socket answers; otherwise an in-process engine.

    An explicit ``KOKU_SOCKET`` is always used, so a stopped engine is reported rather than
    silently replaced by a second writer.
    """
    if os.environ.get("KOKU_SOCKET"):
        return SocketClient(socket_path())
    remote = SocketClient(socket_path())
    if daemon.socket_answers(socket_path()) and remote.ping():
        return remote
    return local_engine()


def local_engine() -> Engine:
    """An in-process engine on the data directory, for commands that run without a daemon."""
    return Engine(data_dir(), key_store())


def key_store() -> KeyStore:
    """The master key store: ``KOKU_MASTER_KEY`` when set, otherwise the OS keychain."""
    master = os.environ.get("KOKU_MASTER_KEY")
    return StaticKeyStore(master) if master else KeyringStore()


def fail(exc: EngineError) -> int:
    """Print an engine error as a code and a fixed phrase, and return the exit code."""
    phrase = PHRASES.get(exc.code, "engine error")
    sys.stderr.write(f"koku: {exc.code} {phrase}\n")
    return 2
