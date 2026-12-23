"""Isolated project orchestration DAG: stages, work items, step frontiers, leases, handoffs.

Operates on Schema v6 ``orch_*`` tables inside a project's encrypted DuckDB vault.
Sensitivity handling: step titles, instructions, and handoff summaries may hold redacted
project context and are never logged.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from koku.storage.environment import EnvironmentFile

Outcome = Literal["done", "partial", "blocked"]


def _naive_utc(ts: datetime | None = None) -> datetime:
    now = datetime.now(tz=UTC) if ts is None else ts
    return now.astimezone(UTC).replace(tzinfo=None)


def _new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(6)}"


class OrchestrationError(RuntimeError):
    """Raised on orchestration state/lease conflicts with a stable error code."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class ReadyStep:
    """One step on the ready DAG frontier."""

    step_id: str
    work_item_id: str
    stage_id: str
    seq_order: int
    title: str
    instructions: str
    preferred_agent: str | None


@dataclass(frozen=True, slots=True)
class ActiveLease:
    """An active, non-expired agent step lease."""

    step_id: str
    agent_id: str
    session_id: str
    locked_paths: tuple[str, ...]
    expires_at: str


class OrchestrationService:
    """Stateless service managing project DAGs, TTL leases, and cross-agent handoffs."""

    # -- creation ----------------------------------------------------------------------------

    def create_project(
        self, env: EnvironmentFile, name: str, goal: str, *, now: datetime | None = None
    ) -> str:
        """Create an orchestration project and return its ``PRJ-`` ID."""
        pid = _new_id("PRJ")
        ts = _naive_utc(now)
        with env.transaction():
            env.execute(
                "INSERT INTO orch_projects (id, name, goal, status, created_at, updated_at) "
                "VALUES (?, ?, ?, 'active', ?, ?)",
                [pid, name, goal, ts, ts],
            )
        return pid

    def create_stage(
        self,
        env: EnvironmentFile,
        project_id: str,
        name: str,
        seq_order: int,
        *,
        exit_criteria: str = "",
        status: str = "pending",
        now: datetime | None = None,
    ) -> str:
        """Create a stage inside ``project_id`` and return its ``STG-`` ID."""
        sid = _new_id("STG")
        ts = _naive_utc(now)
        with env.transaction():
            env.execute(
                "INSERT INTO orch_stages "
                "(id, project_id, seq_order, name, exit_criteria, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [sid, project_id, seq_order, name, exit_criteria, status, ts, ts],
            )
        return sid

    def create_work_item(
        self,
        env: EnvironmentFile,
        stage_id: str,
        title: str,
        *,
        description: str = "",
        kind: str = "task",
        priority: str = "P2",
        status: str = "ready",
        external_uri: str | None = None,
        sensitivity: str = "internal",
        now: datetime | None = None,
    ) -> str:
        """Create a work item inside ``stage_id`` and return its ``WRK-`` ID."""
        wid = _new_id("WRK")
        ts = _naive_utc(now)
        with env.transaction():
            env.execute(
                "INSERT INTO orch_work_items "
                "(id, stage_id, title, description, kind, priority, status, external_uri, "
                "sensitivity, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    wid,
                    stage_id,
                    title,
                    description,
                    kind,
                    priority,
                    status,
                    external_uri,
                    sensitivity,
                    ts,
                    ts,
                ],
            )
        return wid

    def create_step(
        self,
        env: EnvironmentFile,
        work_item_id: str,
        title: str,
        seq_order: int,
        *,
        instructions: str = "",
        acceptance_criteria: str = "",
        preferred_agent: str | None = None,
        touched_paths: Sequence[str] = (),
        required_connectors: Sequence[str] = (),
        depends_on: Sequence[str] = (),
        now: datetime | None = None,
    ) -> str:
        """Create a step and optional ``depends_on`` prerequisite edges."""
        stp_id = _new_id("STP")
        ts = _naive_utc(now)
        with env.transaction():
            env.execute(
                "INSERT INTO orch_steps "
                "(id, work_item_id, seq_order, title, instructions, acceptance_criteria, status, "
                "preferred_agent, touched_paths_json, required_connectors, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)",
                [
                    stp_id,
                    work_item_id,
                    seq_order,
                    title,
                    instructions,
                    acceptance_criteria,
                    preferred_agent,
                    json.dumps(list(touched_paths)),
                    json.dumps(list(required_connectors)),
                    ts,
                    ts,
                ],
            )
            for prereq in depends_on:
                env.execute(
                    "INSERT INTO orch_step_edges (src_step_id, dst_step_id, edge_type, created_at) "
                    "VALUES (?, ?, 'depends_on', ?)",
                    [stp_id, prereq, ts],
                )
        return stp_id

    # -- frontier & leases -------------------------------------------------------------------

    def _expire_stale_leases(self, env: EnvironmentFile, ts: datetime) -> None:
        expired = [
            str(row[0])
            for row in env.execute(
                "SELECT step_id FROM orch_leases WHERE expires_at <= ?", [ts]
            ).fetchall()
        ]
        if not expired:
            return
        for step_id in expired:
            env.execute("DELETE FROM orch_leases WHERE step_id = ?", [step_id])
            env.execute(
                "UPDATE orch_steps SET status = 'pending', updated_at = ? "
                "WHERE id = ? AND status = 'claimed'",
                [ts, step_id],
            )

    def active_leases(
        self, env: EnvironmentFile, *, now: datetime | None = None
    ) -> list[ActiveLease]:
        """Return currently active (non-expired) leases."""
        ts = _naive_utc(now)
        rows = env.execute(
            "SELECT step_id, agent_id, session_id, locked_paths_json, expires_at "
            "FROM orch_leases WHERE expires_at > ? ORDER BY expires_at",
            [ts],
        ).fetchall()
        return [
            ActiveLease(
                step_id=str(r[0]),
                agent_id=str(r[1]),
                session_id=str(r[2]),
                locked_paths=tuple(str(p) for p in json.loads(str(r[3] or "[]"))),
                expires_at=str(r[4]),
            )
            for r in rows
        ]

    def next_steps(
        self,
        env: EnvironmentFile,
        *,
        project_id: str = "",
        limit: int = 5,
        now: datetime | None = None,
    ) -> list[ReadyStep]:
        """Compute the ready DAG frontier: pending steps with all prerequisites done/skipped."""
        ts = _naive_utc(now)
        with env.transaction():
            self._expire_stale_leases(env, ts)

        sql = """
            SELECT s.id, s.work_item_id, w.stage_id, s.seq_order, s.title, s.instructions,
                   s.preferred_agent
            FROM orch_steps s
            JOIN orch_work_items w ON s.work_item_id = w.id
            JOIN orch_stages g ON w.stage_id = g.id
            WHERE s.status = 'pending'
              AND NOT EXISTS (
                  SELECT 1 FROM orch_leases l
                  WHERE l.step_id = s.id AND l.expires_at > ?
              )
              AND NOT EXISTS (
                  SELECT 1
                  FROM orch_step_edges e
                  JOIN orch_steps dep ON dep.id = e.dst_step_id
                  WHERE e.src_step_id = s.id
                    AND e.edge_type = 'depends_on'
                    AND dep.status NOT IN ('done', 'skipped')
              )
        """
        params: list[object] = [ts]
        if project_id:
            sql += " AND g.project_id = ?"
            params.append(project_id)
        sql += " ORDER BY g.seq_order, s.seq_order, s.id LIMIT ?"
        params.append(max(1, limit))

        rows = env.execute(sql, params).fetchall()
        return [
            ReadyStep(
                step_id=str(r[0]),
                work_item_id=str(r[1]),
                stage_id=str(r[2]),
                seq_order=int(str(r[3])),
                title=str(r[4]),
                instructions=str(r[5]),
                preferred_agent=None if r[6] is None else str(r[6]),
            )
            for r in rows
        ]

    def claim_step(
        self,
        env: EnvironmentFile,
        step_id: str,
        agent_id: str,
        session_id: str,
        *,
        ttl_minutes: int = 30,
        lock_paths: Sequence[str] = (),
        now: datetime | None = None,
    ) -> ActiveLease:
        """Claim a step with a TTL lease, refusing active lease or path conflicts."""
        ts = _naive_utc(now)
        expires = ts + timedelta(minutes=max(1, ttl_minutes))
        norm_paths = sorted({p.replace("\\", "/").strip() for p in lock_paths if p.strip()})

        with env.transaction():
            self._expire_stale_leases(env, ts)
            row = env.execute("SELECT status FROM orch_steps WHERE id = ?", [step_id]).fetchone()
            if row is None:
                raise OrchestrationError("HIVE-ORCH-004", f"unknown step {step_id}")
            status = str(row[0])
            if status in ("done", "skipped"):
                raise OrchestrationError("HIVE-ORCH-011", f"step {step_id} is already {status}")

            existing = env.execute(
                "SELECT agent_id, expires_at FROM orch_leases WHERE step_id = ? AND expires_at > ?",
                [step_id, ts],
            ).fetchone()
            if existing is not None and str(existing[0]) != agent_id:
                raise OrchestrationError(
                    "HIVE-ORCH-010",
                    f"step {step_id} is leased by {existing[0]} until {existing[1]}",
                )

            if norm_paths:
                for lease in self.active_leases(env, now=now):
                    if lease.step_id == step_id or lease.agent_id == agent_id:
                        continue
                    overlap = set(norm_paths) & set(lease.locked_paths)
                    if overlap:
                        raise OrchestrationError(
                            "HIVE-ORCH-010",
                            f"path conflict with {lease.agent_id} on {sorted(overlap)[0]}",
                        )

            env.execute("DELETE FROM orch_leases WHERE step_id = ?", [step_id])
            env.execute(
                "INSERT INTO orch_leases "
                "(step_id, agent_id, session_id, locked_paths_json, claimed_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [step_id, agent_id, session_id, json.dumps(norm_paths), ts, expires],
            )
            env.execute(
                "UPDATE orch_steps SET status = 'claimed', updated_at = ? WHERE id = ?",
                [ts, step_id],
            )

        return ActiveLease(
            step_id=step_id,
            agent_id=agent_id,
            session_id=session_id,
            locked_paths=tuple(norm_paths),
            expires_at=expires.isoformat(),
        )

    def release_step(
        self,
        env: EnvironmentFile,
        step_id: str,
        agent_id: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Release ``agent_id``'s lease on ``step_id`` and return it to ``pending``."""
        ts = _naive_utc(now)
        with env.transaction():
            row = env.execute(
                "SELECT agent_id FROM orch_leases WHERE step_id = ?", [step_id]
            ).fetchone()
            if row is None:
                return False
            if str(row[0]) != agent_id:
                raise OrchestrationError("HIVE-ORCH-010", f"cannot release lease held by {row[0]}")
            env.execute("DELETE FROM orch_leases WHERE step_id = ?", [step_id])
            env.execute(
                "UPDATE orch_steps SET status = 'pending', updated_at = ? "
                "WHERE id = ? AND status = 'claimed'",
                [ts, step_id],
            )
        return True

    def complete_step(
        self,
        env: EnvironmentFile,
        step_id: str,
        agent_id: str,
        *,
        outcome: Outcome,
        summary: str,
        evidence_refs: Sequence[str] = (),
        now: datetime | None = None,
    ) -> str:
        """Record a handoff and transition ``step_id`` based on ``outcome``."""
        ts = _naive_utc(now)
        handoff_id = _new_id("HND")
        next_status = {"done": "done", "partial": "pending", "blocked": "blocked"}[outcome]

        with env.transaction():
            row = env.execute("SELECT id FROM orch_steps WHERE id = ?", [step_id]).fetchone()
            if row is None:
                raise OrchestrationError("HIVE-ORCH-004", f"unknown step {step_id}")
            env.execute(
                "INSERT INTO orch_handoffs "
                "(id, step_id, agent_id, outcome, summary, evidence_refs_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    handoff_id,
                    step_id,
                    agent_id,
                    outcome,
                    summary,
                    json.dumps(list(evidence_refs)),
                    ts,
                ],
            )
            env.execute("DELETE FROM orch_leases WHERE step_id = ?", [step_id])
            env.execute(
                "UPDATE orch_steps SET status = ?, updated_at = ? WHERE id = ?",
                [next_status, ts, step_id],
            )
        return handoff_id

    def board(
        self,
        env: EnvironmentFile,
        *,
        project_id: str = "",
        limit: int = 5,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Return a compact orchestration board snapshot."""
        ready = self.next_steps(env, project_id=project_id, limit=limit, now=now)
        leases = self.active_leases(env, now=now)
        stage_rows = (
            env.execute(
                "SELECT id, name, status FROM orch_stages WHERE project_id = ? ORDER BY seq_order",
                [project_id],
            ).fetchall()
            if project_id
            else env.execute(
                "SELECT id, name, status FROM orch_stages ORDER BY seq_order"
            ).fetchall()
        )
        return {
            "stages": [
                {"id": str(r[0]), "name": str(r[1]), "status": str(r[2])} for r in stage_rows
            ],
            "ready_steps": [
                {
                    "step_id": s.step_id,
                    "work_item_id": s.work_item_id,
                    "stage_id": s.stage_id,
                    "seq_order": s.seq_order,
                    "title": s.title,
                    "preferred_agent": s.preferred_agent,
                }
                for s in ready
            ],
            "active_leases": [
                {
                    "step_id": lease.step_id,
                    "agent_id": lease.agent_id,
                    "locked_paths": list(lease.locked_paths),
                    "expires_at": lease.expires_at,
                }
                for lease in leases
            ],
        }
