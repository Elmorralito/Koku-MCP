"""One encrypted DuckDB file per environment (ADR-002; docs/v1/04 §1, §5, §15).

:class:`EnvironmentFile` owns a single DuckDB connection with the environment file attached
under :data:`EnvironmentFile.ALIAS`. It is the engine of the file: create, open and attach,
migrations, transactions and their commit callbacks, checkpoint, copy and relocation, and the
upkeep of the BM25 index. Reads and writes of the v1 tables live in the repositories of
:mod:`koku.storage.repos` (ADR-068), which take an ``EnvironmentFile`` and join its
transactions.

Sensitivity handling: statement and evidence text pass through this module on their way to an
encrypted file. Nothing here logs content, query text or keys; exceptions carry ids only.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import duckdb

from koku.model.hashing import statement_hash
from koku.model.ids import asset_id
from koku.security.keys import DataKey, validate_data_key
from koku.storage.codec import (
    join_ids,
    to_db_time,
)
from koku.storage.errors import (
    EdgeEndpointError,
    EnvironmentLockedError,
    MigrationError,
    RelocationConflictError,
    SchemaVersionError,
    StatementNotFoundError,
    StorageError,
)
from koku.storage.schema import MIGRATIONS, SCHEMA_VERSION
from koku.storage.snapshot import list_snapshots, renamed_snapshot, snapshot_pre_migration
from koku.storage.sql import (
    INSERT_RELOCATED,
    INSERT_ROWS,
    RELOCATED_ROWS,
)
from koku.storage.types import CellFact, Reached, ReviewItem, StatementKey

__all__ = [
    "CellFact",
    "EdgeEndpointError",
    "EnvironmentFile",
    "EnvironmentLockedError",
    "MigrationError",
    "Reached",
    "RelocationConflictError",
    "ReviewItem",
    "SchemaVersionError",
    "StatementKey",
    "StatementNotFoundError",
    "StorageError",
    "delete_files",
]

# DuckDB 1.5.6 tries `import pandas` twice for every bound parameter when pandas is missing, and
# each failed import searches the whole path: most of the time spent storing a large file.
# A None entry makes those imports fail at once; nothing in koku uses pandas.
if "pandas" not in sys.modules and importlib.util.find_spec("pandas") is None:
    sys.modules["pandas"] = None  # type: ignore[assignment]

# DuckDB 2.0.0 takes over a minute per search on a BM25 index 1.5.6 built over 192,000
# statements, and milliseconds once it rebuilds the index itself, so the index records the
# version that built it. The recipe is part of the mark too: an index built with another recipe
# counts as another version's and is rebuilt when the file opens (ADR-034).
_FTS_RECIPE = "stopwords-none-unicode-tokens"
_FTS_BUILDER = (
    "duckdb "
    + "".join(c for c in duckdb.__version__ if c.isalnum() or c in ".+-")
    + f" {_FTS_RECIPE}"
)


def _is_locked_error(exc: duckdb.Error) -> bool:
    """Match DuckDB's two "no key / wrong key" messages (verified against 1.5.6 and 2.0.0)."""
    msg = str(exc)
    return "without a key" in msg or "Wrong encryption key" in msg


def _sql_path(path: Path) -> str:
    """``path`` as the body of a SQL string literal: ATTACH takes no bound parameters."""
    return str(path).replace("'", "''")


def _moved_uri(uri: str, old: str, prefix: str, new: str) -> str:
    return new if uri == old else new.rstrip("/") + "/" + uri[len(prefix) :]


def delete_files(path: Path) -> None:
    """Remove an environment file, its write-ahead log and its pre-migration snapshots.

    Missing files are fine. Without its key a removed file's backups cannot be opened
    (docs/v1/12 §3); this does not reach those copies.
    """
    for snapshot in list_snapshots(path):
        snapshot.with_name(f"{snapshot.name}.wal").unlink(missing_ok=True)
        snapshot.unlink(missing_ok=True)
    path.with_name(f"{path.name}.wal").unlink(missing_ok=True)
    path.unlink(missing_ok=True)


