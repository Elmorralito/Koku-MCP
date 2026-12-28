"""Ingest: mine files into statements (v1) and sessions into memory (v2).

Files: stat → source hash → re-mine (docs/v1/04 §2.1), with preserve copies when the
environment asks for them (ADR-052). Sessions: the memory cycle (ingest, consolidate, link,
pointers, embed, decay), opted in per source (ADR-057).

Sensitivity handling: file and session text is mined into the encrypted environment and never
logged. Results and events carry counts only.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path, PurePosixPath

from koku.contracts import counts_of
from koku.engine import brain
from koku.engine.errors import EngineError
from koku.engine.identity import probe_git
from koku.engine.ingest import ingest_file
from koku.engine.watch import DEFAULT_FOLDERS
from koku.mining.errors import MiningError
from koku.model.enums import Sensitivity, StatementStatus
from koku.model.records import Asset
from koku.retrieval.freshness import source_hash
from koku.security.trust import refresh_trust
from koku.services.base import Service, locked
from koku.services.encoders import Encoders
from koku.services.handles import EnvironmentHandles
from koku.services.runtime import Runtime
from koku.sources.base import Adapter as SourceAdapter
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo, StatementRepo

#: Cycle counts that mean memory changed (the rest are reads, skips and timings).
_CHANGES = (
    "ingest.turns_stored",
    "consolidate.",
    "link.",
    "pointers.",
    "embed.embedded",
    "decay.",
    "retention.sessions_expired",
    "retention.turns_forgotten",
)


def checked_folders(folders: Sequence[str] | None) -> tuple[str, ...]:
    """The mine's extra folders. ``None`` is the default; ``..`` is refused."""
    if folders is None:
        return DEFAULT_FOLDERS
    chosen: list[str] = []
    for raw in folders:
        parts = tuple(part for part in PurePosixPath(raw.strip()).parts if part not in {"", "."})
        if not parts or ".." in parts:
            raise EngineError("CTX-QRY-002")
        chosen.append("/".join(parts))
    return tuple(chosen)


def _inside(root: Path, path: Path) -> bool:
    """True when ``path`` is ``root`` or a folder inside it."""
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


