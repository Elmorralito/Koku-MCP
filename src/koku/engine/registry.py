"""Encrypted registry of environment files.

The registry is itself an encrypted DuckDB file, opened by the keychain master directly or
through ``keys.wrapped`` (``koku.engine.vault``, ADR-025). It holds each environment's data
key, file name, root and identity (``koku.engine.identity``).

Sensitivity handling: data keys are read and written here and are never logged. Exceptions
from this module do not include key material.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from koku.engine.identity import Identity
from koku.security.keys import DataKey, validate_data_key
from koku.storage.environment import EnvironmentFile

#: Added after the first registries were written; ``ALTER TABLE`` brings an old one up to date.
#: ``extra_folders`` (ADR-072 D4) is a JSON list of folders admitted by exact match;
#: ``max_age_days`` (D5) is this machine's retention for the environment (text, ``NULL``: default).
_IDENTITY_COLUMNS = (
    "identity_kind",
    "git_roots",
    "git_remote",
    "git_prefix",
    "extra_folders",
    "max_age_days",
)
_SELECT = (
    "SELECT env_id, root, file_name, data_key, domain, sensitivity, identity_kind, git_roots, "
    "git_remote, git_prefix FROM registry_environments"
)

#: M1 control-plane tables created idempotently inside the encrypted registry.
_M1_CONTROL_TABLES: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS registry_vaults (
        vault_id       VARCHAR PRIMARY KEY,
        vault_kind     VARCHAR NOT NULL CHECK (vault_kind IN ('brain', 'workspace', 'project')),
        parent_ws_id   VARCHAR,
        name           VARCHAR NOT NULL,
        file_name      VARCHAR NOT NULL,
        data_key       VARCHAR NOT NULL,
        sensitivity    VARCHAR NOT NULL,
        status         VARCHAR NOT NULL DEFAULT 'active',
        extra_folders  VARCHAR NOT NULL DEFAULT '[]',
        max_age_days   VARCHAR,
        created_at     TIMESTAMP NOT NULL,
        updated_at     TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS registry_project_roots (
        vault_id       VARCHAR NOT NULL,
        root_path      VARCHAR NOT NULL UNIQUE,
        identity_kind  VARCHAR NOT NULL,
        git_roots      VARCHAR,
        git_remote     VARCHAR,
        git_prefix     VARCHAR,
        PRIMARY KEY (vault_id, root_path)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS authz_agents (
        agent_id       VARCHAR PRIMARY KEY,
        display_name   VARCHAR NOT NULL,
        host_kind      VARCHAR NOT NULL,
        token_hash     VARCHAR NOT NULL,
        trust_group    VARCHAR NOT NULL DEFAULT 'trusted_local',
        created_at     TIMESTAMP NOT NULL,
        last_seen_at   TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS authz_grants (
        grant_id       VARCHAR PRIMARY KEY,
        subject_kind   VARCHAR NOT NULL CHECK (subject_kind IN ('agent', 'trust_group')),
        subject_id     VARCHAR NOT NULL,
        scope_kind     VARCHAR NOT NULL
                       CHECK (scope_kind IN ('global_brain', 'workspace', 'project', 'connector')),
        scope_id       VARCHAR NOT NULL,
        capability     VARCHAR NOT NULL,
        granted_by     VARCHAR NOT NULL,
        granted_at     TIMESTAMP NOT NULL,
        expires_at     TIMESTAMP,
        revoked_at     TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS authz_pending_approvals (
        approval_id    VARCHAR PRIMARY KEY,
        agent_id       VARCHAR NOT NULL,
        kind           VARCHAR NOT NULL,
        vault_id       VARCHAR NOT NULL,
        payload_json   VARCHAR NOT NULL,
        base_hash      VARCHAR,
        status         VARCHAR NOT NULL DEFAULT 'pending',
        created_at     TIMESTAMP NOT NULL,
        expires_at     TIMESTAMP NOT NULL,
        resolved_at    TIMESTAMP,
        resolved_by    VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS connector_registry (
        connector_id   VARCHAR PRIMARY KEY,
        provider       VARCHAR NOT NULL,
        tier           TINYINT NOT NULL CHECK (tier IN (1, 2, 3)),
        locality       VARCHAR NOT NULL,
        enabled        BOOLEAN NOT NULL DEFAULT FALSE,
        config_json    VARCHAR NOT NULL,
        last_synced_at TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS metrics_token_economy (
        day                DATE NOT NULL,
        agent_id           VARCHAR NOT NULL,
        vault_id           VARCHAR NOT NULL,
        queries            INTEGER NOT NULL DEFAULT 0,
        hits               INTEGER NOT NULL DEFAULT 0,
        tokens_delivered   BIGINT NOT NULL DEFAULT 0,
        dedup_saved        BIGINT NOT NULL DEFAULT 0,
        cutoff_saved       BIGINT NOT NULL DEFAULT 0,
        est_source_avoided BIGINT NOT NULL DEFAULT 0,
        PRIMARY KEY (day, agent_id, vault_id)
    )
    """,
)


