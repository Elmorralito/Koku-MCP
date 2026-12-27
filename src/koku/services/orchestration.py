"""Project orchestration DAG, multi-agent advisory leases, handoffs, and plan proposals (M3).

Operates per-vault under ``rt.vault_lock(vault_id)`` via ``handles.with_vault(...)`` without
DuckDB cross-connection ``ATTACH``. Supports same-workspace cross-project step dependencies
(``prj:<sibling_vault_id>:STP-...``) while rejecting cross-workspace edges (``CTX-ORCH-WS``)
and dependency cycles (``CTX-ORCH-CYCLE``).

Sensitivity handling: step handoff summaries and plan drafts are scrubbed by ``PolicyService``
before persistence. Events carry IDs and counts only, never user text.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from koku.engine.errors import EngineError
from koku.memory.store import MemoryStore
from koku.security import policy as security_policy
from koku.services.authz import AuthzService
from koku.services.base import Service
from koku.services.handles import EnvironmentHandles
from koku.services.policy import PolicyService
from koku.services.runtime import Runtime
from koku.storage.environment import EnvironmentFile

_VALID_EDGE_TYPES = frozenset({"depends_on", "blocks", "related_to"})
_VALID_OUTCOMES = frozenset({"done", "partial", "blocked"})
_CROSS_PROJECT_PREFIX = "prj:"


def _naive(dt: datetime) -> datetime:
    return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt


def _aware(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return None


def parse_step_ref(ref: str, default_vault: str) -> tuple[str, str]:
    """Split a step reference into ``(vault_id, step_id)``.

    Local refs look like ``STP-...``; cross-project refs look like ``prj:<vault_id>:STP-...``.
    """
    if ref.startswith(_CROSS_PROJECT_PREFIX):
        rest = ref.removeprefix(_CROSS_PROJECT_PREFIX)
        if ":" not in rest:
            raise EngineError("CTX-ORCH-REF")
        vault_id, step_id = rest.split(":", 1)
        if not vault_id or not step_id:
            raise EngineError("CTX-ORCH-REF")
        return vault_id, step_id
    return default_vault, ref


class OrchestrationService(Service):
    """DAG readiness, advisory leases, handoffs, and approval-gated plan proposals."""

    def __init__(
        self,
        rt: Runtime,
        handles: EnvironmentHandles,
        authz: AuthzService,
        policy: PolicyService,
    ) -> None:
        super().__init__(rt, handles)
        self._authz = authz
        self._policy = policy

    # -- workspace boundary helpers ----------------------------------------------------------

    def _ensure_same_workspace(self, src_vault: str, dst_vault: str) -> None:
        if src_vault == dst_vault:
            return
        with self.rt.registry_lock:
            src_rec = self.handles.registry.get_vault(src_vault)
            dst_rec = self.handles.registry.get_vault(dst_vault)
        if (
            src_rec is None
            or dst_rec is None
            or src_rec.status != "active"
            or dst_rec.status != "active"
            or not src_rec.parent_ws_id
            or src_rec.parent_ws_id != dst_rec.parent_ws_id
        ):
            raise EngineError("CTX-ORCH-WS")

    def _check_workspace_active(self, vault_id: str) -> None:
        if not self._authz.workspace_allows_vault(vault_id):
            raise EngineError("CTX-AUTHZ-WS")

    # -- CRUD for projects, stages, work items, steps ----------------------------------------

    def create_project(
        self,
        vault_id: str,
        *,
        name: str,
        goal: str,
        project_id: str | None = None,
    ) -> dict[str, object]:
        """Create an orchestration project row inside ``vault_id``."""
        self._check_workspace_active(vault_id)
        pid = project_id or f"PRJ-{uuid.uuid4().hex[:10]}"
        redactor = self._policy.redactor()
        safe_name = redactor.redact(name).text
        safe_goal = redactor.redact(goal).text
        now = _naive(datetime.now(UTC))

        def _write(env: EnvironmentFile) -> None:
            env.execute(
                "INSERT INTO orch_projects (id, name, goal, status, created_at, updated_at) "
                "VALUES (?, ?, ?, 'active', ?, ?)",
                [pid, safe_name, safe_goal, now, now],
            )
            env.checkpoint()

        with self.rt.vault_lock(vault_id):
            self.handles.with_vault(vault_id, _write)
        self.handles.events.publish("orch.project_created", vault_id, ids=(pid,))
        return {"id": pid, "name": safe_name, "goal": safe_goal, "status": "active"}

    def create_stage(
        self,
        vault_id: str,
        *,
        project_id: str,
        seq_order: int,
        name: str,
        exit_criteria: str = "",
        stage_id: str | None = None,
    ) -> dict[str, object]:
        """Create an ordered stage inside ``project_id``."""
        self._check_workspace_active(vault_id)
        sid = stage_id or f"STG-{uuid.uuid4().hex[:10]}"
        redactor = self._policy.redactor()
        safe_name = redactor.redact(name).text
        safe_exit = redactor.redact(exit_criteria).text
        now = _naive(datetime.now(UTC))

        def _write(env: EnvironmentFile) -> None:
            env.execute(
                "INSERT INTO orch_stages "
                "(id, project_id, seq_order, name, exit_criteria, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
                [sid, project_id, int(seq_order), safe_name, safe_exit, now, now],
            )
            env.checkpoint()

        with self.rt.vault_lock(vault_id):
            self.handles.with_vault(vault_id, _write)
        self.handles.events.publish("orch.stage_updated", vault_id, ids=(sid,))
        return {"id": sid, "project_id": project_id, "seq_order": seq_order, "name": safe_name}

    def create_work_item(
        self,
        vault_id: str,
        *,
        stage_id: str,
        title: str,
        description: str = "",
        kind: str = "task",
        priority: str = "P2",
        external_uri: str | None = None,
        sensitivity: str = "internal",
        work_item_id: str | None = None,
    ) -> dict[str, object]:
        """Create a work item inside ``stage_id``."""
        self._check_workspace_active(vault_id)
        wid = work_item_id or f"WRK-{uuid.uuid4().hex[:10]}"
        redactor = self._policy.redactor()
        safe_title = redactor.redact(title).text
        safe_desc = redactor.redact(description).text
        now = _naive(datetime.now(UTC))

        def _write(env: EnvironmentFile) -> None:
            env.execute(
                "INSERT INTO orch_work_items "
                "(id, stage_id, title, description, kind, priority, status, external_uri, "
                "sensitivity, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'backlog', ?, ?, ?, ?)",
                [
                    wid,
                    stage_id,
                    safe_title,
                    safe_desc,
                    kind,
                    priority,
                    external_uri,
                    sensitivity,
                    now,
                    now,
                ],
            )
            env.checkpoint()

        with self.rt.vault_lock(vault_id):
            self.handles.with_vault(vault_id, _write)
        return {"id": wid, "stage_id": stage_id, "title": safe_title, "status": "backlog"}

    def create_step(
        self,
        vault_id: str,
        *,
        work_item_id: str,
        seq_order: int,
        title: str,
        instructions: str = "",
        acceptance_criteria: str = "",
        preferred_agent: str | None = None,
        touched_paths: Sequence[str] = (),
        required_connectors: Sequence[str] = (),
        step_id: str | None = None,
    ) -> dict[str, object]:
        """Create an executable step under ``work_item_id``."""
        self._check_workspace_active(vault_id)
        sid = step_id or f"STP-{uuid.uuid4().hex[:10]}"
        redactor = self._policy.redactor()
        safe_title = redactor.redact(title).text
        safe_instr = redactor.redact(instructions).text
        safe_acc = redactor.redact(acceptance_criteria).text
        now = _naive(datetime.now(UTC))

        def _write(env: EnvironmentFile) -> None:
            env.execute(
                "INSERT INTO orch_steps "
                "(id, work_item_id, seq_order, title, instructions, acceptance_criteria, status, "
                "preferred_agent, touched_paths_json, required_connectors, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)",
                [
                    sid,
                    work_item_id,
                    int(seq_order),
                    safe_title,
                    safe_instr,
                    safe_acc,
                    preferred_agent,
                    json.dumps(list(touched_paths)),
                    json.dumps(list(required_connectors)),
                    now,
                    now,
                ],
            )
            env.checkpoint()

        with self.rt.vault_lock(vault_id):
            self.handles.with_vault(vault_id, _write)
        return {"id": sid, "work_item_id": work_item_id, "title": safe_title, "status": "pending"}

    # -- DAG edges & cycle / cross-workspace enforcement -------------------------------------

    def _load_dep_graph(self, vault_id: str) -> dict[tuple[str, str], set[tuple[str, str]]]:
        """Build directed ``depends_on`` adjacency across ``vault_id`` and workspace siblings."""
        with self.rt.registry_lock:
            me = self.handles.registry.get_vault(vault_id)
            if me is not None and me.parent_ws_id:
                vault_ids = [
                    v.vault_id
                    for v in self.handles.registry.list_vaults(vault_kind="project")
                    if v.parent_ws_id == me.parent_ws_id and v.status == "active"
                ]
            else:
                vault_ids = [vault_id]
        if vault_id not in vault_ids:
            vault_ids.append(vault_id)

        adj: dict[tuple[str, str], set[tuple[str, str]]] = {}
        for vid in vault_ids:
            with self.rt.vault_lock(vid):
                rows = self.handles.with_vault(
                    vid,
                    lambda env: env.execute(
                        "SELECT src_step_id, dst_step_id, edge_type FROM orch_step_edges "
                        "WHERE edge_type IN ('depends_on', 'blocks')"
                    ).fetchall(),
                )
            for raw_src, raw_dst, etype in rows:
                src_node = parse_step_ref(str(raw_src), vid)
                dst_node = parse_step_ref(str(raw_dst), vid)
                if etype == "depends_on":
                    adj.setdefault(src_node, set()).add(dst_node)
                elif etype == "blocks":
                    # A blocks B == B depends_on A
                    adj.setdefault(dst_node, set()).add(src_node)
        return adj

    @staticmethod
    def _creates_cycle(
        adj: Mapping[tuple[str, str], set[tuple[str, str]]],
        src: tuple[str, str],
        dst: tuple[str, str],
    ) -> bool:
        if src == dst:
            return True
        visited: set[tuple[str, str]] = set()
        stack = [dst]
        while stack:
            cur = stack.pop()
            if cur == src:
                return True
            if cur in visited:
                continue
            visited.add(cur)
            stack.extend(adj.get(cur, ()))
        return False

    def add_edge(
        self,
        vault_id: str,
        *,
        src_step_id: str,
        dst_step_id: str,
        edge_type: str = "depends_on",
    ) -> dict[str, object]:
        """Add a DAG edge, enforcing same-workspace boundaries and acyclicity."""
        self._check_workspace_active(vault_id)
        if edge_type not in _VALID_EDGE_TYPES:
            raise EngineError("CTX-ORCH-EDGE")
        src_v, src_s = parse_step_ref(src_step_id, vault_id)
        dst_v, dst_s = parse_step_ref(dst_step_id, vault_id)
        self._ensure_same_workspace(vault_id, src_v)
        self._ensure_same_workspace(vault_id, dst_v)

        if edge_type in ("depends_on", "blocks"):
            adj = self._load_dep_graph(vault_id)
            dep_src = (src_v, src_s) if edge_type == "depends_on" else (dst_v, dst_s)
            dep_dst = (dst_v, dst_s) if edge_type == "depends_on" else (src_v, src_s)
            if self._creates_cycle(adj, dep_src, dep_dst):
                raise EngineError("CTX-ORCH-CYCLE")

        now = _naive(datetime.now(UTC))

        def _write(env: EnvironmentFile) -> None:
            env.execute(
                "INSERT OR REPLACE INTO orch_step_edges "
                "(src_step_id, dst_step_id, edge_type, created_at) VALUES (?, ?, ?, ?)",
                [src_step_id, dst_step_id, edge_type, now],
            )
            env.checkpoint()

        with self.rt.vault_lock(vault_id):
            self.handles.with_vault(vault_id, _write)
        return {"src": src_step_id, "dst": dst_step_id, "edge_type": edge_type}

    # -- Topological readiness & board status ------------------------------------------------

    def _step_status(self, vault_id: str, step_id: str) -> str | None:
        with self.rt.vault_lock(vault_id):
            row = self.handles.with_vault(
                vault_id,
                lambda env: env.execute(
                    "SELECT status FROM orch_steps WHERE id = ?", [step_id]
                ).fetchone(),
            )
        return None if row is None else str(row[0])

    def board(
        self,
        vault_id: str,
        *,
        view: str = "next_steps",
        limit: int = 5,
        agent_id: str = "default",
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Compute topological ready frontier or full stage progress rollup for ``vault_id``."""
        self._check_workspace_active(vault_id)
        stamp = now or datetime.now(UTC)
        self.expire_leases(vault_id, now=stamp)

        with self.rt.vault_lock(vault_id):
            snapshot = self.handles.with_vault(vault_id, _read_board_snapshot)

        steps = snapshot.steps
        edges = snapshot.edges
        leases = snapshot.leases
        stages = snapshot.stages

        local_status = {str(s["id"]): str(s["status"]) for s in steps}
        # Map each local step_id to the set of prerequisite refs that must be 'done'.
        prereqs: dict[str, list[str]] = {str(s["id"]): [] for s in steps}
        for src, dst, etype in edges:
            if etype == "depends_on" and src in prereqs:
                prereqs[src].append(dst)
            elif etype == "blocks" and dst in prereqs:
                prereqs[dst].append(src)

        external_status_cache: dict[tuple[str, str], str | None] = {}

        def _is_done(ref: str) -> bool:
            target_v, target_s = parse_step_ref(ref, vault_id)
            if target_v == vault_id:
                return local_status.get(target_s) == "done"
            key = (target_v, target_s)
            if key not in external_status_cache:
                external_status_cache[key] = self._step_status(target_v, target_s)
            return external_status_cache[key] == "done"

        ready_steps: list[dict[str, object]] = []
        blocked_summary: list[dict[str, object]] = []
        for step in steps:
            sid = str(step["id"])
            status = str(step["status"])
            if status == "done":
                continue
            unmet = [ref for ref in prereqs.get(sid, ()) if not _is_done(ref)]
            lease = leases.get(sid)
            if unmet:
                blocked_summary.append(
                    {"step_id": sid, "title": step["title"], "waiting_on": unmet}
                )
                continue
            if lease is not None and lease["agent_id"] != agent_id:
                blocked_summary.append(
                    {
                        "step_id": sid,
                        "title": step["title"],
                        "waiting_on": [f"lease:{lease['agent_id']}"],
                    }
                )
                continue
            if status in ("pending", "in_progress"):
                ready_steps.append(step)

        pending_count = len(self._authz.pending_approvals())
        result: dict[str, object] = {
            "vault_id": vault_id,
            "view": view,
            "caller": {"agent_id": agent_id, "pending_approvals": pending_count},
            "ready_steps": ready_steps[: max(1, int(limit))],
            "blocked_summary": blocked_summary,
            "active_leases": list(leases.values()),
        }
        if view == "status":
            result["stages"] = stages
        return result

    # -- Multi-agent advisory leases & handoffs ----------------------------------------------

    def claim_step(
        self,
        vault_id: str,
        *,
        step_id: str,
        agent_id: str,
        session_id: str = "",
        ttl_minutes: int = 30,
        lock_paths: Sequence[str] = (),
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Claim an exclusive step lease (``HIVE-ORCH-010`` on conflict) + advisory warnings."""
        self._check_workspace_active(vault_id)
        stamp = now or datetime.now(UTC)
        self.expire_leases(vault_id, now=stamp)
        expires = stamp + timedelta(minutes=max(1, int(ttl_minutes)))
        wanted_paths = list(dict.fromkeys(str(p) for p in lock_paths if str(p)))

        def _claim(env: EnvironmentFile) -> dict[str, object]:
            step_row = env.execute(
                "SELECT status FROM orch_steps WHERE id = ?", [step_id]
            ).fetchone()
            if step_row is None:
                raise EngineError("CTX-ORCH-404")
            existing = env.execute(
                "SELECT agent_id, expires_at FROM orch_leases WHERE step_id = ?", [step_id]
            ).fetchone()
            if existing is not None and str(existing[0]) != agent_id:
                raise EngineError("HIVE-ORCH-010")

            # Compute advisory overlapping path warnings from other active leases (Audit R7).
            other_rows = env.execute(
                "SELECT step_id, agent_id, locked_paths_json, expires_at FROM orch_leases "
                "WHERE step_id <> ?",
                [step_id],
            ).fetchall()
            warnings: list[dict[str, object]] = []
            wanted_set = set(wanted_paths)
            for other_step, other_agent, raw_paths, other_exp in other_rows:
                other_paths = set(json.loads(str(raw_paths)) if raw_paths else [])
                overlap = sorted(wanted_set & other_paths)
                if overlap:
                    exp_dt = _aware(other_exp)
                    warnings.append(
                        {
                            "step_id": str(other_step),
                            "agent_id": str(other_agent),
                            "paths": overlap,
                            "expires_at": exp_dt.isoformat() if exp_dt else None,
                        }
                    )

            env.execute(
                "INSERT OR REPLACE INTO orch_leases "
                "(step_id, agent_id, session_id, locked_paths_json, claimed_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    step_id,
                    agent_id,
                    session_id,
                    json.dumps(wanted_paths),
                    _naive(stamp),
                    _naive(expires),
                ],
            )
            env.execute(
                "UPDATE orch_steps SET status = 'in_progress', updated_at = ? WHERE id = ?",
                [_naive(stamp), step_id],
            )
            env.checkpoint()
            return {
                "status": "claimed",
                "step_id": step_id,
                "agent_id": agent_id,
                "expires_at": expires.isoformat(),
                "locked_paths": wanted_paths,
                "advisory_warnings": warnings,
            }

        with self.rt.vault_lock(vault_id):
            out = self.handles.with_vault(vault_id, _claim)
        self.handles.events.publish("orch.step_claimed", vault_id, ids=(step_id,))
        return out

    def release_step(self, vault_id: str, *, step_id: str, agent_id: str) -> dict[str, object]:
        """Release a lease owned by ``agent_id`` (``HIVE-ORCH-010`` if held by another agent)."""
        self._check_workspace_active(vault_id)
        now = _naive(datetime.now(UTC))

        def _release(env: EnvironmentFile) -> dict[str, object]:
            row = env.execute(
                "SELECT agent_id FROM orch_leases WHERE step_id = ?", [step_id]
            ).fetchone()
            if row is not None and str(row[0]) != agent_id:
                raise EngineError("HIVE-ORCH-010")
            env.execute("DELETE FROM orch_leases WHERE step_id = ?", [step_id])
            env.execute(
                "UPDATE orch_steps SET status = 'pending', updated_at = ? "
                "WHERE id = ? AND status = 'in_progress'",
                [now, step_id],
            )
            env.checkpoint()
            return {"status": "released", "step_id": step_id, "agent_id": agent_id}

        with self.rt.vault_lock(vault_id):
            return self.handles.with_vault(vault_id, _release)

    def active_file_leases(
        self,
        vault_id: str,
        *,
        anchor: str = "",
        now: datetime | None = None,
    ) -> list[dict[str, object]]:
        """Return active advisory file leases matching ``anchor`` (used by ``brain_context``)."""
        self._check_workspace_active(vault_id)
        stamp = now or datetime.now(UTC)
        self.expire_leases(vault_id, now=stamp)

        def _read(env: EnvironmentFile) -> list[dict[str, object]]:
            rows = env.execute(
                "SELECT step_id, agent_id, locked_paths_json, expires_at FROM orch_leases "
                "ORDER BY claimed_at ASC"
            ).fetchall()
            out: list[dict[str, object]] = []
            for sid, aid, raw_paths, exp in rows:
                paths = [str(p) for p in (json.loads(str(raw_paths)) if raw_paths else [])]
                if anchor and not any(anchor in p or p in anchor for p in paths):
                    continue
                exp_dt = _aware(exp)
                out.append(
                    {
                        "step_id": str(sid),
                        "agent_id": str(aid),
                        "locked_paths": paths,
                        "expires_at": exp_dt.isoformat() if exp_dt else None,
                    }
                )
            return out

        with self.rt.vault_lock(vault_id):
            return self.handles.with_vault(vault_id, _read)

    def update_step(
        self,
        vault_id: str,
        *,
        step_id: str,
        agent_id: str,
        outcome: str,
        summary: str,
        evidence_refs: Sequence[str] = (),
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Record a redacted handoff note, update step/work-item/stage status, release lease."""
        self._check_workspace_active(vault_id)
        if outcome not in _VALID_OUTCOMES:
            raise EngineError("CTX-ORCH-OUTCOME")
        stamp = _naive(now or datetime.now(UTC))
        safe_summary = self._policy.redactor().redact(summary).text
        handoff_id = f"HND-{uuid.uuid4().hex[:10]}"
        new_status = (
            "done" if outcome == "done" else ("blocked" if outcome == "blocked" else "in_progress")
        )

        def _update(env: EnvironmentFile) -> dict[str, object]:
            row = env.execute(
                "SELECT work_item_id FROM orch_steps WHERE id = ?", [step_id]
            ).fetchone()
            if row is None:
                raise EngineError("CTX-ORCH-404")
            work_item_id = str(row[0])
            env.execute(
                "INSERT INTO orch_handoffs "
                "(id, step_id, agent_id, outcome, summary, evidence_refs_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    handoff_id,
                    step_id,
                    agent_id,
                    outcome,
                    safe_summary,
                    json.dumps(list(evidence_refs)),
                    stamp,
                ],
            )
            env.execute(
                "UPDATE orch_steps SET status = ?, updated_at = ? WHERE id = ?",
                [new_status, stamp, step_id],
            )
            if outcome in ("done", "blocked"):
                env.execute("DELETE FROM orch_leases WHERE step_id = ?", [step_id])
            _rollup_work_item_and_stage(env, work_item_id, stamp)
            env.checkpoint()
            return {
                "handoff_id": handoff_id,
                "step_id": step_id,
                "status": new_status,
                "outcome": outcome,
            }

        with self.rt.vault_lock(vault_id):
            out = self.handles.with_vault(vault_id, _update)
        self.handles.events.publish("orch.handoff_recorded", vault_id, ids=(handoff_id, step_id))
        self.handles.events.publish("orch.step_updated", vault_id, ids=(step_id,))
        return out

    def expire_leases(self, vault_id: str, *, now: datetime | None = None) -> int:
        """Expire TTL-elapsed leases and return affected ``in_progress`` steps to ``pending``."""
        stamp = _naive(now or datetime.now(UTC))

        def _expire(env: EnvironmentFile) -> list[str]:
            rows = env.execute(
                "SELECT step_id FROM orch_leases WHERE expires_at <= ?", [stamp]
            ).fetchall()
            expired = [str(r[0]) for r in rows]
            if not expired:
                return []
            env.execute("DELETE FROM orch_leases WHERE expires_at <= ?", [stamp])
            for sid in expired:
                env.execute(
                    "UPDATE orch_steps SET status = 'pending', updated_at = ? "
                    "WHERE id = ? AND status = 'in_progress'",
                    [stamp, sid],
                )
            env.checkpoint()
            return expired

        with self.rt.vault_lock(vault_id):
            expired_ids = self.handles.with_vault(vault_id, _expire)
        if expired_ids:
            self.handles.events.publish(
                "orch.lease_expired",
                vault_id,
                ids=tuple(expired_ids),
                counts={"expired": len(expired_ids)},
            )
        return len(expired_ids)

    # -- Cold-start plan proposal & 1-click approval materialization (Audit R4) --------------

    def propose_plan(
        self,
        vault_id: str,
        *,
        agent_id: str,
        plan_draft: Mapping[str, object],
    ) -> dict[str, object]:
        """Validate a draft Stage/WorkItem/Step DAG and queue it for user approval."""
        self._check_workspace_active(vault_id)
        project_name = str(plan_draft.get("project_name", "")).strip()
        stages_raw = plan_draft.get("stages", [])
        edges_raw = plan_draft.get("edges", [])
        if not project_name or not isinstance(stages_raw, list) or not stages_raw:
            raise EngineError("CTX-ORCH-PLAN")

        # Validate draft edges are acyclic before queuing approval.
        draft_adj: dict[tuple[str, str], set[tuple[str, str]]] = {}
        if isinstance(edges_raw, list):
            for edge in edges_raw:
                if not isinstance(edge, Mapping):
                    raise EngineError("CTX-ORCH-PLAN")
                src = (vault_id, str(edge.get("src", "")))
                dst = (vault_id, str(edge.get("dst", "")))
                if not src[1] or not dst[1]:
                    raise EngineError("CTX-ORCH-PLAN")
                if self._creates_cycle(draft_adj, src, dst):
                    raise EngineError("CTX-ORCH-CYCLE")
                draft_adj.setdefault(src, set()).add(dst)

        approval = self._authz.request_approval(
            agent_id=agent_id,
            kind="orch_plan",
            vault_id=vault_id,
            payload={"plan_draft": dict(plan_draft)},
        )
        self.handles.events.publish("orch.plan_proposed", vault_id, ids=(approval.approval_id,))
        return {
            "status": "approval_required",
            "approval_id": approval.approval_id,
            "stages": len(stages_raw),
        }

    def act(
        self,
        vault_id: str,
        *,
        agent_id: str,
        params: Mapping[str, object],
    ) -> dict[str, object]:
        """Dispatch one orchestration action (claim, release, update, propose_plan)."""
        action = str(params.get("action") or "")
        step_id = str(params.get("step_id") or "")
        if action == "claim":
            raw_paths = params.get("lock_paths", [])
            lock_paths = [str(p) for p in raw_paths] if isinstance(raw_paths, list) else []
            raw_ttl = params.get("ttl_minutes", 30)
            ttl = raw_ttl if isinstance(raw_ttl, int) and not isinstance(raw_ttl, bool) else 30
            return self.claim_step(
                vault_id,
                step_id=step_id,
                agent_id=agent_id,
                ttl_minutes=ttl,
                lock_paths=lock_paths,
            )
        if action == "release":
            return self.release_step(vault_id, step_id=step_id, agent_id=agent_id)
        if action == "update":
            raw_ev = params.get("evidence_refs", [])
            ev_refs = [str(e) for e in raw_ev] if isinstance(raw_ev, list) else []
            return self.update_step(
                vault_id,
                step_id=step_id,
                agent_id=agent_id,
                outcome=str(params.get("outcome") or ""),
                summary=str(params.get("summary") or ""),
                evidence_refs=ev_refs,
            )
        if action == "propose_plan":
            draft = params.get("plan_draft")
            if not isinstance(draft, Mapping):
                raise EngineError("CTX-ORCH-PLAN")
            return self.propose_plan(vault_id, agent_id=agent_id, plan_draft=draft)
        raise EngineError("CTX-ORCH-ACTION")

    def approve_plan(
        self,
        vault_id: str,
        *,
        approval_id: str,
        resolved_by: str = "user",
    ) -> dict[str, object]:
        """Approve a queued plan draft and materialize its Project/Stages/WorkItems/Steps/Edges."""
        pending = [
            p
            for p in self._authz.pending_approvals()
            if p.approval_id == approval_id and p.vault_id == vault_id and p.kind == "orch_plan"
        ]
        if not pending:
            raise EngineError("CTX-AUTHZ-404")
        draft_raw = pending[0].payload.get("plan_draft")
        if not isinstance(draft_raw, Mapping):
            raise EngineError("CTX-ORCH-PLAN")

        self._authz.resolve_approval(
            approval_id,
            approved=True,
            resolved_by=resolved_by,
            grant_scope_kind="project",
            grant_scope_id=vault_id,
            grant_capability="orch_write",
        )
        proj = self.create_project(
            vault_id,
            name=str(draft_raw.get("project_name", "Untitled")),
            goal=str(draft_raw.get("goal", "")),
        )
        proj_id = str(proj["id"])
        stage_ids, step_ids, step_key_to_id = self._materialize_stages(
            vault_id, proj_id, draft_raw.get("stages", [])
        )
        edges_created = self._materialize_edges(
            vault_id, draft_raw.get("edges", []), step_key_to_id
        )
        return {
            "status": "materialized",
            "project_id": proj_id,
            "stages": len(stage_ids),
            "steps": len(step_ids),
            "edges": edges_created,
            "step_map": step_key_to_id,
        }

    # -- Intelligent Workspace Cockpit & Graph Explorer read models (M4) ---------------------

    def list_workspaces(self) -> dict[str, object]:
        """List registered workspace vaults and the active workspace id."""
        with self.rt.registry_lock:
            ws = [
                {"vault_id": v.vault_id, "name": v.name, "status": v.status}
                for v in self.handles.registry.list_vaults(vault_kind="workspace")
            ]
        return {"workspaces": ws, "active_workspace": self._authz.active_workspace}

    def list_projects(self) -> dict[str, object]:
        """List active project vaults visible under the active workspace profile."""
        with self.rt.registry_lock:
            all_prj = self.handles.registry.list_vaults(vault_kind="project")
        visible = [
            {"vault_id": v.vault_id, "name": v.name, "parent_ws_id": v.parent_ws_id}
            for v in all_prj
            if v.status == "active" and self._authz.workspace_allows_vault(v.vault_id)
        ]
        return {"projects": visible, "active_workspace": self._authz.active_workspace}

    def workspace_cross_deps(self, workspace_id: str) -> list[dict[str, object]]:
        """List same-workspace cross-project step dependencies."""
        with self.rt.registry_lock:
            projects = [
                v.vault_id
                for v in self.handles.registry.list_vaults(vault_kind="project")
                if v.parent_ws_id == workspace_id and v.status == "active"
            ]
        deps: list[dict[str, object]] = []
        for pid in projects:
            with self.rt.vault_lock(pid):
                rows = self.handles.with_vault(
                    pid,
                    lambda env: env.execute(
                        "SELECT src_step_id, dst_step_id, edge_type FROM orch_step_edges "
                        "WHERE dst_step_id LIKE 'prj:%'"
                    ).fetchall(),
                )
            for src, dst, etype in rows:
                target_v, target_s = parse_step_ref(str(dst), pid)
                deps.append(
                    {
                        "src_project": pid,
                        "src_step": str(src),
                        "dst_project": target_v,
                        "dst_step": target_s,
                        "edge_type": str(etype),
                    }
                )
        return deps

    def workspace_cockpit(self, workspace_id: str) -> dict[str, object]:
        """Multi-repo Intelligent Workspace Cockpit summary for ``workspace_id``."""
        with self.rt.registry_lock:
            ws = self.handles.registry.get_vault(workspace_id)
            if ws is None or ws.vault_kind != "workspace":
                raise EngineError("CTX-ENV-001")
            children = [
                v
                for v in self.handles.registry.list_vaults(vault_kind="project")
                if v.parent_ws_id == workspace_id and v.status == "active"
            ]
        project_cards: list[dict[str, object]] = []
        for child in children:
            board = self.board(child.vault_id, view="status", limit=3)
            project_cards.append(
                {
                    "vault_id": child.vault_id,
                    "name": child.name,
                    "ready_count": len(board["ready_steps"]),  # type: ignore[arg-type]
                    "blocked_count": len(board["blocked_summary"]),  # type: ignore[arg-type]
                    "active_leases": board["active_leases"],
                    "stages": board.get("stages", []),
                }
            )
        with self.rt.vault_lock(workspace_id):
            cards = self.handles.with_vault(
                workspace_id, lambda env: MemoryStore(env).context_cards()
            )
        return {
            "workspace_id": workspace_id,
            "name": ws.name,
            "active": self._authz.active_workspace == workspace_id,
            "projects": project_cards,
            "cross_deps": self.workspace_cross_deps(workspace_id),
            "context_cards": cards,
        }

    def graph_view(self, view: str, project_id: str) -> dict[str, object]:
        """Unified Graph Explorer nodes/edges across project DAG, second brain, and overrides."""
        if not project_id or not self._authz.workspace_allows_vault(project_id):
            return {"view": view, "nodes": [], "edges": []}

        def _collect(env: EnvironmentFile) -> dict[str, object]:
            nodes: list[dict[str, object]] = []
            edges: list[dict[str, object]] = []
            if view in ("project_dag", "combined"):
                for sid, title, st in env.execute(
                    "SELECT id, title, status FROM orch_steps ORDER BY id"
                ).fetchall():
                    nodes.append(
                        {"id": str(sid), "label": str(title), "kind": "step", "status": str(st)}
                    )
                for s, d, t in env.execute(
                    "SELECT src_step_id, dst_step_id, edge_type FROM orch_step_edges"
                ).fetchall():
                    edges.append({"src": str(s), "dst": str(d), "type": str(t)})
            if view in ("second_brain", "combined", "overrides"):
                store = MemoryStore(env)
                for ptr in store.pointers():
                    shown = security_policy.shows_text(ptr.sensitivity)
                    nodes.append(
                        {
                            "id": ptr.id,
                            "label": ptr.text if shown else "[withheld]",
                            "kind": ptr.kind,
                            "trust": round(ptr.trust, 2),
                        }
                    )
                for lid, target, rel in store.cross_refs():
                    if view == "overrides" and rel != "overrides":
                        continue
                    edges.append({"src": lid, "dst": target, "type": rel})
            return {"view": view, "project_id": project_id, "nodes": nodes, "edges": edges}

        with self.rt.vault_lock(project_id):
            return self.handles.with_vault(project_id, _collect)

    def _materialize_stages(
        self, vault_id: str, proj_id: str, stages_raw: object
    ) -> tuple[list[str], list[str], dict[str, str]]:
        stage_ids: list[str] = []
        step_ids: list[str] = []
        step_key_to_id: dict[str, str] = {}
        if not isinstance(stages_raw, list):
            return stage_ids, step_ids, step_key_to_id
        for idx, stg in enumerate(stages_raw, start=1):
            if not isinstance(stg, Mapping):
                continue
            s_rec = self.create_stage(
                vault_id,
                project_id=proj_id,
                seq_order=int(stg.get("seq_order", idx)),
                name=str(stg.get("name", f"Stage {idx}")),
                exit_criteria=str(stg.get("exit_criteria", "")),
            )
            stage_id = str(s_rec["id"])
            stage_ids.append(stage_id)
            self._materialize_work_items(
                vault_id, stage_id, stg.get("work_items", []), step_ids, step_key_to_id
            )
        return stage_ids, step_ids, step_key_to_id

    def _materialize_work_items(
        self,
        vault_id: str,
        stage_id: str,
        items_raw: object,
        step_ids: list[str],
        step_key_to_id: dict[str, str],
    ) -> None:
        if not isinstance(items_raw, list):
            return
        for wi in items_raw:
            if not isinstance(wi, Mapping):
                continue
            w_rec = self.create_work_item(
                vault_id,
                stage_id=stage_id,
                title=str(wi.get("title", "Task")),
                description=str(wi.get("description", "")),
                kind=str(wi.get("kind", "task")),
                priority=str(wi.get("priority", "P2")),
            )
            wi_id = str(w_rec["id"])
            steps_raw = wi.get("steps", [])
            if not isinstance(steps_raw, list):
                continue
            for s_idx, step in enumerate(steps_raw, start=1):
                if not isinstance(step, Mapping):
                    continue
                st_rec = self.create_step(
                    vault_id,
                    work_item_id=wi_id,
                    seq_order=int(step.get("seq_order", s_idx)),
                    title=str(step.get("title", f"Step {s_idx}")),
                    instructions=str(step.get("instructions", "")),
                    acceptance_criteria=str(step.get("acceptance_criteria", "")),
                )
                real_sid = str(st_rec["id"])
                step_ids.append(real_sid)
                alias_key = str(step.get("key") or step.get("id") or "")
                if alias_key:
                    step_key_to_id[alias_key] = real_sid

    def _materialize_edges(
        self, vault_id: str, edges_raw: object, step_key_to_id: Mapping[str, str]
    ) -> int:
        if not isinstance(edges_raw, list):
            return 0
        edges_created = 0
        for edge in edges_raw:
            if not isinstance(edge, Mapping):
                continue
            raw_src = str(edge.get("src", ""))
            raw_dst = str(edge.get("dst", ""))
            src = step_key_to_id.get(raw_src, raw_src)
            dst = step_key_to_id.get(raw_dst, raw_dst)
            etype = str(edge.get("edge_type", "depends_on"))
            self.add_edge(vault_id, src_step_id=src, dst_step_id=dst, edge_type=etype)
            edges_created += 1
        return edges_created


