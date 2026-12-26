"""Background work: the idle tick, warm-up, maintenance and refresh (docs/v1/04 §6; ADR-004).

The tick runs only after :data:`IDLE_SECONDS` without an interactive request, and an
interactive request stops a pass between files. A background failure never ends the engine:
it is counted by exception class name and retried on a later tick.

Sensitivity handling: nothing here returns content. Results are counts only.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence
from pathlib import Path

from koku.engine.errors import EngineError
from koku.mining import pii
from koku.services.base import Service, locked
from koku.services.handles import EnvironmentHandles
from koku.services.ingest import IngestService
from koku.services.orchestration import OrchestrationService
from koku.services.runtime import Runtime
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo

#: docs/v1/04 §6: background mining only after 30 s without an interactive request.
IDLE_SECONDS = 30.0


class SchedulerService(Service):
    """Tick, warm, maintain and refresh."""

    def __init__(
        self,
        rt: Runtime,
        handles: EnvironmentHandles,
        ingest: IngestService,
        orchestration: OrchestrationService | None = None,
    ) -> None:
        super().__init__(rt, handles)
        self._ingest = ingest
        self._orchestration = orchestration

    @locked
    def maintain(self, env_id: str) -> dict[str, object]:
        """Idle maintenance (ADR-004): physical order of statements, then the BM25 index."""

        def write(env: EnvironmentFile) -> dict[str, object]:
            rows = env.reorder_statements()
            fts = env.rebuild_fts()
            body: dict[str, object] = {"statements": rows, "fts": fts}
            env.checkpoint()
            self.rt.mark_clean(env_id)
            return body

        return self.handles.with_env(env_id, write)

    @locked
    def refresh(
        self,
        env_id: str,
        paths: Sequence[str] = (),
        *,
        folders: Sequence[str] | None = None,
    ) -> dict[str, object]:
        """``sync`` then ``maintain``. ``paths`` limits the sync to those folders.

        ``folders`` replaces the extra root folders (``docs`` and ``.agents/skills``). Counts only.
        """
        if paths:
            counts: dict[str, object] = dict(
                self._ingest.sync_paths(env_id, paths, folders=folders)
            )
        else:
            counts = dict(self._ingest.sync(env_id, folders=folders))
        counts.update(self.maintain(env_id))
        return counts

    def tick(
        self, idle_seconds: float = IDLE_SECONDS, should_stop: Callable[[], bool] | None = None
    ) -> int:
        """One scheduler step: when idle, sync every environment and maintain dirty ones.

        Returns how many environments were synced to the end. An interactive request, or
        ``should_stop`` returning True, stops the pass between files; an environment that fails
        (locked key, missing file) is skipped until the next tick.
        """

        def busy() -> bool:
            stopping = should_stop is not None and should_stop()
            return stopping or self.rt.waiting > 0 or self.rt.idle_for() < idle_seconds

        if busy():
            return 0
        if self._orchestration is not None:
            with self.rt.lock, self.rt.registry_lock:
                project_ids = [
                    v.vault_id
                    for v in self.handles.registry.list_vaults(vault_kind="project")
                    if v.status == "active"
                ]
            for pid in project_ids:
                with contextlib.suppress(EngineError, OSError):
                    self._orchestration.expire_leases(pid)
        environments = self._environments()
        if not environments:
            return 0
        # Load the PII models before taking the engine lock to mine: seconds, once per process.
        pii.preload()
        synced = 0
        for env_id in environments:
            if busy():
                break
            try:
                if self._ingest.sync(env_id, yield_to=busy)["deferred"]:
                    break
                if self.rt.is_dirty(env_id):
                    self.maintain(env_id)
                if not busy():
                    self._ingest.cycle(env_id, should_stop=busy)
            except EngineError:
                continue
            except Exception as exc:
                # A background pass must never end the engine: a bad source line or a
                # storage error is counted by class name and retried on a later tick.
                self.rt.count_failure(env_id, exc)
                continue
            synced += 1
        return synced

    def warm(self, should_stop: Callable[[], bool] | None = None) -> int:
        """Open every environment and fill its unmined cache before a request needs it.

        docs/v1/04 §6 loads per-environment state at start. The tree walk runs outside the
        engine lock, so no request waits on it; one that arrives first walks the tree itself.
        An environment that cannot be opened is skipped. Returns how many were warmed.

        When an environment exists, the PII models are then loaded too, also outside the lock,
        so the first file mined does not load them while every request waits. An engine with no
        environment never loads them.
        """
        warmed = 0
        environments = self._environments()
        for env_id in environments:
            if should_stop is not None and should_stop():
                break
            try:
                root, known = self._unmined_inputs(env_id)
            except EngineError:
                continue
            self.handles.watcher.unmined(env_id, root, known)
            warmed += 1
        if environments and not (should_stop is not None and should_stop()):
            # BGE-M3 weights take seconds to load; load them now, not on the first query. A
            # model that fails to load is loaded (or reported) by the first query instead.
            with contextlib.suppress(Exception):
                self._ingest.warm_encoders(environments)
            pii.preload()
        return warmed

    def _environments(self) -> list[str]:
        with self.rt.lock:
            return self.handles.environments()

    @locked
    def _unmined_inputs(self, env_id: str) -> tuple[Path, set[str]]:
        record = self.handles.require(env_id)
        return Path(record.root), self.handles.with_env(
            env_id, lambda env: set(AssetRepo(env).list_asset_uris())
        )
