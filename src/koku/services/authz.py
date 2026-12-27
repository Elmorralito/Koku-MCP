"""Multi-agent identity, shared authorization grants, approvals, and workspace profiles (M2).

Persists agent identities (hashed bearer tokens only), shared or per-agent grants, and pending
interactive approvals in ``registry.duckdb``. Also enforces R2-04 non-interactive TTY refusal
for privileged administrative actions and atomic active-workspace profile switching.

Sensitivity handling: raw bearer tokens are returned once at registration and never logged or
stored; only SHA-256 hashes live in ``authz_agents``. Events carry IDs only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sys
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from koku.engine.errors import EngineError
from koku.security import presence
from koku.services.base import Service
from koku.services.handles import EnvironmentHandles
from koku.services.runtime import Runtime

DEFAULT_TRUST_GROUP = "trusted_local"


def hash_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of ``raw_token`` (only the hash is persisted)."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def require_user_presence(
    action: str,
    *,
    platform: str | None = None,
    which: presence.BinaryFinder | None = None,
    runner: presence.CommandRunner | None = None,
) -> presence.PresenceResult:
    """R2-04 optional OS presence gate: raise ``CTX-AUTHZ-PRESENCE`` if not verified."""
    _ = action
    result = presence.verify_user_presence(platform=platform, which=which, runner=runner)
    if not result.verified:
        raise EngineError("CTX-AUTHZ-PRESENCE")
    return result


def require_interactive_tty(
    action: str,
    *,
    stdin: object | None = None,
    ui_token: str | None = None,
    expected_ui_token: str | None = None,
    enforce_user_presence: bool | None = None,
    presence_runner: presence.CommandRunner | None = None,
    presence_which: presence.BinaryFinder | None = None,
    presence_platform: str | None = None,
) -> None:
    """R2-04 mitigation: refuse privileged CLI writes when stdin is not a TTY.

    A signed one-time loopback UI action token (``ui_token`` matching ``expected_ui_token``)
    satisfies the check when triggered from the local Control Plane UI. When
    ``KOKU_REQUIRE_USER_PRESENCE`` is enabled (or ``enforce_user_presence=True``), the OS
    user-presence backend must also verify physical presence (``CTX-AUTHZ-PRESENCE``).
    """
    token_ok = bool(
        ui_token and expected_ui_token and hmac.compare_digest(ui_token, expected_ui_token)
    )
    stream = sys.stdin if stdin is None else stdin
    isatty = getattr(stream, "isatty", None)
    tty_ok = bool(callable(isatty) and isatty())
    if not (token_ok or tty_ok):
        raise EngineError("CTX-AUTHZ-TTY")
    need_presence = (
        presence.presence_required() if enforce_user_presence is None else enforce_user_presence
    )
    if need_presence:
        require_user_presence(
            action,
            platform=presence_platform,
            which=presence_which,
            runner=presence_runner,
        )


@dataclass(frozen=True, slots=True)
class AgentRecord:
    """One registered local MCP agent identity."""

    agent_id: str
    display_name: str
    host_kind: str
    token_hash: str
    trust_group: str


@dataclass(frozen=True, slots=True)
class GrantRecord:
    """One authorization grant scoped to an agent or trust group."""

    grant_id: str
    subject_kind: str  # 'agent' | 'trust_group'
    subject_id: str
    scope_kind: str  # 'global_brain' | 'workspace' | 'project' | 'connector'
    scope_id: str
    capability: str
    granted_by: str
    expires_at: datetime | None = None
    revoked_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class PendingApproval:
    """One pending interactive authorization or mutation approval."""

    approval_id: str
    agent_id: str
    kind: str
    vault_id: str
    payload: Mapping[str, object]
    status: str
    expires_at: datetime
    base_hash: str | None = None


def _naive(dt: datetime) -> datetime:
    return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt


def _aware(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return None


class AuthzService(Service):
    """Agent tokens, shared/per-agent grants, approval queue, and active workspace profile."""

    def __init__(self, rt: Runtime, handles: EnvironmentHandles) -> None:
        super().__init__(rt, handles)
        self._active_workspace_id: str | None = None

    # -- agent identity & bearer tokens ------------------------------------------------------

    def register_agent(
        self,
        agent_id: str,
        *,
        display_name: str,
        host_kind: str,
        trust_group: str = DEFAULT_TRUST_GROUP,
    ) -> tuple[AgentRecord, str]:
        """Mint a fresh bearer token for ``agent_id`` and persist only its SHA-256 hash."""
        raw_token = secrets.token_urlsafe(32)
        digest = hash_token(raw_token)
        now = _naive(datetime.now(UTC))
        with self.rt.registry_lock, self.handles.registry.lock:
            self.handles.registry._env.execute(
                """
                INSERT INTO authz_agents
                  (agent_id, display_name, host_kind, token_hash, trust_group,
                   created_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, NULL)
                ON CONFLICT (agent_id) DO UPDATE SET
                  display_name = excluded.display_name,
                  host_kind = excluded.host_kind,
                  token_hash = excluded.token_hash,
                  trust_group = excluded.trust_group
                """,
                [agent_id, display_name, host_kind, digest, trust_group, now],
            )
            self.handles.registry._env.checkpoint()
        return (
            AgentRecord(
                agent_id=agent_id,
                display_name=display_name,
                host_kind=host_kind,
                token_hash=digest,
                trust_group=trust_group,
            ),
            raw_token,
        )

    def authenticate_token(self, raw_token: str) -> AgentRecord | None:
        """Verify ``raw_token`` in constant time against ``authz_agents`` and touch last_seen."""
        if not raw_token:
            return None
        candidate_hash = hash_token(raw_token)
        with self.rt.registry_lock, self.handles.registry.lock:
            rows = self.handles.registry._env.execute(
                "SELECT agent_id, display_name, host_kind, token_hash, trust_group "
                "FROM authz_agents"
            ).fetchall()
            matched: AgentRecord | None = None
            for r in rows:
                stored_hash = str(r[3])
                if hmac.compare_digest(stored_hash, candidate_hash):
                    matched = AgentRecord(
                        agent_id=str(r[0]),
                        display_name=str(r[1]),
                        host_kind=str(r[2]),
                        token_hash=stored_hash,
                        trust_group=str(r[4]),
                    )
            if matched is not None:
                self.handles.registry._env.execute(
                    "UPDATE authz_agents SET last_seen_at = ? WHERE agent_id = ?",
                    [_naive(datetime.now(UTC)), matched.agent_id],
                )
            return matched

    def get_agent(self, agent_id: str) -> AgentRecord | None:
        """Look up one registered agent by id."""
        with self.rt.registry_lock, self.handles.registry.lock:
            row = self.handles.registry._env.execute(
                "SELECT agent_id, display_name, host_kind, token_hash, trust_group "
                "FROM authz_agents WHERE agent_id = ?",
                [agent_id],
            ).fetchone()
        if row is None:
            return None
        return AgentRecord(
            agent_id=str(row[0]),
            display_name=str(row[1]),
            host_kind=str(row[2]),
            token_hash=str(row[3]),
            trust_group=str(row[4]),
        )

    def list_agents(self) -> list[AgentRecord]:
        """Return all registered agents ordered by ``agent_id``."""
        with self.rt.registry_lock, self.handles.registry.lock:
            rows = self.handles.registry._env.execute(
                "SELECT agent_id, display_name, host_kind, token_hash, trust_group "
                "FROM authz_agents ORDER BY agent_id"
            ).fetchall()
        return [
            AgentRecord(
                agent_id=str(r[0]),
                display_name=str(r[1]),
                host_kind=str(r[2]),
                token_hash=str(r[3]),
                trust_group=str(r[4]),
            )
            for r in rows
        ]

    # -- grants ------------------------------------------------------------------------------

    def grant(
        self,
        *,
        subject_kind: str,
        subject_id: str,
        scope_kind: str,
        scope_id: str,
        capability: str,
        granted_by: str = "user",
        ttl_seconds: int | None = None,
    ) -> GrantRecord:
        """Persist a new active grant in ``authz_grants``."""
        grant_id = f"GRT-{uuid.uuid4().hex[:12]}"
        now = datetime.now(UTC)
        expires = None if ttl_seconds is None else now + timedelta(seconds=ttl_seconds)
        with self.rt.registry_lock, self.handles.registry.lock:
            self.handles.registry._env.execute(
                """
                INSERT INTO authz_grants
                  (grant_id, subject_kind, subject_id, scope_kind, scope_id,
                   capability, granted_by, granted_at, expires_at, revoked_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                [
                    grant_id,
                    subject_kind,
                    subject_id,
                    scope_kind,
                    scope_id,
                    capability,
                    granted_by,
                    _naive(now),
                    None if expires is None else _naive(expires),
                ],
            )
            self.handles.registry._env.checkpoint()
        self.handles.events.publish("authz.resolved", scope_id, ids=(grant_id,))
        return GrantRecord(
            grant_id=grant_id,
            subject_kind=subject_kind,
            subject_id=subject_id,
            scope_kind=scope_kind,
            scope_id=scope_id,
            capability=capability,
            granted_by=granted_by,
            expires_at=expires,
            revoked_at=None,
        )

    def revoke_grant(self, grant_id: str) -> bool:
        """Revoke an existing grant by id."""
        now = _naive(datetime.now(UTC))
        with self.rt.registry_lock, self.handles.registry.lock:
            row = self.handles.registry._env.execute(
                "SELECT scope_id FROM authz_grants WHERE grant_id = ? AND revoked_at IS NULL",
                [grant_id],
            ).fetchone()
            if row is None:
                return False
            scope_id = str(row[0])
            self.handles.registry._env.execute(
                "UPDATE authz_grants SET revoked_at = ? WHERE grant_id = ?",
                [now, grant_id],
            )
            self.handles.registry._env.checkpoint()
        self.handles.events.publish("authz.grant_revoked", scope_id, ids=(grant_id,))
        return True

    def list_grants(self) -> list[dict[str, object]]:
        """List all persisted authorization grants (active and revoked)."""
        with self.rt.registry_lock, self.handles.registry.lock:
            rows = self.handles.registry._env.execute(
                "SELECT grant_id, subject_kind, subject_id, scope_kind, scope_id, capability, "
                "granted_by, revoked_at FROM authz_grants ORDER BY granted_at DESC"
            ).fetchall()
        return [
            {
                "grant_id": str(r[0]),
                "subject_kind": str(r[1]),
                "subject_id": str(r[2]),
                "scope_kind": str(r[3]),
                "scope_id": str(r[4]),
                "capability": str(r[5]),
                "granted_by": str(r[6]),
                "active": r[7] is None,
            }
            for r in rows
        ]

    def check_grant(
        self,
        agent_id: str,
        *,
        scope_kind: str,
        scope_id: str,
        capability: str,
    ) -> GrantRecord | None:
        """Return a matching active grant for ``agent_id`` or its ``trust_group``, else ``None``."""
        now = datetime.now(UTC)
        with self.rt.registry_lock, self.handles.registry.lock:
            agent_row = self.handles.registry._env.execute(
                "SELECT trust_group FROM authz_agents WHERE agent_id = ?",
                [agent_id],
            ).fetchone()
            trust_group = str(agent_row[0]) if agent_row is not None else DEFAULT_TRUST_GROUP
            rows = self.handles.registry._env.execute(
                """
                SELECT grant_id, subject_kind, subject_id, scope_kind, scope_id,
                       capability, granted_by, expires_at, revoked_at
                FROM authz_grants
                WHERE revoked_at IS NULL
                  AND scope_kind = ?
                  AND (scope_id = ? OR scope_id = '*')
                  AND (capability = ? OR capability = '*')
                  AND (
                    (subject_kind = 'agent' AND subject_id = ?)
                    OR (subject_kind = 'trust_group' AND subject_id = ?)
                  )
                ORDER BY granted_at DESC
                """,
                [scope_kind, scope_id, capability, agent_id, trust_group],
            ).fetchall()
        for r in rows:
            exp = _aware(r[7])
            if exp is not None and exp <= now:
                continue
            return GrantRecord(
                grant_id=str(r[0]),
                subject_kind=str(r[1]),
                subject_id=str(r[2]),
                scope_kind=str(r[3]),
                scope_id=str(r[4]),
                capability=str(r[5]),
                granted_by=str(r[6]),
                expires_at=exp,
                revoked_at=None,
            )
        return None

    # -- interactive approval queue ----------------------------------------------------------

    def request_approval(
        self,
        *,
        agent_id: str,
        kind: str,
        vault_id: str,
        payload: Mapping[str, object],
        base_hash: str | None = None,
        ttl_seconds: int = 900,
    ) -> PendingApproval:
        """Create a pending approval item for hosts without MCP Elicitation."""
        approval_id = f"APR-{uuid.uuid4().hex[:12]}"
        now = datetime.now(UTC)
        expires = now + timedelta(seconds=ttl_seconds)
        with self.rt.registry_lock, self.handles.registry.lock:
            self.handles.registry._env.execute(
                """
                INSERT INTO authz_pending_approvals
                  (approval_id, agent_id, kind, vault_id, payload_json, base_hash,
                   status, created_at, expires_at, resolved_at, resolved_by)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, NULL, NULL)
                """,
                [
                    approval_id,
                    agent_id,
                    kind,
                    vault_id,
                    json.dumps(dict(payload), sort_keys=True),
                    base_hash,
                    _naive(now),
                    _naive(expires),
                ],
            )
            self.handles.registry._env.checkpoint()
        self.handles.events.publish("authz.requested", vault_id, ids=(approval_id,))
        return PendingApproval(
            approval_id=approval_id,
            agent_id=agent_id,
            kind=kind,
            vault_id=vault_id,
            payload=dict(payload),
            status="pending",
            expires_at=expires,
            base_hash=base_hash,
        )

    def resolve_approval(
        self,
        approval_id: str,
        *,
        approved: bool,
        resolved_by: str = "user",
        share_with_hive: bool = False,
        grant_scope_kind: str | None = None,
        grant_scope_id: str | None = None,
        grant_capability: str | None = None,
        ttl_seconds: int | None = None,
    ) -> dict[str, object]:
        """Approve or deny a pending request; optionally mints a shared or per-agent grant."""
        now = datetime.now(UTC)
        with self.rt.registry_lock, self.handles.registry.lock:
            row = self.handles.registry._env.execute(
                "SELECT agent_id, kind, vault_id, payload_json, status, expires_at "
                "FROM authz_pending_approvals WHERE approval_id = ?",
                [approval_id],
            ).fetchone()
            if row is None:
                raise EngineError("CTX-AUTHZ-404")
            agent_id, kind, vault_id = str(row[0]), str(row[1]), str(row[2])
            payload = json.loads(str(row[3])) if row[3] else {}
            status = str(row[4])
            expires = _aware(row[5])
            if status != "pending":
                raise EngineError("CTX-AUTHZ-409")
            if expires is not None and expires <= now:
                self.handles.registry._env.execute(
                    "UPDATE authz_pending_approvals SET status = 'expired' WHERE approval_id = ?",
                    [approval_id],
                )
                raise EngineError("CTX-AUTHZ-410")
            new_status = "approved" if approved else "denied"
            self.handles.registry._env.execute(
                "UPDATE authz_pending_approvals "
                "SET status = ?, resolved_at = ?, resolved_by = ? WHERE approval_id = ?",
                [new_status, _naive(now), resolved_by, approval_id],
            )
            self.handles.registry._env.checkpoint()

        grant_rec: GrantRecord | None = None
        if approved:
            s_kind = grant_scope_kind or str(payload.get("scope_kind", "connector"))
            s_id = grant_scope_id or str(payload.get("scope_id", vault_id))
            cap = grant_capability or str(payload.get("capability", kind))
            if share_with_hive:
                agent = self.get_agent(agent_id)
                group = agent.trust_group if agent is not None else DEFAULT_TRUST_GROUP
                grant_rec = self.grant(
                    subject_kind="trust_group",
                    subject_id=group,
                    scope_kind=s_kind,
                    scope_id=s_id,
                    capability=cap,
                    granted_by=resolved_by,
                    ttl_seconds=ttl_seconds,
                )
            else:
                grant_rec = self.grant(
                    subject_kind="agent",
                    subject_id=agent_id,
                    scope_kind=s_kind,
                    scope_id=s_id,
                    capability=cap,
                    granted_by=resolved_by,
                    ttl_seconds=ttl_seconds,
                )
        else:
            self.handles.events.publish("authz.resolved", vault_id, ids=(approval_id,))

        return {
            "approval_id": approval_id,
            "status": new_status,
            "grant_id": None if grant_rec is None else grant_rec.grant_id,
            "shared": share_with_hive and approved,
        }

    def pending_approvals(self) -> list[PendingApproval]:
        """List currently pending, non-expired approvals."""
        now = datetime.now(UTC)
        with self.rt.registry_lock, self.handles.registry.lock:
            rows = self.handles.registry._env.execute(
                "SELECT approval_id, agent_id, kind, vault_id, payload_json, status, "
                "expires_at, base_hash FROM authz_pending_approvals "
                "WHERE status = 'pending' ORDER BY created_at ASC"
            ).fetchall()
        out: list[PendingApproval] = []
        for r in rows:
            exp = _aware(r[6]) or now
            if exp <= now:
                continue
            out.append(
                PendingApproval(
                    approval_id=str(r[0]),
                    agent_id=str(r[1]),
                    kind=str(r[2]),
                    vault_id=str(r[3]),
                    payload=json.loads(str(r[4])) if r[4] else {},
                    status=str(r[5]),
                    expires_at=exp,
                    base_hash=None if r[7] is None else str(r[7]),
                )
            )
        return out

    # -- atomic workspace profile switching --------------------------------------------------

    def activate_workspace(self, workspace_id: str) -> dict[str, object]:
        """Atomically switch the active Workspace Profile across all connected local agents."""
        with self.rt.registry_lock, self.handles.registry.lock:
            vault = self.handles.registry.get_vault(workspace_id)
            if vault is None or vault.vault_kind != "workspace" or vault.status != "active":
                raise EngineError("CTX-ENV-001")
            projects = [
                v.vault_id
                for v in self.handles.registry.list_vaults(vault_kind="project")
                if v.parent_ws_id == workspace_id and v.status == "active"
            ]
            self._active_workspace_id = workspace_id
        self.handles.events.publish(
            "workspace.activated",
            workspace_id,
            ids=(workspace_id, *projects),
            counts={"projects": len(projects)},
        )
        return {"workspace_id": workspace_id, "projects": projects}

    @property
    def active_workspace(self) -> str | None:
        """Currently active workspace id, or ``None`` if unset."""
        return self._active_workspace_id

    def workspace_allows_vault(self, vault_id: str) -> bool:
        """Return True iff ``vault_id`` is visible under the active workspace profile.

        Global ``brain`` is always visible; when a workspace is active, only that workspace and
        its bound child projects are visible (zero cross-workspace bleed).
        """
        if self._active_workspace_id is None or vault_id == "brain":
            return True
        if vault_id == self._active_workspace_id:
            return True
        with self.rt.registry_lock, self.handles.registry.lock:
            vault = self.handles.registry.get_vault(vault_id)
        if vault is None:
            return False
        if vault.vault_kind == "brain":
            return True
        if vault.vault_kind == "project":
            return vault.parent_ws_id == self._active_workspace_id
        return False
