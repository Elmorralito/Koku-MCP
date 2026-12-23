"""Open environment files, the registry and the blob stores, shared by every service.

Callers hold the runtime lock (:mod:`koku.services.runtime`); nothing here locks. The engine
keeps up to :data:`OPEN_FILES` environment files open between calls, because reopening one costs
an encrypted ATTACH and a cold cache (docs/v1/04 §6). Past that, the least recently used closes.

Sensitivity handling: this module holds data keys in memory (from the registry) and never logs
them. Errors carry codes only.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

import duckdb

from koku.engine import vault
from koku.engine.errors import EngineError
from koku.engine.identity import Identity
from koku.engine.keys import KeyStore
from koku.engine.placement import identity_here
from koku.engine.registry import EnvironmentRecord
from koku.engine.watch import Watcher
from koku.security.keys import DataKey
from koku.services.events import EventBus
from koku.storage.environment import EnvironmentFile, EnvironmentLockedError, StorageError
from koku.storage.repos import AssetRepo

_T = TypeVar("_T")
#: Environment files kept open between calls (docs/v1/04 §6).
OPEN_FILES = 4


@dataclass(frozen=True, slots=True)
class _Held:
    """An environment file the engine keeps open, with the path and key it was opened with."""

    path: Path
    key: DataKey
    env: EnvironmentFile


class EnvironmentHandles:
    """The data directory: registry, open-file LRU, watcher, blob stores and the event bus."""

    def __init__(self, data_dir: Path, keys: KeyStore, events: EventBus) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.keys = keys
        self.events = events
        self.watcher = Watcher()
        self._open: OrderedDict[str, _Held] = OrderedDict()
        try:
            master = keys.get_or_create("registry")
            self.registry, self.keyfile = vault.open_registry(self.data_dir, master)
        except (EnvironmentLockedError, StorageError):
            raise EngineError("CTX-KEY-001") from None

    # -- registry --------------------------------------------------------------------------

    @property
    def environments_dir(self) -> Path:
        """Where the environment files live."""
        return self.data_dir / "environments"

    def require(self, env_id: str) -> EnvironmentRecord:
        """The registry record of ``env_id``. ``CTX-ENV-001`` when there is none."""
        record = self.registry.get(env_id)
        if record is None:
            raise EngineError("CTX-ENV-001")
        return record

    def environments(self) -> list[str]:
        """Registered environment ids, in id order."""
        return [record.env_id for record in self.registry.list_environments()]

    def refresh_identity(
        self, record: EnvironmentRecord, where: Path, git: Identity | None
    ) -> None:
        """Record what the root is now: an older registration, a new remote, a lost marker."""
        identity = identity_here(where, record.env_id, git)
        if record.identity != identity:
            self.registry.set_identity(record.env_id, identity)

    def unmined(self, env: EnvironmentFile, env_id: str) -> tuple[str, ...]:
        """Files under the root that are not stored assets (cached by the watcher)."""
        record = self.registry.get(env_id)
        if record is None:
            return ()
        known = set(AssetRepo(env).list_asset_uris())
        return self.watcher.unmined(env_id, Path(record.root), known)

    # -- open files --------------------------------------------------------------------------

    def with_env(self, env_id: str, fn: Callable[[EnvironmentFile], _T]) -> _T:
        """Run ``fn`` on ``env_id``'s open file; a storage error closes it for a clean reopen."""
        env = self._handle(self.require(env_id))
        try:
            return fn(env)
        except (StorageError, duckdb.Error):
            self.release(env_id)
            raise

    def _handle(self, record: EnvironmentRecord) -> EnvironmentFile:
        """The open file for ``record``: kept between calls, reopened when its file or key moves.

        A search index another DuckDB version built is rebuilt when the file is opened, which
        ``warm`` does for every environment at start; until then searches use the scan.
        """
        path = self.environments_dir / record.file_name
        held = self._open.get(record.env_id)
        if held is not None and held.path == path and held.key == record.data_key:
            self._open.move_to_end(record.env_id)
            return held.env
        self.release(record.env_id)
        try:
            env = EnvironmentFile.open(path, record.data_key)
        except EnvironmentLockedError:
            raise EngineError("CTX-KEY-001") from None
        except StorageError:
            raise EngineError("CTX-ENV-001") from None
        self._open[record.env_id] = _Held(path, record.data_key, env)
        if env.fts_current() is False or env.fts_behind():
            with suppress(duckdb.Error):
                env.rebuild_fts()
        while len(self._open) > OPEN_FILES:
            self.release(next(iter(self._open)))
        return env

    def release(self, env_id: str) -> None:
        """Close ``env_id``'s file if it is open; the next call reopens it."""
        held = self._open.pop(env_id, None)
        if held is None:
            return
        # close() closes the connection even when its checkpoint fails, and what that
        # checkpoint did not write stays in the WAL, which the next open replays.
        with suppress(StorageError, duckdb.Error):
            held.env.close()

    def close(self) -> None:
        """Close every open environment file, then the registry."""
        for env_id in list(self._open):
            self.release(env_id)
        self.registry.close()

    # -- events (ADR-068) --------------------------------------------------------------------

    def publish(
        self,
        env_id: str,
        type_: str,
        ids: tuple[str, ...] = (),
        counts: Mapping[str, int] | None = None,
        *,
        env: EnvironmentFile | None = None,
    ) -> None:
        """Publish an event once ``env``'s open transaction commits (at once when none is).

        Ids and counts only, never text.
        """

        def send() -> None:
            self.events.publish(env_id, type_, ids, counts)

        if env is None:
            send()
        else:
            env.on_commit(send)