@dataclass(frozen=True, slots=True)
class _BoardSnapshot:
    steps: list[dict[str, object]]
    edges: list[tuple[str, str, str]]
    leases: dict[str, dict[str, object]]
    stages: list[dict[str, object]]


def _read_board_snapshot(env: EnvironmentFile) -> _BoardSnapshot:
    step_rows = env.execute(
        "SELECT s.id, s.work_item_id, s.seq_order, s.title, s.status, s.preferred_agent, "
        "w.stage_id, w.title, w.priority "
        "FROM orch_steps s JOIN orch_work_items w ON w.id = s.work_item_id "
        "JOIN orch_stages st ON st.id = w.stage_id "
        "ORDER BY st.seq_order ASC, s.seq_order ASC, s.id ASC"
    ).fetchall()
    steps: list[dict[str, object]] = [
        {
            "id": str(r[0]),
            "work_item_id": str(r[1]),
            "seq_order": int(r[2]),
            "title": str(r[3]),
            "status": str(r[4]),
            "preferred_agent": None if r[5] is None else str(r[5]),
            "stage_id": str(r[6]),
            "work_item_title": str(r[7]),
            "priority": str(r[8]),
        }
        for r in step_rows
    ]
    edge_rows = env.execute(
        "SELECT src_step_id, dst_step_id, edge_type FROM orch_step_edges"
    ).fetchall()
    edges = [(str(r[0]), str(r[1]), str(r[2])) for r in edge_rows]
    lease_rows = env.execute(
        "SELECT step_id, agent_id, session_id, locked_paths_json, expires_at FROM orch_leases"
    ).fetchall()
    leases: dict[str, dict[str, object]] = {}
    for sid, aid, sess, raw_paths, exp in lease_rows:
        exp_dt = _aware(exp)
        leases[str(sid)] = {
            "step_id": str(sid),
            "agent_id": str(aid),
            "session_id": str(sess),
            "locked_paths": json.loads(str(raw_paths)) if raw_paths else [],
            "expires_at": exp_dt.isoformat() if exp_dt else None,
        }
    stage_rows = env.execute(
        "SELECT id, project_id, seq_order, name, status FROM orch_stages ORDER BY seq_order ASC"
    ).fetchall()
    stages: list[dict[str, object]] = [
        {
            "id": str(r[0]),
            "project_id": str(r[1]),
            "seq_order": int(r[2]),
            "name": str(r[3]),
            "status": str(r[4]),
        }
        for r in stage_rows
    ]
    return _BoardSnapshot(steps=steps, edges=edges, leases=leases, stages=stages)