class IngestService(Service):
    """Files into statements; sessions into memory."""

    def __init__(
        self,
        rt: Runtime,
        handles: EnvironmentHandles,
        encoders: Encoders,
        sources: Mapping[str, SourceAdapter] | None = None,
    ) -> None:
        super().__init__(rt, handles)
        self._encoders = encoders
        self._sources = sources

    # -- files (v1) ------------------------------------------------------------------------------

    @locked
    def mine(self, env_id: str, path: Path) -> int:
        """Mine one file into ``env_id``. Returns how many statements the asset now has."""
        record = self.handles.require(env_id)

        def write(env: EnvironmentFile) -> int:
            try:
                count = ingest_file(
                    env,
                    path,
                    domain=record.domain,
                    sensitivity=Sensitivity(record.sensitivity),
                )
            except MiningError as exc:
                raise EngineError(exc.code) from None
            except OSError:
                raise EngineError("CTX-MIN-041") from None
            self.rt.mark_dirty(env_id)
            self.handles.publish(env_id, "asset.mined", counts={"statements": count}, env=env)
            return count

        return self.handles.with_env(env_id, write)

    @locked
    def sync(
        self,
        env_id: str,
        yield_to: Callable[[], bool] | None = None,
        *,
        folders: Sequence[str] | None = None,
    ) -> dict[str, int]:
        """Mine new and changed files under the root; mark statements of deleted files stale.

        stat → source hash → re-mine (docs/v1/04 §2.1). A file that fails to parse is counted
        and skipped; it is retried only after it changes again. ``yield_to`` is checked
        between files: when it returns True the pass stops, the rest are counted as
        ``deferred`` and offered again on the next pass. An environment registered before
        identities were recorded gets one here, once (ADR-025). Counts only, no paths.
        """
        record = self.handles.require(env_id)
        root = Path(record.root)
        if record.identity is None and root.is_dir():
            self.handles.refresh_identity(record, root, probe_git(root))
        level = Sensitivity(record.sensitivity)
        return self.handles.with_env(
            env_id,
            partial(
                self._sync_files,
                env_id=env_id,
                root=root,
                domain=record.domain,
                level=level,
                yield_to=yield_to,
                folders=checked_folders(folders),
            ),
        )

    @locked
    def sync_paths(
        self, env_id: str, paths: Sequence[str], *, folders: Sequence[str] | None = None
    ) -> dict[str, int]:
        """Mine the folders in ``paths``. Each one must sit inside the environment root.

        A folder uses its own watch key, so this pass does not forget what the full-root
        sync has already seen. Counts only, no paths.
        """
        record = self.handles.require(env_id)
        base = Path(record.root).resolve()
        level = Sensitivity(record.sensitivity)
        totals = {"mined": 0, "unchanged": 0, "failed": 0, "stale": 0, "deferred": 0}
        for raw in paths:
            where = Path(raw).resolve()
            if not where.is_dir() or not _inside(base, where):
                raise EngineError("CTX-QRY-002")
            part = self.handles.with_env(
                env_id,
                partial(
                    self._sync_files,
                    env_id=env_id,
                    root=where,
                    domain=record.domain,
                    level=level,
                    yield_to=None,
                    watch_key=f"{env_id}:{where}",
                    settings_root=base,
                    folders=checked_folders(folders),
                ),
            )
            for key in totals:
                totals[key] += part.get(key, 0)
        return totals

    def _sync_files(
        self,
        env: EnvironmentFile,
        *,
        env_id: str,
        root: Path,
        domain: str,
        level: Sensitivity,
        yield_to: Callable[[], bool] | None,
        watch_key: str = "",
        settings_root: Path | None = None,
        folders: Sequence[str] = DEFAULT_FOLDERS,
    ) -> dict[str, int]:
        """One sync pass on an open environment. Counts only, no paths."""
        watcher = self.handles.watcher
        asset_repo = AssetRepo(env)
        assets = {asset.uri: asset for asset in asset_repo.list_assets()}
        changes = watcher.changes(watch_key or env_id, root, set(assets), include=folders)
        counts = {"mined": 0, "unchanged": 0, "failed": 0, "stale": 0, "deferred": 0}
        total = len(changes.candidates)
        noted: dict[str, int] = {}

        self._note_progress(env_id, counts, 0, total, noted, force=True)
        for index, path in enumerate(changes.candidates):
            if yield_to is not None and yield_to():
                rest = changes.candidates[index:]
                watcher.defer(env_id, rest)
                counts["deferred"] = len(rest)
                self._note_progress(env_id, counts, index, total, noted, force=True)
                break
            known = assets.get(path.as_posix())
            if known is not None and source_hash(path) == known.asset_hash:
                counts["unchanged"] += 1
                self._note_progress(env_id, counts, index + 1, total, noted, force=False)
                continue
            try:
                ingest_file(env, path, domain=domain, sensitivity=level)
            except Exception:
                # A parser that chokes on one file must not end the pass or the engine;
                # the file counts as failed and is retried after it changes.
                counts["failed"] += 1
                self._note_progress(env_id, counts, index + 1, total, noted, force=True)
                continue
            counts["mined"] += 1
            self._note_progress(env_id, counts, index + 1, total, noted, force=True)
        counts["stale"] = self._mark_removed(env, assets, changes.removed)
        if counts["mined"] or counts["stale"]:
            self.rt.mark_dirty(env_id)
            self.handles.publish(env_id, "files.synced", counts=counts, env=env)
        self._note_progress(env_id, counts, total - counts["deferred"], total, noted, force=True)
        return counts

    def _mark_removed(
        self,
        env: EnvironmentFile,
        assets: dict[str, Asset],
        removed: tuple[str, ...],
    ) -> int:
        """Mark statements of deleted files stale. Returns how many."""
        statement_repo = StatementRepo(env)
        stale_ids: list[str] = []
        for uri in removed:
            for statement in statement_repo.statements_for_asset(assets[uri].id):
                if statement.status is StatementStatus.ACTIVE:
                    statement_repo.set_status(statement.id, StatementStatus.STALE)
                    stale_ids.append(statement.id)
        if stale_ids:
            refresh_trust(env, stale_ids)
        return len(stale_ids)

    def _note_progress(
        self,
        env_id: str,
        counts: dict[str, int],
        done: int,
        total: int,
        noted: dict[str, int],
        *,
        force: bool,
    ) -> None:
        """Tell a waiting ``koku mine`` how far this pass is. Counts only, never a path."""
        step = 1 if total <= 40 else max(1, total // 40)
        snapshot = {
            "done": done,
            "total": total,
            "mined": counts["mined"],
            "unchanged": counts["unchanged"],
            "failed": counts["failed"],
            "stale": counts["stale"],
            "deferred": counts["deferred"],
        }
        if snapshot == noted:
            return
        if not force and done not in {0, total} and done - noted.get("done", 0) < step:
            return
        self.rt.note_mine(env_id, snapshot)
        noted.clear()
        noted.update(snapshot)

    # -- sessions (v2 memory, docs/v2/05-contracts.md §2) ----------------------------------------

    def adapters(self) -> Mapping[str, SourceAdapter]:
        """The session sources: injected, or the defaults for this machine."""
        return self._sources if self._sources is not None else brain.default_adapters()

    @locked
    def set_source(
        self, env_id: str, source: str, *, enabled: bool, forget: bool = False
    ) -> dict[str, object]:
        """Opt a source in or out for one environment (CLI only, ADR-057)."""
        root = Path(self.handles.require(env_id).root)

        def write(env: EnvironmentFile) -> dict[str, object]:
            body = brain.set_source(env, root=root, source=source, enabled=enabled, forget=forget)
            # An event, so cached recall answers drawn from a dropped source are not served.
            self.handles.publish(env_id, "memory.source_set", counts=counts_of(body), env=env)
            return body

        return self.handles.with_env(env_id, write)

    def warm_encoders(self, env_ids: list[str]) -> list[str]:
        """Load each environment's encoder before a query needs it. Outside the engine lock."""
        roots = []
        with self.rt.lock:
            for env_id in env_ids:
                record = self.handles.registry.get(env_id)
                if record is not None:
                    roots.append(Path(record.root))
        return sorted({self._encoders.warm(root) for root in roots})

    @locked
    def cycle(
        self,
        env_id: str,
        *,
        source: str = "",
        pointers: bool = True,
        should_stop: Callable[[], bool] | None = None,
        on_stage: Callable[[str], None] | None = None,
        on_embed_progress: Callable[[int, int], None] | None = None,
    ) -> dict[str, object]:
        """Ingest, consolidate, link, pointers, embed, decay. Counts only."""
        record = self.handles.require(env_id)
        root = Path(record.root)
        settings = brain.memory_settings(root)
        only = brain.source_name(source) if source else ""
        extra = tuple(Path(p) for p in self.handles.registry.extra_folders(env_id))
        own = brain.machine_age(self.handles.registry.max_age_days(env_id))
        if own is not None:  # this machine's choice wins over the default and the config
            settings = dataclasses.replace(settings, max_age_days=own)
        model_for = None
        if settings.tier != "T0":
            from koku.mining.pointer_model import model_for as bind  # noqa: PLC0415

            model_for = bind(settings, self.handles.data_dir / "audit" / "remote.jsonl")

        def work(env: EnvironmentFile) -> dict[str, object]:
            body = brain.cycle(
                env,
                root,
                self.adapters(),
                self._encoders.get(root),
                sensitivity=record.sensitivity,
                model_for=model_for,
                settings=settings,
                only=only,
                pointers=pointers,
                should_stop=should_stop,
                extra=extra,
                on_stage=on_stage,
                on_embed_progress=on_embed_progress,
            )
            # Only a cycle that changed memory is an event: an idle cycle (unchanged files, stage
            # timings) would otherwise wake every poller and empty the recall cache every tick.
            counts = {k: n for k, n in counts_of(body).items() if n}
            if any(k.startswith(_CHANGES) for k in counts):
                self.handles.publish(env_id, "memory.cycled", counts=counts, env=env)
            return body

        return self.handles.with_env(env_id, work)

    @locked
    def memory_status(self, env_id: str) -> dict[str, object]:
        """Counts, sources, cursors, budget. No text."""
        encoder = self._encoders.get(Path(self.handles.require(env_id).root))
        return self.handles.with_env(env_id, partial(brain.status, embedder=encoder))
