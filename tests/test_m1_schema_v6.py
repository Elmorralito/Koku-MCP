from __future__ import annotations

from pathlib import Path

from koku.engine.registry import Registry
from koku.security.keys import generate_data_key
from koku.storage.environment import EnvironmentFile
from koku.storage.schema import CORE_TABLES, MEMORY_TABLES, ORCH_TABLES, SCHEMA_VERSION

DEAD_V1_TABLES = (
    "extraction_cache",
    "recheck_queue",
    "rules",
    "plans",
    "review_queue",
    "adjacency",
    "preserved",
    "blob_key",
    "query_log",
)


def test_schema_v6_drops_dead_v1_and_adds_m1_tables(tmp_path: Path) -> None:
    assert SCHEMA_VERSION == 6
    path = tmp_path / "brain.duckdb"
    env = EnvironmentFile.create(path, generate_data_key())
    try:
        tables = {
            str(row[0])
            for row in env.execute(
                "SELECT table_name FROM duckdb_tables() WHERE database_name = ?",
                [EnvironmentFile.ALIAS],
            ).fetchall()
        }
        for dead in DEAD_V1_TABLES:
            assert dead not in tables, f"dead v1 table {dead} should be dropped in v6"
        for expected in (*CORE_TABLES, *MEMORY_TABLES, *ORCH_TABLES):
            assert expected in tables, f"missing v6 table {expected}"

        pointer_cols = {
            str(row[0])
            for row in env.execute(
                "SELECT column_name FROM duckdb_columns() "
                "WHERE database_name = ? AND table_name = 'mem_pointers'",
                [EnvironmentFile.ALIAS],
            ).fetchall()
        }
        assert "detail" in pointer_cols
        assert "canonical_urn" in pointer_cols
    finally:
        env.close()


def test_registry_creates_m1_control_tables_and_records_token_economy(tmp_path: Path) -> None:
    reg = Registry(tmp_path / "registry.duckdb", generate_data_key())
    try:
        tables = reg.table_names()
        for expected in (
            "registry_vaults",
            "registry_project_roots",
            "authz_agents",
            "authz_grants",
            "authz_pending_approvals",
            "connector_registry",
            "metrics_token_economy",
        ):
            assert expected in tables

        reg.record_token_economy(
            day="2026-12-23",
            agent_id="claude-code",
            vault_id="brain",
            queries=1,
            hits=1,
            tokens_delivered=180,
            dedup_saved=90,
            cutoff_saved=40,
            est_source_avoided=1200,
        )
        reg.record_token_economy(
            day="2026-12-23",
            agent_id="claude-code",
            vault_id="brain",
            queries=1,
            hits=0,
            tokens_delivered=100,
            dedup_saved=50,
            cutoff_saved=10,
            est_source_avoided=300,
        )
    finally:
        reg.close()
