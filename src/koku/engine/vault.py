"""``keys.wrapped``: the registry key under the keychain master and the recovery key (ADR-025).

Until the first key operation the keychain master opens ``registry.duckdb`` directly, as it
always has. Rotating the master or issuing a recovery key copies the registry into
``registry.<n>.duckdb`` under a fresh registry key, and ``keys.wrapped`` holds that key wrapped
under each master that may open it (AES-256-GCM) and sealed to each recovery public key
(X25519). Moving ``keys.wrapped`` into place is the commit point: a crash leaves the previous
generation or the new one, each with a key that opens it. Rotating the master while a
recovery key exists keeps that recovery key valid. Data keys stay in the registry.

Sensitivity handling: keys pass through here and are never logged. ``keys.wrapped`` holds
wrapped keys and public keys only and is written with mode 0600. Errors carry codes.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from koku.engine.errors import EngineError
from koku.engine.keys import KeyStore
from koku.engine.registry import Registry
from koku.security.keys import DataKey, generate_data_key
from koku.security.wrap import (
    WrapError,
    decode_recovery_key,
    encode_recovery_key,
    new_recovery_key,
    recovery_public,
    seal,
    sealed_to,
    unseal,
    unwrap,
    wrap,
)
from koku.storage.environment import EnvironmentLockedError, StorageError, delete_files

KEY_FILE = "keys.wrapped"
DIRECT_REGISTRY = "registry.duckdb"
_FORMAT = "koku-keys"
_VERSION = 1


@dataclass(frozen=True, slots=True)
class KeyFile:
    """One generation of ``keys.wrapped``. The boxes hold wrapped keys, never plain ones."""

    generation: int
    registry: str
    master: tuple[dict[str, str], ...]
    recovery: tuple[dict[str, str], ...]

    def __repr__(self) -> str:
        return (
            f"KeyFile(generation={self.generation}, master={len(self.master)}, "
            f"recovery={len(self.recovery)})"
        )


def load(directory: Path) -> KeyFile | None:
    """``keys.wrapped`` in ``directory``, or ``None`` while the master opens the registry.

    A file that cannot be read or parsed is ``CTX-STO-070``.
    """
    path = directory / KEY_FILE
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise EngineError("CTX-STO-070") from None
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise EngineError("CTX-STO-070") from None
    return _parse(body)


def save(directory: Path, keys: KeyFile) -> None:
    """Write ``keys.wrapped`` atomically, mode 0600: a temporary file, fsync, then rename."""
    body = {
        "format": _FORMAT,
        "version": _VERSION,
        "generation": keys.generation,
        "registry": keys.registry,
        "master": list(keys.master),
        "recovery": list(keys.recovery),
    }
    data = json.dumps(body, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    path = directory / KEY_FILE
    scratch = directory / f"{KEY_FILE}.tmp"
    scratch.unlink(missing_ok=True)
    handle = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(handle, data)
        os.fsync(handle)
    finally:
        os.close(handle)
    scratch.replace(path)
    folder = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def open_registry(directory: Path, master: str) -> tuple[Registry, KeyFile | None]:
    """The registry this master opens, and the key file when there is one.

    No master box opens with ``master``: ``CTX-KEY-001``. The registry named by the key file is
    missing: ``CTX-STO-070`` (a fresh one is never created in its place). A wrong key on the
    direct registry raises :class:`EnvironmentLockedError` for the caller to report.
    """
    keys = load(directory)
    if keys is None:
        return Registry(directory / DIRECT_REGISTRY, master), None
    key = _unwrap_master(keys, master)
    path = directory / keys.registry
    if not path.exists():
        raise EngineError("CTX-STO-070")
    return Registry(path, key), keys


def recovery_publics(keys: KeyFile | None) -> tuple[bytes, ...]:
    """The recovery public keys the current registry key is sealed to."""
    if keys is None:
        return ()
    return tuple(sealed_to(box) for box in keys.recovery)


def rekey(
    directory: Path,
    registry: Registry,
    current: KeyFile | None,
    masters: Sequence[str],
    publics: Sequence[bytes],
) -> tuple[Registry, KeyFile, DataKey]:
    """Copy the registry under a fresh key, commit ``keys.wrapped``, then drop the old file.

    The new key is wrapped under each of ``masters`` and sealed to each of ``publics``. Returns
    the new registry handle, the key file and the new key. A copy that fails (a full disk, say)
    is ``CTX-STO-072`` and leaves the previous generation in place.
    """
    generation = (current.generation if current is not None else 0) + 1
    name = f"registry.{generation}.duckdb"
    target = directory / name
    # Left by an attempt that did not commit: keys.wrapped does not name it.
    delete_files(target)
    key = generate_data_key()
    try:
        registry.copy_to(target, key)
    except StorageError:
        raise EngineError("CTX-STO-072") from None
    context = _context(name)
    keys = KeyFile(
        generation=generation,
        registry=name,
        master=tuple(wrap(master, key, context) for master in masters),
        recovery=tuple(seal(public, key, context) for public in publics),
    )
    save(directory, keys)
    fresh = Registry(target, key)
    previous = registry.path
    registry.close()
    delete_files(previous)
    return fresh, keys, key


def rewrap(
    directory: Path,
    keys: KeyFile,
    key: DataKey,
    *,
    masters: Sequence[str] | None = None,
    publics: Sequence[bytes] | None = None,
) -> KeyFile:
    """Rewrite the master boxes or the recovery boxes of the current generation, and save."""
    context = _context(keys.registry)
    updated = keys
    if masters is not None:
        updated = replace(updated, master=tuple(wrap(master, key, context) for master in masters))
    if publics is not None:
        updated = replace(updated, recovery=tuple(seal(public, key, context) for public in publics))
    save(directory, updated)
    return updated


def recover(directory: Path, keys: KeyStore, code: str) -> str:
    """Open the registry with a recovery key, put a new master in the keychain (docs/v1/31).

    Using the recovery key replaces the master and the recovery key: the code it returns is
    the new recovery key, and the one passed in stops working. The old recovery box is kept
    until the new master is in the keychain, so a crash before that leaves the old key valid.
    Run it with no engine holding the registry open.
    """
    current = load(directory)
    if current is None or not current.recovery:
        raise EngineError("CTX-KEY-003")
    try:
        private = decode_recovery_key(code)
    except WrapError:
        raise EngineError("CTX-KEY-004") from None
    key = _unseal_recovery(current, private)
    if not keys.replaceable:
        raise EngineError("CTX-KEY-002")
    path = directory / current.registry
    if not path.exists():
        raise EngineError("CTX-STO-070")
    try:
        registry = Registry(path, key)
    except (EnvironmentLockedError, StorageError):
        raise EngineError("CTX-STO-070") from None
    master = generate_data_key()
    fresh = new_recovery_key()
    try:
        registry, keyfile, new_key = rekey(
            directory,
            registry,
            current,
            [master],
            [recovery_public(private), recovery_public(fresh)],
        )
        keys.replace("registry", master)
        rewrap(directory, keyfile, new_key, publics=[recovery_public(fresh)])
    finally:
        registry.close()
    return encode_recovery_key(fresh)


def issue(
    directory: Path, registry: Registry, current: KeyFile | None, master: str
) -> tuple[Registry, KeyFile, str]:
    """A new recovery key: the registry is re-keyed, sealed to it, and wrapped under ``master``.

    Any earlier recovery key stops working. Returns the code to show once.
    """
    private = new_recovery_key()
    fresh, keys, _key = rekey(directory, registry, current, [master], [recovery_public(private)])
    return fresh, keys, encode_recovery_key(private)


def describe(directory: Path) -> dict[str, object]:
    """What ``koku doctor`` reports. Nothing is unwrapped; only the boxes are counted.

    ``layout`` is ``direct`` (no ``keys.wrapped`` yet), ``wrapped`` or ``unreadable``.
    """
    try:
        keys = load(directory)
    except EngineError:
        return {"layout": "unreadable", "recovery_key": False, "masters": 0}
    if keys is None:
        return {"layout": "direct", "recovery_key": False, "masters": 0}
    return {"layout": "wrapped", "recovery_key": bool(keys.recovery), "masters": len(keys.master)}


def _unwrap_master(keys: KeyFile, master: str) -> DataKey:
    context = _context(keys.registry)
    for box in keys.master:
        try:
            return unwrap(master, box, context)
        except WrapError:
            continue
    raise EngineError("CTX-KEY-001")


def _unseal_recovery(keys: KeyFile, private: bytes) -> DataKey:
    context = _context(keys.registry)
    for box in keys.recovery:
        try:
            return unseal(private, box, context)
        except WrapError:
            continue
    raise EngineError("CTX-KEY-004")


def _context(registry: str) -> bytes:
    """AAD for every box: a box only opens for the registry file it was written for."""
    return f"koku/{KEY_FILE}/v{_VERSION}/{registry}".encode()


def _parse(body: object) -> KeyFile:
    if not isinstance(body, dict) or body.get("format") != _FORMAT:
        raise EngineError("CTX-STO-070")
    generation = body.get("generation")
    registry = body.get("registry")
    if body.get("version") != _VERSION or type(generation) is not int or generation < 1:
        raise EngineError("CTX-STO-070")
    if not isinstance(registry, str) or registry != f"registry.{generation}.duckdb":
        raise EngineError("CTX-STO-070")
    master = _boxes(body.get("master"))
    if not master:
        raise EngineError("CTX-STO-070")
    return KeyFile(generation, registry, master, _boxes(body.get("recovery")))


def _boxes(value: object) -> tuple[dict[str, str], ...]:
    if not isinstance(value, list):
        raise EngineError("CTX-STO-070")
    boxes: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict) or not all(
            isinstance(key, str) and isinstance(field, str) for key, field in item.items()
        ):
            raise EngineError("CTX-STO-070")
        boxes.append({str(key): str(field) for key, field in item.items()})
    return tuple(boxes)
