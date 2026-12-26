"""Tier-2 host-mediated snapshot sync with field-level Source of Truth and echo suppression."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from koku.storage.environment import EnvironmentFile


@dataclass(frozen=True, slots=True)
class ExternalSnapshot:
    """Normalized item pushed by a Tier-1/2/3 external connector."""

    external_uid: str
    display_uri: str
    provider: str
    kind: str
    title: str
    body: str
    status: str
    etag: str = ""
    updated_at_iso: str = ""


@dataclass(frozen=True, slots=True)
class SyncSummary:
    """Counts-only result of a ``sync_ingest`` pass."""

    created: int
    updated: int
    unchanged: int


def _content_hash(title: str, body: str, status: str, display_uri: str) -> str:
    payload = json.dumps(
        {"title": title, "body": body, "status": status, "display_uri": display_uri},
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _parse_iso_naive(value: str) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(UTC).replace(tzinfo=None)


def sync_external_items(
    env: EnvironmentFile,
    *,
    connector_id: str,
    items: Sequence[ExternalSnapshot],
    redact: Callable[[str], str] = lambda text: text,
    default_stage_id: str = "",
    now: datetime | None = None,
) -> SyncSummary:
    """Upsert ``orch_external_refs`` and reconcile linked ``orch_work_items``.

    Field-level Source of Truth (Audit R2):
    - External tracker owns ``title``, ``remote_status``, ``display_uri``, and
      ``remote_updated_at``.
    - Local orchestrator owns ``stage_id``, ``orch_steps``, ``orch_leases``, and ``orch_handoffs``.
    """
    ts = (datetime.now(tz=UTC) if now is None else now).astimezone(UTC).replace(tzinfo=None)
    created = 0
    updated = 0
    unchanged = 0

    with env.transaction():
        for item in items:
            clean_title = redact(item.title)
            clean_body = redact(item.body)
            digest = _content_hash(clean_title, clean_body, item.status, item.display_uri)
            existing = env.execute(
                "SELECT content_hash FROM orch_external_refs WHERE external_uid = ?",
                [item.external_uid],
            ).fetchone()
            if existing is not None and str(existing[0]) == digest:
                unchanged += 1
                continue

            remote_ts = _parse_iso_naive(item.updated_at_iso)
            if existing is None:
                created += 1
                env.execute(
                    "INSERT INTO orch_external_refs "
                    "(external_uid, display_uri, provider, connector_id, remote_status, "
                    "remote_etag, content_hash, title_redacted, summary_redacted, "
                    "remote_updated_at, last_synced_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        item.external_uid,
                        item.display_uri,
                        item.provider,
                        connector_id,
                        item.status,
                        item.etag,
                        digest,
                        clean_title,
                        clean_body,
                        remote_ts,
                        ts,
                    ],
                )
            else:
                updated += 1
                env.execute(
                    "UPDATE orch_external_refs SET display_uri = ?, remote_status = ?, "
                    "remote_etag = ?, content_hash = ?, title_redacted = ?, "
                    "summary_redacted = ?, remote_updated_at = ?, last_synced_at = ? "
                    "WHERE external_uid = ?",
                    [
                        item.display_uri,
                        item.status,
                        item.etag,
                        digest,
                        clean_title,
                        clean_body,
                        remote_ts,
                        ts,
                        item.external_uid,
                    ],
                )

            # Reconcile linked work item title/description ONLY (preserve local stage/steps/leases).
            linked = env.execute(
                "SELECT id FROM orch_work_items WHERE external_uri = ?", [item.display_uri]
            ).fetchone()
            if linked is not None:
                env.execute(
                    "UPDATE orch_work_items SET title = ?, description = ?, updated_at = ? "
                    "WHERE id = ?",
                    [clean_title, clean_body, ts, str(linked[0])],
                )
            elif default_stage_id:
                wid = f"WRK-{hashlib.sha256(item.external_uid.encode('utf-8')).hexdigest()[:12]}"
                env.execute(
                    "INSERT INTO orch_work_items "
                    "(id, stage_id, title, description, kind, priority, status, external_uri, "
                    "sensitivity, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, 'P2', 'ready', ?, 'internal', ?, ?)",
                    [
                        wid,
                        default_stage_id,
                        clean_title,
                        clean_body,
                        item.kind,
                        item.display_uri,
                        ts,
                        ts,
                    ],
                )

    return SyncSummary(created=created, updated=updated, unchanged=unchanged)


def snapshot_from_mapping(raw: Mapping[str, object], *, provider: str) -> ExternalSnapshot:
    """Parse a JSON-compatible mapping into an :class:`ExternalSnapshot`."""
    return ExternalSnapshot(
        external_uid=str(raw["external_uid"]),
        display_uri=str(raw["display_uri"]),
        provider=provider,
        kind=str(raw.get("kind", "issue")),
        title=str(raw["title"]),
        body=str(raw.get("body", "")),
        status=str(raw.get("status", "open")),
        etag=str(raw.get("etag", "")),
        updated_at_iso=str(raw.get("updated_at", "")),
    )