def _naive(ts: datetime) -> datetime:
    return ts.astimezone(UTC).replace(tzinfo=None)


@dataclass(frozen=True, slots=True)
class EnvironmentRecord:
    """One registered environment. ``data_key`` opens its file.

    ``identity`` is ``None`` for an environment registered before identities were recorded;
    the next ``koku setup`` of its root records one.
    """

    env_id: str
    root: str
    file_name: str
    data_key: DataKey
    domain: str
    sensitivity: str
    identity: Identity | None = None

    def __repr__(self) -> str:
        return f"EnvironmentRecord(env_id={self.env_id!r}, domain={self.domain!r})"


class Registry:
    """The user's environment index. One writer, same as every other DuckDB file."""

    def __init__(self, path: Path, key: str) -> None:
        data_key = validate_data_key(key)
        self._path = path
        if path.exists():
            self._env = EnvironmentFile.open(path, data_key)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._env = EnvironmentFile.create(path, data_key)
        self._env.execute(
            """
            CREATE TABLE IF NOT EXISTS registry_environments (
                env_id VARCHAR PRIMARY KEY,
                root VARCHAR NOT NULL UNIQUE,
                file_name VARCHAR NOT NULL,
                data_key VARCHAR NOT NULL,
                domain VARCHAR NOT NULL,
                sensitivity VARCHAR NOT NULL,
                created_at TIMESTAMP NOT NULL,
                identity_kind VARCHAR,
                git_roots VARCHAR,
                git_remote VARCHAR,
                git_prefix VARCHAR
            )
            """
        )
        present = {
            row[0]
            for row in self._env.execute(
                "SELECT column_name FROM duckdb_columns() "
                "WHERE database_name = ? AND table_name = 'registry_environments'",
                [EnvironmentFile.ALIAS],
            ).fetchall()
        }
        for column in _IDENTITY_COLUMNS:
            if column not in present:
                self._env.execute(f"ALTER TABLE registry_environments ADD COLUMN {column} VARCHAR")
        for ddl in _M1_CONTROL_TABLES:
            self._env.execute(ddl)

    @property
    def path(self) -> Path:
        """The registry file."""
        return self._path

    def add(self, record: EnvironmentRecord, when: datetime) -> None:
        """Insert one environment. The data key is stored inside the encrypted file."""
        identity = record.identity
        self._env.execute(
            """
            INSERT INTO registry_environments
              (env_id, root, file_name, data_key, domain, sensitivity, created_at,
               identity_kind, git_roots, git_remote, git_prefix)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                record.env_id,
                record.root,
                record.file_name,
                record.data_key,
                record.domain,
                record.sensitivity,
                _naive(when),
                *_identity_values(identity),
            ],
        )

    def get(self, env_id: str) -> EnvironmentRecord | None:
        """Look up one environment by id."""
        row = self._env.execute(f"{_SELECT} WHERE env_id = ?", [env_id]).fetchone()
        return None if row is None else _record(row)

    def find_root(self, root: str) -> EnvironmentRecord | None:
        """Look up the environment registered for this root path."""
        row = self._env.execute(f"{_SELECT} WHERE root = ?", [root]).fetchone()
        return None if row is None else _record(row)

    def move(
        self, env_id: str, root: str, identity: Identity, file_name: str | None = None
    ) -> None:
        """Register ``env_id`` at ``root`` with ``identity``, and with its relocated file if any.

        One statement, so the root and the file that matches it change together.
        """
        self._env.execute(
            """
            UPDATE registry_environments
            SET root = ?, identity_kind = ?, git_roots = ?, git_remote = ?, git_prefix = ?,
                file_name = coalesce(?, file_name)
            WHERE env_id = ?
            """,
            [root, *_identity_values(identity), file_name, env_id],
        )
        self._env.checkpoint()

    def set_identity(self, env_id: str, identity: Identity) -> None:
        """Record what ``env_id``'s root is now, at the same path."""
        self._env.execute(
            """
            UPDATE registry_environments
            SET identity_kind = ?, git_roots = ?, git_remote = ?, git_prefix = ?
            WHERE env_id = ?
            """,
            [*_identity_values(identity), env_id],
        )

    def set_file(self, env_id: str, file_name: str, data_key: DataKey) -> None:
        """Point ``env_id`` at a file under a new data key; the old key is gone once this commits.

        The checkpoint folds the old key out of the registry's write-ahead log too.
        """
        self._env.execute(
            "UPDATE registry_environments SET file_name = ?, data_key = ? WHERE env_id = ?",
            [file_name, validate_data_key(data_key), env_id],
        )
        self._env.checkpoint()

    def extra_folders(self, env_id: str) -> tuple[str, ...]:
        """The extra folders admitted for ``env_id`` on this machine (ADR-072 D4)."""
        row = self._env.execute(
            "SELECT extra_folders FROM registry_environments WHERE env_id = ?", [env_id]
        ).fetchone()
        if row is None or not row[0]:
            return ()
        try:
            found = json.loads(str(row[0]))
        except ValueError:
            return ()
        return tuple(str(p) for p in found if isinstance(p, str)) if isinstance(found, list) else ()

    def set_extra_folders(self, env_id: str, folders: tuple[str, ...]) -> None:
        """Replace the extra folders of ``env_id``. Kept here, never in a committed file."""
        self._env.execute(
            "UPDATE registry_environments SET extra_folders = ? WHERE env_id = ?",
            [json.dumps(sorted(set(folders))) if folders else None, env_id],
        )

    def max_age_days(self, env_id: str) -> int | None:
        """This machine's retention for ``env_id`` (ADR-072 D5), or ``None`` for the default."""
        row = self._env.execute(
            "SELECT max_age_days FROM registry_environments WHERE env_id = ?", [env_id]
        ).fetchone()
        try:
            return int(row[0]) if row is not None and row[0] not in (None, "") else None
        except (TypeError, ValueError):
            return None

    def set_max_age_days(self, env_id: str, days: int | None) -> None:
        """Set (or, with ``None``, clear) this machine's retention for ``env_id``."""
        self._env.execute(
            "UPDATE registry_environments SET max_age_days = ? WHERE env_id = ?",
            [None if days is None else str(days), env_id],
        )

    def remove(self, env_id: str) -> None:
        """Delete one environment's row, data key included, and checkpoint the registry."""
        self._env.execute("DELETE FROM registry_environments WHERE env_id = ?", [env_id])
        self._env.checkpoint()

    def list_environments(self) -> list[EnvironmentRecord]:
        """Every environment, in id order."""
        rows = self._env.execute(f"{_SELECT} ORDER BY env_id").fetchall()
        return [_record(row) for row in rows]

    def copy_to(self, path: Path, key: DataKey) -> None:
        """Copy the registry, and its snapshots, into a new file encrypted with ``key``."""
        self._env.copy_to(path, key)

    def record_token_economy(
        self,
        *,
        day: str,
        agent_id: str,
        vault_id: str,
        queries: int = 1,
        hits: int = 0,
        tokens_delivered: int = 0,
        dedup_saved: int = 0,
        cutoff_saved: int = 0,
        est_source_avoided: int = 0,
    ) -> None:
        """Accumulate counts-only Token Economy telemetry (never stores user content)."""
        self._env.execute(
            """
            INSERT INTO metrics_token_economy
              (day, agent_id, vault_id, queries, hits, tokens_delivered,
               dedup_saved, cutoff_saved, est_source_avoided)
            VALUES (CAST(? AS DATE), ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (day, agent_id, vault_id) DO UPDATE SET
              queries = metrics_token_economy.queries + excluded.queries,
              hits = metrics_token_economy.hits + excluded.hits,
              tokens_delivered = metrics_token_economy.tokens_delivered + excluded.tokens_delivered,
              dedup_saved = metrics_token_economy.dedup_saved + excluded.dedup_saved,
              cutoff_saved = metrics_token_economy.cutoff_saved + excluded.cutoff_saved,
              est_source_avoided =
                metrics_token_economy.est_source_avoided + excluded.est_source_avoided
            """,
            [
                day,
                agent_id,
                vault_id,
                queries,
                hits,
                tokens_delivered,
                dedup_saved,
                cutoff_saved,
                est_source_avoided,
            ],
        )

    def table_names(self) -> set[str]:
        """Names of tables present in the registry database."""
        rows = self._env.execute(
            "SELECT table_name FROM duckdb_tables() WHERE database_name = ?",
            [EnvironmentFile.ALIAS],
        ).fetchall()
        return {str(row[0]) for row in rows}

    def close(self) -> None:
        """Checkpoint and detach the registry."""
        self._env.close()


def _identity_values(identity: Identity | None) -> list[str | None]:
    if identity is None:
        return [None, None, None, None]
    return [identity.kind, identity.git_roots, identity.git_remote, identity.git_prefix]


def _record(row: tuple[object, ...]) -> EnvironmentRecord:
    kind = row[6]
    identity = (
        None
        if kind is None
        else Identity(str(kind), str(row[7] or ""), str(row[8] or ""), str(row[9] or ""))
    )
    return EnvironmentRecord(
        env_id=str(row[0]),
        root=str(row[1]),
        file_name=str(row[2]),
        data_key=validate_data_key(str(row[3])),
        domain=str(row[4]),
        sensitivity=str(row[5]),
        identity=identity,
    )
