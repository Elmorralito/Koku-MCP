"""Environment lifecycle: register, move, purge, resolve, status (docs/v1/09 §1; ADR-025).

Sensitivity handling: roots and paths pass through here and are stored in the encrypted
registry. They are not logged, results carry ids and counts, and errors carry codes only.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from koku.engine import brain
from koku.engine.errors import EngineError
from koku.engine.identity import FOLDER, Identity, clear_marker, probe_git, read_marker
from koku.engine.placement import (
    carries,
    identity_here,
    is_gone,
    is_replaced,
    new_env_id,
    next_file_name,
)
from koku.engine.registry import EnvironmentRecord
from koku.model.enums import Sensitivity
from koku.security.keys import generate_data_key
from koku.services.base import Service, interactive, locked
from koku.sources.base import Boundary
from koku.storage.environment import (
    EnvironmentFile,
    RelocationConflictError,
    StorageError,
    delete_files,
)
from koku.storage.schema import SCHEMA_VERSION
from koku.storage.snapshot import move_snapshots

_COUNTS = {
    "assets": "SELECT count(*) FROM assets",
    "statements": "SELECT count(*) FROM statements",
    "concepts": "SELECT count(*) FROM concepts",
    "edges": "SELECT count(*) FROM edges",
}


class EnvironmentService(Service):
    """One registry of environments, each an encrypted file under its own data key."""

    @locked
    def register(
        self, root: Path, domain: str, sensitivity: str, env_id: str | None = None
    ) -> dict[str, object]:
        """Reuse, move or create the environment for ``root`` (docs/v1/09 §1 step 1; ADR-025).

        A registered root keeps its environment, and its identity is recorded or refreshed. An
        unregistered root takes over the environment whose repository or folder marker it
        carries when that environment's own root is gone or holds something else now; a clone
        whose original is still in place gets its own. ``env_id`` names the environment to
        move here instead. Otherwise a new environment gets a random id. Returns ``env_id`` and,
        after a move, ``moved_from``. Ambiguity is ``CTX-ENV-003``, a conflicting root
        ``CTX-ENV-004``. Paths are not logged.
        """
        if not domain.strip():
            raise EngineError("CTX-ENV-002")
        try:
            level = Sensitivity(sensitivity)
        except ValueError:
            raise EngineError("CTX-ENV-002") from None
        where = root.resolve()
        git = probe_git(where)
        registry = self.handles.registry
        found = registry.find_root(str(where))
        if found is not None:
            if env_id is not None and env_id != found.env_id:
                raise EngineError("CTX-ENV-004")
            if env_id is None and is_replaced(found, where, git):
                raise EngineError("CTX-ENV-004")
            self.handles.refresh_identity(found, where, git)
            return {"env_id": found.env_id}
        if env_id is not None:
            return self._move(self.handles.require(env_id), where, git)
        marker = read_marker(where)
        moved = [
            record
            for record in registry.list_environments()
            if carries(record, git, marker) and is_gone(record)
        ]
        if len(moved) > 1:
            raise EngineError("CTX-ENV-003")
        if moved:
            return self._move(moved[0], where, git)
        created = self._create(where, domain, level, git)
        self.handles.publish(created, "environment.registered", (created,))
        return {"env_id": created}

    def _create(self, where: Path, domain: str, level: Sensitivity, git: Identity | None) -> str:
        registry = self.handles.registry
        known = {record.env_id for record in registry.list_environments()}
        env_id = new_env_id()
        while env_id in known:
            env_id = new_env_id()
        data_key = generate_data_key()
        file_name = f"{env_id}.duckdb"
        try:
            handle = EnvironmentFile.create(self.handles.environments_dir / file_name, data_key)
        except StorageError:
            raise EngineError("CTX-ENV-001") from None
        handle.close()
        registry.add(
            EnvironmentRecord(
                env_id=env_id,
                root=str(where),
                file_name=file_name,
                data_key=data_key,
                domain=domain,
                sensitivity=level.value,
                identity=identity_here(where, env_id, git),
            ),
            datetime.now(tz=UTC),
        )
        return env_id

    def _move(
        self, record: EnvironmentRecord, where: Path, git: Identity | None
    ) -> dict[str, object]:
        """Register ``record`` at ``where`` with its assets relocated there (ADR-025).

        The relocated rows go to the environment's next file, as a key rotation's do, and the
        registry update that names that file and the new root is the commit point: a crash
        before it leaves the environment as it was. Snapshots are renamed to the new file. A
        new uri that is already an asset is ``CTX-ENV-004``; a copy that fails ``CTX-STO-072``.
        """
        previous = record.root
        directory = self.handles.environments_dir
        name = next_file_name(record)
        target = directory / name
        # Left by an attempt that did not commit: the registry does not name it.
        delete_files(target)

        def copy(env: EnvironmentFile) -> int:
            try:
                return env.relocated_copy(target, previous, str(where))
            except RelocationConflictError:
                raise EngineError("CTX-ENV-004") from None
            except StorageError:
                raise EngineError("CTX-STO-072") from None

        moved = self.handles.with_env(record.env_id, copy)
        self.handles.release(record.env_id)
        identity = identity_here(where, record.env_id, git)
        if moved:
            self.handles.registry.move(record.env_id, str(where), identity, name)
            move_snapshots(directory / record.file_name, target)
            delete_files(directory / record.file_name)
        else:
            self.handles.registry.move(record.env_id, str(where), identity)
        self.handles.watcher.forget(record.env_id)
        self.rt.mark_dirty(record.env_id)
        self.handles.publish(record.env_id, "environment.moved", (record.env_id,))
        return {"env_id": record.env_id, "moved_from": previous}

    @interactive
    @locked
    def purge(self, env_id: str) -> dict[str, object]:
        """Delete an environment: its registry row, which holds the data key, and its files.

        The encrypted file, its write-ahead log, its pre-migration snapshots and its folder
        marker are removed. Without the key, a copy left in a backup cannot be opened
        (docs/v1/11 ``purge``). Returns ids only.
        """
        record = self.handles.require(env_id)
        self.handles.release(env_id)
        self.handles.registry.remove(env_id)
        delete_files(self.handles.environments_dir / record.file_name)
        if record.identity == FOLDER:
            clear_marker(Path(record.root), env_id)
        self.handles.watcher.forget(env_id)
        self.rt.mark_clean(env_id)
        self.handles.publish(env_id, "environment.purged", (env_id,))
        return {"env_id": env_id, "purged": True}

    @locked
    def resolve(self, cwd: Path) -> str | None:
        """The environment whose root contains ``cwd``, preferring the longest root."""
        resolved = str(cwd.resolve())
        best: tuple[int, str] | None = None
        for record in self.handles.registry.list_environments():
            root = record.root.rstrip("/")
            inside = resolved == root or resolved.startswith(root + "/")
            if inside and (best is None or len(root) > best[0]):
                best = (len(root), record.env_id)
        return None if best is None else best[1]

    @locked
    def boundary(self, env_id: str, op: str = "list", folder: str = "") -> dict[str, object]:
        """List, add or remove an extra folder admitted by exact match (ADR-072 D4).

        Kept in this machine's registry, never in the committed ``.koku/config.yaml``, so a
        cloned repository cannot widen what is read. A folder must be an existing absolute
        directory outside the root (inside it is admitted already). Paths only; no content.
        """
        record = self.handles.require(env_id)
        current = self.handles.registry.extra_folders(env_id)
        if op == "list":
            return {"root": record.root, "extra_folders": list(current)}
        if op not in {"add", "remove"} or not folder:
            raise EngineError("CTX-QRY-002")
        path = Path(folder).expanduser()
        if not path.is_absolute():
            raise EngineError("CTX-QRY-002")
        resolved = str(path.resolve())
        if op == "add":
            if not Path(resolved).is_dir() or resolved == "/":
                raise EngineError("CTX-QRY-002")
            if Boundary.of(Path(record.root)).admits(resolved):
                return {"root": record.root, "extra_folders": list(current), "unchanged": True}
            # A folder that is, or lies inside, another environment's root holds that
            # environment's sessions, maybe under a stricter label: never read them here.
            for other in self.handles.registry.list_environments():
                if other.env_id != env_id and Boundary.of(Path(other.root)).admits(resolved):
                    raise EngineError("CTX-QRY-002")
            folders = (*current, resolved)
        else:
            folders = tuple(p for p in current if p != resolved)
        self.handles.registry.set_extra_folders(env_id, folders)
        found = self.handles.registry.extra_folders(env_id)
        return {"root": record.root, "extra_folders": list(found)}

    @locked
    def retention(
        self, env_id: str, days: int | None = None, *, clear: bool = False
    ) -> dict[str, object]:
        """Read, set or clear this machine's retention for ``env_id`` (ADR-072 D5).

        ``days`` is ``0`` (off) or at least 30. Kept in this machine's registry: only a person
        here may shorten retention or turn it off; a committed config can only lengthen it.
        """
        self.handles.require(env_id)
        if clear:
            self.handles.registry.set_max_age_days(env_id, None)
        elif days is not None:
            if brain.machine_age(days) is None:
                raise EngineError("CTX-QRY-002")
            self.handles.registry.set_max_age_days(env_id, days)
        own = self.handles.registry.max_age_days(env_id)
        root = Path(self.handles.require(env_id).root)
        return {
            "max_age_days": own if own is not None else brain.memory_settings(root).max_age_days,
            "set_on_this_machine": own is not None,
        }

    @locked
    def status(self, env_id: str) -> dict[str, object]:
        """Counts and schema version. No statement text."""

        def read(env: EnvironmentFile) -> dict[str, object]:
            record = self.handles.registry.get(env_id)
            identity = None if record is None else record.identity
            return {
                "env_id": env_id,
                "schema_version": env.schema_version,
                "domain": "" if record is None else record.domain,
                "identity": "unrecorded" if identity is None else identity.kind,
                "assets": _count(env, "assets"),
                "statements": _count(env, "statements"),
                "concepts": _count(env, "concepts"),
                "edges": _count(env, "edges"),
                "engine_schema": SCHEMA_VERSION,
                "fts": env.fts_available(),
                "unmined": list(self.handles.unmined(env, env_id)),
                "background_failures": self.rt.failures(env_id),
            }

        return self.handles.with_env(env_id, read)

    @locked
    def environments(self) -> list[str]:
        """Registered environment ids, in id order."""
        return self.handles.environments()

    @locked
    def release(self, env_id: str) -> None:
        """Close ``env_id``'s file if the engine holds it open; the next call reopens it.

        DuckDB attaches a file once per process, so code that opens the file itself, a test
        for instance, releases it first.
        """
        self.handles.release(env_id)


def _count(env: EnvironmentFile, table: str) -> int:
    sql = _COUNTS.get(table)
    if sql is None:
        raise EngineError("CTX-ENV-001")
    row = env.execute(sql).fetchone()
    return 0 if row is None else int(row[0])
