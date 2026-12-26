"""3-Tier external connector sync service: Tier-1/3 membrane pull & Tier-2 ``sync_ingest`` (M3).

Implements Audit R2 invariants:
- Reconciles external items by immutable ``external_uid`` (never mutable ``display_uri``),
  preventing duplicates when issues/tickets are moved or renamed.
- Suppresses unchanged echoes via deterministic SHA-256 ``content_hash``.
- Enforces field-level Source of Truth (SoT): external providers own ``title``, ``remote_status``,
  ``display_uri``, and ``etag``; local ``koku`` retains ownership of ``stage_id``, ``priority``,
  and local ``orch_steps``/``orch_handoffs``.

Sensitivity handling: every ingested title and body is scrubbed via ``PolicyService.redactor()``
before persistence. Events carry IDs and counts only.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from koku.engine.errors import EngineError
from koku.model.enums import Sensitivity
from koku.services.authz import AuthzService
from koku.services.base import Service
from koku.services.handles import EnvironmentHandles
from koku.services.membrane import ExternalItem, ProviderMembrane
from koku.services.orchestration import OrchestrationService
from koku.services.plugins import PluginService
from koku.services.policy import PolicyService
from koku.services.runtime import Runtime
from koku.storage.environment import EnvironmentFile


def _content_hash(title: str, body: str, status: str) -> str:
    return hashlib.sha256(f"{title}\n{body}\n{status}".encode()).hexdigest()


def _parse_iso(raw: str) -> datetime | None:
    if not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt


def _map_remote_status(remote_status: str) -> str:
    low = remote_status.strip().lower()
    if low in ("closed", "done", "merged", "resolved", "completed"):
        return "done"
    if low in ("in_progress", "in progress", "active", "doing"):
        return "in_progress"
    if low in ("blocked", "on_hold"):
        return "blocked"
    return "backlog"


class ConnectorSyncService(Service):
    """Reconciles Tier-1 MCP, Tier-2 host snapshots, and Tier-3 CLI items into project vaults."""

    def __init__(
        self,
        rt: Runtime,
        handles: EnvironmentHandles,
        *,
        authz: AuthzService,
        plugins: PluginService,
        membrane: ProviderMembrane,
        orchestration: OrchestrationService,
        policy: PolicyService,
    ) -> None:
        super().__init__(rt, handles)
        self._authz = authz
        self._plugins = plugins
        self._membrane = membrane
        self._orchestration = orchestration
        self._policy = policy

    def sync_ingest(
        self,
        vault_id: str,
        *,
        agent_id: str,
        provider: str,
        items: Sequence[ExternalItem | Mapping[str, object]],
        connector_id: str = "tier2_host_snapshot",
        stage_id: str | None = None,
    ) -> dict[str, object]:
        """Tier-2 Host-Mediated Sync: redact, echo-suppress, and reconcile by ``external_uid``."""
        if not self._authz.workspace_allows_vault(vault_id):
            raise EngineError("CTX-AUTHZ-WS")

        redactor = self._policy.redactor()
        now = datetime.now(UTC).replace(tzinfo=None)

        normalized: list[ExternalItem] = []
        for entry in items:
            if isinstance(entry, ExternalItem):
                normalized.append(entry)
            else:
                uid = str(entry.get("external_uid", "")).strip()
                if not uid:
                    raise EngineError("CTX-SYNC-UID")
                normalized.append(
                    ExternalItem(
                        external_uid=uid,
                        display_uri=str(entry.get("display_uri", "")).strip(),
                        provider=provider,
                        kind=str(entry.get("kind", "issue")),
                        title=str(entry.get("title", "")),
                        body=str(entry.get("body", "")),
                        status=str(entry.get("status", "open")),
                        etag=str(entry.get("etag", "")),
                        updated_at_iso=str(
                            entry.get("updated_at") or entry.get("updated_at_iso") or ""
                        ),
                        metadata={},
                    )
                )

        def _reconcile(env: EnvironmentFile) -> tuple[int, int, int, list[str]]:
            created = 0
            updated = 0
            skipped_echo = 0
            synced_uids: list[str] = []

            target_stage = stage_id
            if target_stage is None:
                stg_row = env.execute(
                    "SELECT id FROM orch_stages ORDER BY seq_order ASC LIMIT 1"
                ).fetchone()
                if stg_row is not None:
                    target_stage = str(stg_row[0])

            for item in normalized:
                safe_title = redactor.redact(item.title).text
                safe_body = redactor.redact(item.body).text[:2000]
                chash = _content_hash(safe_title, safe_body, item.status)
                remote_ts = _parse_iso(item.updated_at_iso)

                existing = env.execute(
                    "SELECT display_uri, content_hash FROM orch_external_refs "
                    "WHERE external_uid = ?",
                    [item.external_uid],
                ).fetchone()
                if existing is not None:
                    prev_uri, prev_hash = str(existing[0]), str(existing[1])
                    if prev_hash == chash and prev_uri == item.display_uri:
                        skipped_echo += 1
                        continue
                    env.execute(
                        "UPDATE orch_external_refs SET display_uri = ?, provider = ?, "
                        "connector_id = ?, remote_status = ?, remote_etag = ?, content_hash = ?, "
                        "title_redacted = ?, summary_redacted = ?, remote_updated_at = ?, "
                        "last_synced_at = ? WHERE external_uid = ?",
                        [
                            item.display_uri,
                            provider,
                            connector_id,
                            item.status,
                            item.etag,
                            chash,
                            safe_title,
                            safe_body,
                            remote_ts,
                            now,
                            item.external_uid,
                        ],
                    )
                    # Field-level SoT: update remote-owned fields (title, description, status,
                    # external_uri) while preserving local stage_id, priority, and orch_steps!
                    match_uris = [item.external_uid, prev_uri] if prev_uri else [item.external_uid]
                    env.execute(
                        "UPDATE orch_work_items SET title = ?, description = ?, status = ?, "
                        "external_uri = ?, updated_at = ? "
                        "WHERE list_contains(?, external_uri)",
                        [
                            safe_title,
                            safe_body,
                            _map_remote_status(item.status),
                            item.external_uid,
                            now,
                            match_uris,
                        ],
                    )
                    updated += 1
                    synced_uids.append(item.external_uid)
                else:
                    env.execute(
                        "INSERT INTO orch_external_refs "
                        "(external_uid, display_uri, provider, connector_id, remote_status, "
                        "remote_etag, content_hash, title_redacted, summary_redacted, "
                        "remote_updated_at, last_synced_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [
                            item.external_uid,
                            item.display_uri,
                            provider,
                            connector_id,
                            item.status,
                            item.etag,
                            chash,
                            safe_title,
                            safe_body,
                            remote_ts,
                            now,
                        ],
                    )
                    if target_stage is not None:
                        wid = f"WRK-{uuid.uuid4().hex[:10]}"
                        env.execute(
                            "INSERT INTO orch_work_items "
                            "(id, stage_id, title, description, kind, priority, status, "
                            "external_uri, sensitivity, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, 'P2', ?, ?, 'internal', ?, ?)",
                            [
                                wid,
                                target_stage,
                                safe_title,
                                safe_body,
                                item.kind,
                                _map_remote_status(item.status),
                                item.external_uid,
                                now,
                                now,
                            ],
                        )
                    created += 1
                    synced_uids.append(item.external_uid)

            env.checkpoint()
            return created, updated, skipped_echo, synced_uids

        with self.rt.vault_lock(vault_id):
            created, updated, skipped_echo, synced_uids = self.handles.with_vault(
                vault_id, _reconcile
            )
        if synced_uids:
            self.handles.events.publish(
                "orch.item_synced",
                vault_id,
                ids=tuple(synced_uids),
                counts={
                    "created": created,
                    "updated": updated,
                    "skipped_echo": skipped_echo,
                },
            )
        return {
            "vault_id": vault_id,
            "provider": provider,
            "agent_id": agent_id,
            "created": created,
            "updated": updated,
            "skipped_echo": skipped_echo,
            "synced_uids": synced_uids,
        }

    def sync_connector(
        self,
        vault_id: str,
        *,
        agent_id: str,
        provider_id: str,
        query: Mapping[str, object],
        stage_id: str | None = None,
        since_iso: str | None = None,
        sensitivity: Sensitivity | str = Sensitivity.INTERNAL,
        remote_approved: bool = False,
    ) -> dict[str, object]:
        """Pull updates via ``ProviderMembrane`` (Tier-1 MCP or Tier-3 CLI) and reconcile."""
        items = self._membrane.invoke_connector_updates(
            agent_id=agent_id,
            vault_id=vault_id,
            provider_id=provider_id,
            query=query,
            since_iso=since_iso,
            sensitivity=sensitivity,
            remote_approved=remote_approved,
        )
        return self.sync_ingest(
            vault_id,
            agent_id=agent_id,
            provider=provider_id,
            connector_id=provider_id,
            items=items,
            stage_id=stage_id,
        )