def spill_directory(path: Path) -> Path:
    """Where DuckDB spills large sorts and copies for the environment file at ``path``."""
    absolute = Path(path).resolve()
    return absolute.with_name(f"{absolute.name}.tmp")


def _copy_file(source: Path, source_key: DataKey, target: Path, target_key: DataKey) -> None:
    """Re-encrypt a closed file under ``target_key``, schema as it is: nothing is migrated.

    A leftover write-ahead log is read with the file (DuckDB replays it on a read-only attach).
    """
    con = duckdb.connect()
    try:
        con.execute(
            f"ATTACH '{_sql_path(source)}' AS src "
            f"(ENCRYPTION_KEY '{validate_data_key(source_key)}', READ_ONLY)"
        )
        con.execute(
            f"ATTACH '{_sql_path(target)}' AS dst "
            f"(ENCRYPTION_KEY '{validate_data_key(target_key)}')"
        )
        con.execute("COPY FROM DATABASE src TO dst")
        con.execute("CHECKPOINT dst")
    finally:
        con.close()


class EnvironmentFile:
    """Handle on one environment's encrypted DuckDB file.

    Use :meth:`create` for a new environment and :meth:`open` for an existing one. The handle is
    a context manager; closing it checkpoints and detaches the file. A file can be attached
    only once per process, which matches the single-writer rule (docs/v1/04 §1).
    """

    ALIAS = "env"

    def __init__(
        self,
        path: Path,
        key: DataKey,
        *,
        read_only: bool = False,
        memory_limit: str = "1GB",
    ) -> None:
        self._path = Path(path)
        self._key = validate_data_key(key)
        self._read_only = read_only
        self._depth = 0
        # Callbacks waiting for the outermost transaction to commit (ADR-068 event feed).
        self._after_commit: list[Callable[[], None]] = []
        #: Normalized statement text -> ids, built on first use by ``SearchRepo.text_groups``
        #: and kept current by ``StatementRepo`` writes through this handle.
        self.text_index: dict[str, set[str]] | None = None
        self._con: duckdb.DuckDBPyConnection | None = duckdb.connect()
        self._con.execute("SET memory_limit = ?", [memory_limit])
        # An in-memory connection spills to ``.tmp`` under the working directory. The engine runs
        # from ``/`` under launchd, where that is a read-only volume, so pin the spill directory
        # beside the environment file, as DuckDB does for a file-backed database.
        self._con.execute("SET temp_directory = ?", [str(spill_directory(self._path))])
        self._attach()

    @property
    def _db(self) -> duckdb.DuckDBPyConnection:
        if self._con is None:
            raise StorageError(f"environment file is closed: {self._path.name}")
        return self._con

    # -- lifecycle --------------------------------------------------------------------------

    @classmethod
    def create(cls, path: Path, key: DataKey, **options: Any) -> Self:  # noqa: ANN401
        """Create a new encrypted environment file at ``path`` and apply all migrations."""
        path = Path(path)
        if path.exists():
            raise StorageError(f"environment file already exists: {path.name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        env = cls(path, key, **options)
        try:
            env._migrate()
        except Exception:
            env.close()
            raise
        return env

    @classmethod
    def open(cls, path: Path, key: DataKey, *, read_only: bool = False, **options: Any) -> Self:  # noqa: ANN401
        """Open an existing environment file; migrate forward unless ``read_only``.

        A write-open that needs migration is snapshotted first (docs/v1/04 §7, §9): the
        pre-migration bytes are copied to ``snapshots/`` beside the file before anything
        changes, so a bad migration can be undone by restoring that copy with the same key.
        """
        path = Path(path)
        if not path.exists():
            raise StorageError(f"environment file not found: {path.name}")
        env = cls(path, key, read_only=read_only, **options)
        try:
            version = env.schema_version
            if version > SCHEMA_VERSION:
                raise SchemaVersionError(
                    f"file schema v{version} is newer than engine schema v{SCHEMA_VERSION}"
                )
            if version == SCHEMA_VERSION:
                return env
            if read_only:
                raise SchemaVersionError(
                    f"file schema v{version} needs migration; open read-write first"
                )
        except Exception:
            env.close()
            raise
        env.close()
        snapshot_pre_migration(path, from_version=version)
        env = cls(path, key, **options)
        try:
            env._migrate()
        except Exception:
            env.close()
            raise
        return env

    def _attach(self) -> None:
        # ENCRYPTION_KEY cannot be a bound parameter; the key is validated hex, so the literal
        # is safe to interpolate (koku.security.keys.validate_data_key).
        opts = [f"ENCRYPTION_KEY '{self._key}'"]
        if self._read_only:
            opts.append("READ_ONLY")
        # ATTACH takes no bound parameters either; escape the path as a SQL string literal.
        sql = f"ATTACH '{_sql_path(self._path)}' AS {self.ALIAS} ({', '.join(opts)})"
        con = self._db
        try:
            con.execute(sql)
        except duckdb.Error as exc:
            con.close()
            self._con = None
            if _is_locked_error(exc):
                raise EnvironmentLockedError(
                    f"cannot open {self._path.name}: key missing or wrong"
                ) from None
            raise StorageError(f"cannot attach {self._path.name}: {type(exc).__name__}") from exc
        con.execute(f"USE {self.ALIAS}")

    def close(self) -> None:
        """Checkpoint (when writable) and release the file. Safe to call twice."""
        con = self._con
        if con is None:
            return
        try:
            if not self._read_only:
                con.execute("CHECKPOINT")
        finally:
            con.close()
            self._con = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def copy_to(self, path: Path, key: DataKey) -> None:
        """Write this file, and its pre-migration snapshots, into new files encrypted with ``key``.

        Key rotation (docs/v1/04 §5): ``COPY FROM DATABASE`` copies tables, constraints, ART
        indexes and the ``fts`` index as they are. Each snapshot is re-encrypted and named for
        ``path``, so ``list_snapshots(path)`` finds it. Nothing is written over an existing
        file; on a failure the partial copies are removed and this file is left as it was.
        """
        target_key = validate_data_key(key)
        target = Path(path)
        if target.exists():
            raise StorageError(f"environment file already exists: {target.name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        con = self._db
        try:
            con.execute(f"ATTACH '{_sql_path(target)}' AS _copy (ENCRYPTION_KEY '{target_key}')")
            try:
                con.execute(f"COPY FROM DATABASE {self.ALIAS} TO _copy")
                con.execute("CHECKPOINT _copy")
            finally:
                con.execute("DETACH _copy")
            for snapshot in list_snapshots(self._path):
                copy = renamed_snapshot(snapshot, self._path, target)
                _copy_file(snapshot, self._key, copy, target_key)
        except (duckdb.Error, OSError) as exc:
            delete_files(target)
            raise StorageError(f"cannot copy {self._path.name}: {type(exc).__name__}") from exc

    @property
    def path(self) -> Path:
        """Location of the environment file."""
        return self._path

    @property
    def read_only(self) -> bool:
        """Whether the file was attached read-only."""
        return self._read_only

    # -- schema -----------------------------------------------------------------------------

    @property
    def schema_version(self) -> int:
        """Highest applied migration, or 0 for an empty file."""
        tables = {
            r[0]
            for r in self._db.execute(
                "SELECT table_name FROM duckdb_tables() WHERE database_name = ?", [self.ALIAS]
            ).fetchall()
        }
        if "schema_version" not in tables:
            return 0
        row = self._db.execute("SELECT max(version) FROM schema_version").fetchone()
        return int(row[0]) if row and row[0] is not None else 0

    def _migrate(self) -> None:
        current = self.schema_version
        for migration in MIGRATIONS:
            if migration.version <= current:
                continue
            try:
                with self.transaction():
                    for stmt in migration.statements:
                        self._db.execute(stmt)
                    self._db.execute(
                        "INSERT INTO schema_version VALUES (?, ?, ?)",
                        [
                            migration.version,
                            to_db_time(datetime.now(tz=UTC)),
                            migration.description,
                        ],
                    )
            except duckdb.Error as exc:
                raise MigrationError(
                    f"migration v{migration.version} failed: {type(exc).__name__}"
                ) from exc

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run a block atomically (docs/v1/00 §6: atomic updates within an environment).

        A block inside another joins the outer transaction, so a caller can batch writes that
        are atomic on their own (docs/v1/04 §15). A failure rolls the outermost block back.
        """
        if self._depth:
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
            return
        self._db.execute("BEGIN TRANSACTION")
        self._depth = 1
        try:
            yield
        except BaseException:
            self._depth = 0
            self._after_commit.clear()
            self._db.execute("ROLLBACK")
            raise
        else:
            self._depth = 0
            self._db.execute("COMMIT")
            waiting, self._after_commit = self._after_commit, []
            for callback in waiting:
                # A subscriber's failure must not undo or fail the write that committed.
                with suppress(Exception):
                    callback()

    @property
    def in_transaction(self) -> bool:
        """Whether a :meth:`transaction` block is open."""
        return self._depth > 0

    def on_commit(self, callback: Callable[[], None]) -> None:
        """Run ``callback`` after the open transaction commits, or now when none is open.

        A rollback drops it, so whatever it announces never describes a write that was undone.
        """
        if not self._depth:
            with suppress(Exception):
                callback()
            return
        self._after_commit.append(callback)

    def checkpoint(self) -> None:
        """Flush the WAL into the encrypted file."""
        self._db.execute("CHECKPOINT")

    def counts(self) -> dict[str, int]:
        """Row counts of the node, evidence and edge tables (for ``koku status``)."""
        out: dict[str, int] = {}
        for table in ("assets", "statements", "evidence", "concepts", "edges"):
            row = self._db.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608
            out[table] = int(row[0]) if row else 0
        return out

    # -- relocation (ADR-025) ----------------------------------------------------------------

    def relocated_copy(self, path: Path, old_root: str, new_root: str) -> int:
        """Write a copy of this file whose assets under ``old_root`` live under ``new_root``.

        A moved repository keeps its environment: each moved asset's uri takes the new prefix
        and, since an asset id derives from its uri, a new id. Evidence, ``asserted_by`` and the
        statement hashes built from it, edges, review payloads and adjacency follow. The rows
        are bulk-loaded into a new file under the same key, which costs about as much as
        :meth:`copy_to`; rewriting them in place cost ten times more. Statement ids do not
        change, so the ``fts`` index is copied as it is. Returns how many assets moved; with
        none, nothing is written. An asset already at a new uri raises
        :class:`RelocationConflictError`. Snapshots are not copied. Paths are not logged.
        """
        old = old_root if old_root == "/" else old_root.rstrip("/")
        new = new_root if new_root == "/" else new_root.rstrip("/")
        prefix = old if old.endswith("/") else old + "/"
        if old == new:
            return 0
        rows = self._db.execute(
            "SELECT id, uri FROM assets WHERE uri = ? OR starts_with(uri, ?) ORDER BY id",
            [old, prefix],
        ).fetchall()
        mapping = [
            (str(row[0]), asset_id(moved), moved)
            for row in rows
            for moved in (_moved_uri(str(row[1]), old, prefix, new),)
        ]
        if not mapping:
            return 0
        taken = {
            row[0]
            for row in self._db.execute(
                "SELECT id FROM assets WHERE id IN (SELECT unnest(string_split(?, chr(31))))",
                [join_ids(new_id for _old, new_id, _uri in mapping)],
            ).fetchall()
        } - {old_id for old_id, _new_id, _uri in mapping}
        if taken:
            raise RelocationConflictError(f"{len(taken)} assets already exist at the new root")
        target = Path(path)
        if target.exists():
            raise StorageError(f"environment file already exists: {target.name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        con = self._db
        try:
            self._stage_relocation(mapping, old, prefix, new)
            con.execute(f"ATTACH '{_sql_path(target)}' AS _copy (ENCRYPTION_KEY '{self._key}')")
            try:
                con.execute(f"COPY FROM DATABASE {self.ALIAS} TO _copy (SCHEMA)")
                tables = con.execute(
                    "SELECT schema_name, table_name FROM duckdb_tables() "
                    "WHERE database_name = ? AND NOT temporary ORDER BY schema_name, table_name",
                    [self.ALIAS],
                ).fetchall()
                with self.transaction():
                    for schema, table in tables:
                        template = RELOCATED_ROWS.get((schema, table))
                        # Schema and table names come from DuckDB's catalog, not from a caller.
                        plain = f'SELECT * FROM {self.ALIAS}."{schema}"."{table}"'  # noqa: S608
                        rows_sql = plain if template is None else template.format(db=self.ALIAS)
                        con.execute(f'INSERT INTO _copy."{schema}"."{table}" {rows_sql}')
                con.execute("CHECKPOINT _copy")
            finally:
                con.execute("DETACH _copy")
        except (duckdb.Error, OSError) as exc:
            delete_files(target)
            raise StorageError(f"cannot copy {self._path.name}: {type(exc).__name__}") from exc
        finally:
            for scratch in ("_relocated", "_reasserted"):
                con.execute(f"DROP TABLE IF EXISTS temp.{scratch}")
        return len(mapping)

    def _stage_relocation(
        self, mapping: Sequence[tuple[str, str, str]], old: str, prefix: str, new: str
    ) -> None:
        """Temp tables the relocated copy joins: new asset ids, asserters and review payloads.

        A statement asserted by a moved asset names the new id, and its hash is recomputed
        because the hash covers the asserter (docs/v1/03 §3). Ids, asserters and hashes never
        contain U+001F, so those columns are bound as joined strings. Text is not logged.
        """
        con = self._db
        con.execute(
            "CREATE TEMP TABLE _relocated (old_id VARCHAR, new_id VARCHAR, new_uri VARCHAR)"
        )
        for start in range(0, len(mapping), INSERT_ROWS):
            chunk = mapping[start : start + INSERT_ROWS]
            con.execute(
                INSERT_RELOCATED + ", ".join(["(?, ?, ?)"] * len(chunk)),
                [value for row in chunk for value in row],
            )
        reasserted = [
            (str(row[0]), f"E:{row[4]}", str(row[1]), str(row[2]), str(row[3]))
            for row in con.execute(
                "SELECT s.id, s.type, s.text, s.certainty, m.new_id "
                "FROM statements s JOIN _relocated m ON s.asserted_by = 'E:' || m.old_id"
            ).fetchall()
        ]
        con.execute(
            "CREATE TEMP TABLE _reasserted "
            "(id VARCHAR, asserted_by VARCHAR, statement_hash VARCHAR)"
        )
        if reasserted:
            con.execute(
                "INSERT INTO _reasserted SELECT unnest(string_split(?, chr(31))), "
                "unnest(string_split(?, chr(31))), unnest(string_split(?, chr(31)))",
                [
                    join_ids(item[0] for item in reasserted),
                    join_ids(item[1] for item in reasserted),
                    join_ids(
                        statement_hash(type_=kind, text=text, asserted_by=by, certainty=certainty)
                        for _id, by, kind, text, certainty in reasserted
                    ),
                ],
            )

    # -- maintenance (ADR-004) ---------------------------------------------------------------

    def reorder_statements(self) -> int:
        """Rewrite ``statements`` in (``domain``, ``status``, ``type``, ``id``) order.

        DuckDB has no CLUSTER, so the rows are copied out and re-inserted in one transaction;
        zonemaps then prune on those columns. Returns the number of rows rewritten.
        """
        with self.transaction():
            self._db.execute("CREATE TEMP TABLE _statements_sorted AS SELECT * FROM statements")
            self._db.execute("DELETE FROM statements")
            self._db.execute(
                "INSERT INTO statements SELECT * FROM _statements_sorted "
                "ORDER BY domain, status, type, id"
            )
            self._db.execute("DROP TABLE _statements_sorted")
        row = self._db.execute("SELECT count(*) FROM statements").fetchone()
        return int(row[0]) if row else 0

    def rebuild_fts(self) -> bool:
        """Rebuild the BM25 index over statement text. False when ``fts`` cannot be loaded.

        The extension is loaded, never installed: tests and the engine stay offline. Without it,
        callers fall back to a token scan. The index records the DuckDB version that built it
        (:meth:`fts_current`).
        """
        if not self._load_fts():
            return False
        # No stopword list: the stock one is English and drops words such as "second" that name
        # a thing in other contexts ("second approver"); BM25's idf already weighs common words
        # down in any language. A token is a run of letters or digits in any script: the stock
        # separator is "anything but a-z", which never indexes a number ("64 %", "420") or a
        # word in a non-Latin script.
        self._db.execute(
            "PRAGMA create_fts_index('statements', 'id', 'text', stopwords = 'none', "
            "ignore = '[^\\p{L}\\p{N}]+', overwrite = 1)"
        )
        self._db.execute(f"COMMENT ON TABLE fts_main_statements.docs IS '{_FTS_BUILDER}'")
        return True

    def fts_current(self) -> bool | None:
        """Whether the BM25 index was built by this DuckDB version; ``None`` when there is none.

        An index built before versions were recorded counts as another version's.
        """
        row = self._db.execute(
            "SELECT comment FROM duckdb_tables() "
            "WHERE database_name = ? AND schema_name = ? AND table_name = 'docs'",
            [self.ALIAS, "fts_main_statements"],
        ).fetchone()
        if row is None:
            return None
        return bool(row[0] == _FTS_BUILDER)

    def fts_behind(self) -> bool:
        """Whether statements exist that the BM25 index does not hold.

        A pass that wrote statements and stopped before the index was rebuilt (a crash, or a
        job that never reached idle maintenance) leaves them unsearchable by words, though the
        scan fallback would find them; an index with no row for a statement is behind. False
        when there is no index: that case is :meth:`fts_current`'s.
        """
        if self.fts_current() is None:
            return False
        row = self._db.execute(
            "SELECT (SELECT count(*) FROM statements) - "
            "(SELECT count(*) FROM fts_main_statements.docs)"
        ).fetchone()
        return bool(row and row[0] > 0)

    def fts_available(self) -> bool:
        """True when the ``fts`` extension loads. This does not install it."""
        return self._load_fts()

    def _load_fts(self) -> bool:
        try:
            self._db.execute("LOAD fts")
        except duckdb.Error:
            return False
        return True

    # -- raw access (repositories, the engine and tests) ----------------------------------

    def execute(
        self, sql: str, params: Sequence[object] | None = None
    ) -> duckdb.DuckDBPyConnection:
        """Run arbitrary SQL against the attached file. For repositories, the engine and tests."""
        return self._db.execute(sql, list(params) if params is not None else None)

    def executemany(self, sql: str, rows: Iterable[Sequence[object]]) -> None:
        """Run one statement once per row of parameters. For repositories."""
        self._db.executemany(sql, [list(row) for row in rows])
