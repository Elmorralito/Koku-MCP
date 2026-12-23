"""Assets and their preserved copies (docs/v1/04 §2; ADR-052, ADR-053).

Sensitivity handling: uris are user paths and origins name download sources; neither is logged.
Blob keys are key material and never leave this module except to open a blob store.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime

from koku.model.records import Asset
from koku.security.keys import DataKey, generate_data_key, validate_data_key
from koku.storage.codec import (
    asset_from_row,
    from_db_time,
    join_ids,
    json_text,
    load_json,
    to_db_time,
)
from koku.storage.repos.base import Repository
from koku.storage.sql import ASSET_SELECT


class AssetRepo(Repository):
    """The ``assets``, ``preserved`` and ``blob_key`` tables."""

    __slots__ = ()

    def upsert_asset(self, asset: Asset) -> None:
        """Insert or replace an asset row."""
        resolver = {
            "method": asset.resolver.method,
            "params": dict(asset.resolver.params),
            "change_signal": asset.resolver.change_signal,
            "replayable": asset.resolver.replayable,
            "volatility": asset.resolver.volatility,
        }
        self.env.execute(
            """
            INSERT OR REPLACE INTO assets
              (id, uri, kind, format, locale, resolver, asset_hash, domain, sensitivity,
               last_seen_at, origin)
            VALUES (?, ?, ?, ?, ?, ?::JSON::VARIANT, ?, ?, ?, ?, NULL)
            """,
            [
                asset.id,
                asset.uri,
                asset.kind.value,
                asset.format.value,
                asset.locale,
                json_text(resolver),
                asset.asset_hash,
                asset.domain,
                asset.sensitivity.value,
                to_db_time(asset.last_seen_at),
            ],
        )

    def set_origin(self, asset_id: str, origin: Mapping[str, str] | None) -> None:
        """Store (or clear, with ``None``) the OS download origin of an asset (ADR-053)."""
        self.env.execute(
            "UPDATE assets SET origin = ?::JSON::VARIANT WHERE id = ?",
            [json_text(dict(origin)) if origin else None, asset_id],
        )

    def origin_of(self, asset_id: str) -> dict[str, str]:
        """The stored download origin of an asset; empty when there is none."""
        row = self.env.execute(
            "SELECT origin::JSON FROM assets WHERE id = ?", [asset_id]
        ).fetchone()
        loaded = load_json(row[0]) if row is not None and row[0] is not None else None
        return {str(k): str(v) for k, v in (loaded or {}).items()}

    def get_asset(self, asset_id: str) -> Asset | None:
        """Fetch an asset by id."""
        return self.get_assets([asset_id]).get(asset_id)

    def get_assets(self, asset_ids: Iterable[str]) -> dict[str, Asset]:
        """Assets by id in one query. Missing ids are absent from the result."""
        ids = list(dict.fromkeys(asset_ids))
        if not ids:
            return {}
        rows = self.env.execute(
            f"{ASSET_SELECT} WHERE id IN (SELECT unnest(string_split(?, chr(31))))", [join_ids(ids)]
        ).fetchall()
        return {row[0]: asset_from_row(row) for row in rows}

    def list_asset_ids(self) -> list[str]:
        """Asset ids in order. Used to resolve ``asserted_by`` entity refs."""
        rows = self.env.execute("SELECT id FROM assets ORDER BY id").fetchall()
        return [row[0] for row in rows]

    def assets_at_path(self, path: str) -> list[Asset]:
        """Assets whose uri is ``path`` or ends with ``/path``, in id order. Not logged.

        The ``modify`` anchor convention: a path relative to the environment root matches the
        absolute uri it was stored under, and every asset that matches is returned.
        """
        rows = self.env.execute(
            f"{ASSET_SELECT} WHERE uri = ? OR ends_with(uri, ?) ORDER BY id",
            [path, "/" + path],
        ).fetchall()
        return [asset_from_row(row) for row in rows]

    def count_assets(self) -> int:
        """How many assets the file holds."""
        row = self.env.execute("SELECT count(*) FROM assets").fetchone()
        return int(row[0]) if row else 0

    def list_asset_uris(self) -> list[str]:
        """Every asset uri, in id order. Uris are user paths and are not logged."""
        return [row[0] for row in self.env.execute("SELECT uri FROM assets ORDER BY id").fetchall()]

    def list_assets(self) -> list[Asset]:
        """Every asset, in id order."""
        return [
            asset_from_row(row)
            for row in self.env.execute(f"{ASSET_SELECT} ORDER BY id").fetchall()
        ]

    def find_asset_by_uri(self, uri: str) -> Asset | None:
        """The asset at ``uri``, if any. The uri is not logged.

        Assets are stored under an absolute path (``engine/ingest.py``), but a caller (the
        ``ctx_record`` tool, a CLI anchor) naturally passes a path relative to the environment
        root, the same convention :meth:`assets_at_path` applies for ``modify``. An exact
        match wins; otherwise a path ending in ``/<uri>`` resolves only
        when exactly one asset matches, so an ambiguous relative path is left unresolved
        rather than guessed at.
        """
        rows = self.env.execute(
            "SELECT id, uri FROM assets WHERE uri = ? OR ends_with(uri, ?)",
            [uri, "/" + uri],
        ).fetchall()
        if not rows:
            return None
        exact = [row[0] for row in rows if row[1] == uri]
        if exact:
            return self.get_asset(exact[0])
        if len(rows) == 1:
            return self.get_asset(rows[0][0])
        return None

    # -- preserve mode (ADR-052) -------------------------------------------------------------

    def blob_key(self) -> DataKey:
        """The key that encrypts this environment's blobs; made on first use, kept in the file."""
        row = self.env.execute("SELECT key FROM blob_key WHERE id = 1").fetchone()
        if row is not None:
            return validate_data_key(str(row[0]))
        fresh = generate_data_key()
        self.env.execute("INSERT INTO blob_key VALUES (1, ?)", [fresh])
        return fresh

    def has_blob_key(self) -> bool:
        """True once a blob has been stored."""
        return self.env.execute("SELECT 1 FROM blob_key WHERE id = 1").fetchone() is not None

    def add_preserved(self, asset_id: str, blob_id: str, size: int, when: datetime) -> None:
        """Record that ``blob_id`` is the current preserved copy of an asset.

        Earlier copies of the asset that had no end date get one by :meth:`end_preserved`.
        """
        self.env.execute(
            "INSERT OR REPLACE INTO preserved (asset_id, blob_id, size, taken_at, expires_at) "
            "VALUES (?, ?, ?, ?, NULL)",
            [asset_id, blob_id, size, to_db_time(when)],
        )

    def end_preserved(self, asset_id: str, until: datetime, *, keep: str | None = None) -> int:
        """Give the copies of an asset that have no end date one; ``keep`` is the current copy."""
        row = self.env.execute(
            "SELECT count(*) FROM preserved WHERE asset_id = ? AND expires_at IS NULL "
            "AND blob_id IS DISTINCT FROM ?",
            [asset_id, keep],
        ).fetchone()
        self.env.execute(
            "UPDATE preserved SET expires_at = ? WHERE asset_id = ? AND expires_at IS NULL "
            "AND blob_id IS DISTINCT FROM ?",
            [to_db_time(until), asset_id, keep],
        )
        return int(row[0]) if row else 0

    def preserved_for(
        self, asset_id: str
    ) -> list[tuple[str, int, datetime | None, datetime | None]]:
        """Copies of an asset, newest first: blob id, size, taken at, expires at."""
        rows = self.env.execute(
            "SELECT blob_id, size, taken_at, expires_at FROM preserved WHERE asset_id = ? "
            "ORDER BY taken_at DESC, blob_id",
            [asset_id],
        ).fetchall()
        return [(str(r[0]), int(r[1]), from_db_time(r[2]), from_db_time(r[3])) for r in rows]

    def preserved_assets(self) -> list[str]:
        """Ids of the assets that have a preserved copy."""
        rows = self.env.execute("SELECT DISTINCT asset_id FROM preserved ORDER BY 1").fetchall()
        return [str(r[0]) for r in rows]

    def drop_expired_preserved(self, now: datetime) -> int:
        """Delete the index rows whose end date has passed. Returns how many."""
        row = self.env.execute(
            "SELECT count(*) FROM preserved WHERE expires_at IS NOT NULL AND expires_at <= ?",
            [to_db_time(now)],
        ).fetchone()
        self.env.execute(
            "DELETE FROM preserved WHERE expires_at IS NOT NULL AND expires_at <= ?",
            [to_db_time(now)],
        )
        return int(row[0]) if row else 0

    def forget_preserved(self, asset_id: str) -> int:
        """Delete every index row of one asset. Returns how many."""
        row = self.env.execute(
            "SELECT count(*) FROM preserved WHERE asset_id = ?", [asset_id]
        ).fetchone()
        self.env.execute("DELETE FROM preserved WHERE asset_id = ?", [asset_id])
        return int(row[0]) if row else 0

    def blobs_in_use(self) -> set[str]:
        """Blob ids some index row still names."""
        rows = self.env.execute("SELECT DISTINCT blob_id FROM preserved").fetchall()
        return {str(r[0]) for r in rows}
