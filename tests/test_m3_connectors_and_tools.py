from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from koku.connectors.cli_adapters import CliAdapterError, fetch_github_issues, fetch_gitlab_issues
from koku.connectors.sync import ExternalSnapshot, sync_external_items
from koku.contracts.tools_v2 import (
    PROMPT_TAX_CAP_TOKENS,
    PROMPTS_V2,
    RESOURCES_V2,
    TOOLS_V2,
    estimate_prompt_tax_tokens,
)
from koku.security.keys import generate_data_key
from koku.services.orchestration import OrchestrationService
from koku.storage.environment import EnvironmentFile

T0 = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


def test_sync_external_items_redacts_echo_suppresses_and_preserves_local_stage(
    tmp_path: Path,
) -> None:
    env = EnvironmentFile.create(tmp_path / "prj.duckdb", generate_data_key())
    orch = OrchestrationService()
    try:
        pid = orch.create_project(env, "Koku", "Sync", now=T0)
        stg = orch.create_stage(env, pid, "Active Stage", 1, now=T0)
        wid = orch.create_work_item(
            env, stg, "Old title", external_uri="github://org/repo#42", now=T0
        )

        snap = ExternalSnapshot(
            external_uid="gh_node:I_123",
            display_uri="github://org/repo#42",
            provider="github",
            kind="issue",
            title="Fix token leak SECRET_KEY",
            body="Found SECRET_KEY in logs",
            status="open",
            etag="etag-1",
            updated_at_iso="2026-12-23T12:00:00Z",
        )
        first = sync_external_items(
            env,
            connector_id="github-cli",
            items=[snap],
            redact=lambda s: s.replace("SECRET_KEY", "[REDACTED]"),
            now=T0,
        )
        assert (first.created, first.updated, first.unchanged) == (1, 0, 0)

        # Identical snapshot is echo-suppressed
        second = sync_external_items(
            env,
            connector_id="github-cli",
            items=[snap],
            redact=lambda s: s.replace("SECRET_KEY", "[REDACTED]"),
            now=T0,
        )
        assert (second.created, second.updated, second.unchanged) == (0, 0, 1)

        # Local stage_id is preserved while title was updated & redacted
        row = env.execute(
            "SELECT stage_id, title FROM orch_work_items WHERE id = ?", [wid]
        ).fetchone()
        assert row == (stg, "Fix token leak [REDACTED]")
    finally:
        env.close()


def test_tier3_cli_adapters_parse_gh_and_glab_json(tmp_path: Path) -> None:
    def fake_run(argv: Sequence[str], cwd: Path) -> tuple[int, str, str]:
        assert cwd == tmp_path
        if argv[0] == "gh":
            return (
                0,
                json.dumps(
                    [
                        {
                            "id": "I_kwDO1",
                            "number": 7,
                            "title": "Add sync",
                            "body": "Details",
                            "state": "OPEN",
                            "updatedAt": "2026-12-23T10:00:00Z",
                        }
                    ]
                ),
                "",
            )
        return (
            0,
            json.dumps(
                [
                    {
                        "id": 99,
                        "iid": 12,
                        "title": "GL issue",
                        "description": "Body",
                        "state": "opened",
                        "updated_at": "2026-12-23T11:00:00Z",
                    }
                ]
            ),
            "",
        )

    gh_items = fetch_github_issues("Elmorralito/Koku-MCP", cwd=tmp_path, run=fake_run)
    assert len(gh_items) == 1
    assert gh_items[0].external_uid == "gh_node:I_kwDO1"
    assert gh_items[0].display_uri == "github://Elmorralito/Koku-MCP#7"

    gl_items = fetch_gitlab_issues("group/proj", cwd=tmp_path, run=fake_run)
    assert len(gl_items) == 1
    assert gl_items[0].external_uid == "gl_id:99"
    assert gl_items[0].display_uri == "gitlab://group/proj#12"

    with pytest.raises(CliAdapterError, match="invalid repository target"):
        fetch_github_issues("--all", cwd=tmp_path, run=fake_run)


def test_consolidated_tools_v2_within_prompt_tax_budget() -> None:
    assert len(TOOLS_V2) == 7
    assert len(RESOURCES_V2) == 2
    assert len(PROMPTS_V2) == 2
    assert estimate_prompt_tax_tokens() <= PROMPT_TAX_CAP_TOKENS