def _rollup_work_item_and_stage(env: EnvironmentFile, work_item_id: str, stamp: datetime) -> None:
    step_statuses = [
        str(r[0])
        for r in env.execute(
            "SELECT status FROM orch_steps WHERE work_item_id = ?", [work_item_id]
        ).fetchall()
    ]
    if step_statuses and all(st == "done" for st in step_statuses):
        wi_status = "done"
    elif any(st in ("in_progress", "done") for st in step_statuses):
        wi_status = "in_progress"
    elif any(st == "blocked" for st in step_statuses):
        wi_status = "blocked"
    else:
        wi_status = "backlog"
    env.execute(
        "UPDATE orch_work_items SET status = ?, updated_at = ? WHERE id = ?",
        [wi_status, stamp, work_item_id],
    )
    row = env.execute(
        "SELECT stage_id FROM orch_work_items WHERE id = ?", [work_item_id]
    ).fetchone()
    if row is None:
        return
    stage_id = str(row[0])
    wi_statuses = [
        str(r[0])
        for r in env.execute(
            "SELECT status FROM orch_work_items WHERE stage_id = ?", [stage_id]
        ).fetchall()
    ]
    if wi_statuses and all(st == "done" for st in wi_statuses):
        st_status = "done"
    elif any(st in ("in_progress", "done") for st in wi_statuses):
        st_status = "active"
    else:
        st_status = "pending"
    env.execute(
        "UPDATE orch_stages SET status = ?, updated_at = ? WHERE id = ?",
        [st_status, stamp, stage_id],
    )
