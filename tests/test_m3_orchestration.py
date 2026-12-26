from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from koku.security.keys import generate_data_key
from koku.services.orchestration import OrchestrationError, OrchestrationService
from koku.storage.environment import EnvironmentFile

T0 = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


def test_dag_frontier_leases_and_cross_agent_handoff(tmp_path: Path) -> None:
    env = EnvironmentFile.create(tmp_path / "prj.duckdb", generate_data_key())
    orch = OrchestrationService()
    try:
        pid = orch.create_project(env, "Koku", "Hive mind", now=T0)
        stg = orch.create_stage(env, pid, "M3", 1, status="active", now=T0)
        wrk = orch.create_work_item(env, stg, "Build DAG", now=T0)
        s1 = orch.create_step(env, wrk, "Implement schema", 1, touched_paths=["a.py"], now=T0)
        s2 = orch.create_step(
            env, wrk, "Wire UI", 2, depends_on=[s1], touched_paths=["b.py"], now=T0
        )

        # Only s1 is ready before completion
        frontier = orch.next_steps(env, project_id=pid, now=T0)
        assert [s.step_id for s in frontier] == [s1]

        # Claude claims s1 with path lock
        lease = orch.claim_step(
            env, s1, "claude-code", "sess-1", ttl_minutes=15, lock_paths=["src/a.py"], now=T0
        )
        assert lease.agent_id == "claude-code"

        # Cursor cannot claim s1 while lease is active
        with pytest.raises(OrchestrationError, match="HIVE-ORCH-010"):
            orch.claim_step(env, s1, "cursor", "sess-2", now=T0 + timedelta(minutes=5))

        # Cursor also blocked on overlapping file path on s2
        with pytest.raises(OrchestrationError, match="HIVE-ORCH-010"):
            orch.claim_step(
                env, s2, "cursor", "sess-2", lock_paths=["src/a.py"], now=T0 + timedelta(minutes=5)
            )

        # Claude completes s1 -> s2 becomes ready for Cursor!
        hnd = orch.complete_step(
            env, s1, "claude-code", outcome="done", summary="Schema done", now=T0
        )
        assert hnd.startswith("HND-")

        frontier2 = orch.next_steps(env, project_id=pid, now=T0 + timedelta(minutes=6))
        assert [s.step_id for s in frontier2] == [s2]

        board = orch.board(env, project_id=pid, now=T0 + timedelta(minutes=6))
        assert board["active_leases"] == []
        assert len(board["ready_steps"]) == 1  # type: ignore[arg-type]
    finally:
        env.close()


def test_lease_expiry_and_release(tmp_path: Path) -> None:
    env = EnvironmentFile.create(tmp_path / "prj.duckdb", generate_data_key())
    orch = OrchestrationService()
    try:
        pid = orch.create_project(env, "Koku", "TTL test", now=T0)
        stg = orch.create_stage(env, pid, "M3", 1, now=T0)
        wrk = orch.create_work_item(env, stg, "Task", now=T0)
        s1 = orch.create_step(env, wrk, "Step 1", 1, now=T0)

        orch.claim_step(env, s1, "claude-code", "sess-1", ttl_minutes=10, now=T0)
        # Releasing by another agent fails
        with pytest.raises(OrchestrationError, match="HIVE-ORCH-010"):
            orch.release_step(env, s1, "cursor", now=T0 + timedelta(minutes=1))

        # After TTL expires, next_steps auto-reclaims and returns s1 to frontier
        ready = orch.next_steps(env, project_id=pid, now=T0 + timedelta(minutes=11))
        assert [s.step_id for s in ready] == [s1]
    finally:
        env.close()
