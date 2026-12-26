"""Offline M3 verification: orchestration DAG, leases, 3-tier connectors, and 7-tool MCP."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from koku.connectors.cli_adapters import GhCliConnector, GlabCliConnector, validate_readonly_argv
from koku.connectors.mcp_bridge import DEFAULT_CONNECTOR_TEMPLATES, McpBridgeConnector
from koku.contracts.providers import Locality
from koku.engine.errors import EngineError
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.resolvers.adapter import RemoteError
from koku.security.keys import generate_data_key
from koku.shim.consolidated import (
    CORE_PROMPT_NAMES,
    CORE_TOOL_NAMES,
    build_consolidated_server,
)
from koku.shim.http_transport import LoopbackMCPServer
from koku.storage.environment import EnvironmentFile
from koku.vector.embed import HashingEmbedder


def _register_project_vaults(
    eng: Engine, tmp_path: Path, specs: Sequence[tuple[str, str, str | None]]
) -> None:
    vaults_dir = tmp_path / "data" / "vaults"
    vaults_dir.mkdir(parents=True, exist_ok=True)
    for vid, kind, parent in specs:
        rel = f"vaults/{vid}.duckdb"
        dkey = generate_data_key()
        env = EnvironmentFile.create(tmp_path / "data" / rel, dkey)
        env.close()
        eng.services.handles.registry.register_vault(
            vault_id=vid,
            vault_kind=kind,
            name=vid,
            file_name=rel,
            data_key=dkey,
            parent_ws_id=parent,
        )


# -- 1. Diamond DAG, cross-project same-workspace edges, cross-workspace & cycle rejection ---


def test_orchestration_diamond_dag_cross_project_and_cycle_guards(tmp_path: Path) -> None:
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    try:
        _register_project_vaults(
            eng,
            tmp_path,
            (
                ("ws-acme", "workspace", None),
                ("ws-other", "workspace", None),
                ("prj-api", "project", "ws-acme"),
                ("prj-fe", "project", "ws-acme"),
                ("prj-isolated", "project", "ws-other"),
            ),
        )
        orch = eng.services.orchestration

        # Build diamond DAG inside prj-api: A <- B, A <- C, (B & C) <- D
        p_api = orch.create_project("prj-api", name="API", goal="Ship v2 API")
        s_api = orch.create_stage("prj-api", project_id=str(p_api["id"]), seq_order=1, name="Build")
        w_api = orch.create_work_item("prj-api", stage_id=str(s_api["id"]), title="Core API")
        wid = str(w_api["id"])
        orch.create_step("prj-api", work_item_id=wid, seq_order=1, title="A", step_id="STP-A")
        orch.create_step("prj-api", work_item_id=wid, seq_order=2, title="B", step_id="STP-B")
        orch.create_step("prj-api", work_item_id=wid, seq_order=3, title="C", step_id="STP-C")
        orch.create_step("prj-api", work_item_id=wid, seq_order=4, title="D", step_id="STP-D")
        orch.add_edge("prj-api", src_step_id="STP-B", dst_step_id="STP-A")
        orch.add_edge("prj-api", src_step_id="STP-C", dst_step_id="STP-A")
        orch.add_edge("prj-api", src_step_id="STP-D", dst_step_id="STP-B")
        orch.add_edge("prj-api", src_step_id="STP-D", dst_step_id="STP-C")

        # Cycle rejection (self-loop and transitive back-edge A -> D)
        with pytest.raises(EngineError) as exc_self:
            orch.add_edge("prj-api", src_step_id="STP-A", dst_step_id="STP-A")
        assert exc_self.value.code == "CTX-ORCH-CYCLE"
        with pytest.raises(EngineError) as exc_cycle:
            orch.add_edge("prj-api", src_step_id="STP-A", dst_step_id="STP-D")
        assert exc_cycle.value.code == "CTX-ORCH-CYCLE"

        # Same-workspace cross-project edge prj-fe:STP-UI depends_on prj:prj-api:STP-D
        p_fe = orch.create_project("prj-fe", name="Frontend", goal="Ship UI")
        s_fe = orch.create_stage("prj-fe", project_id=str(p_fe["id"]), seq_order=1, name="UI")
        w_fe = orch.create_work_item("prj-fe", stage_id=str(s_fe["id"]), title="Client")
        orch.create_step(
            "prj-fe", work_item_id=str(w_fe["id"]), seq_order=1, title="Wire UI", step_id="STP-UI"
        )
        orch.add_edge("prj-fe", src_step_id="STP-UI", dst_step_id="prj:prj-api:STP-D")

        # Cross-workspace edge is hard-rejected (CTX-ORCH-WS)
        with pytest.raises(EngineError) as exc_ws:
            orch.add_edge("prj-fe", src_step_id="STP-UI", dst_step_id="prj:prj-isolated:STP-X")
        assert exc_ws.value.code == "CTX-ORCH-WS"

        # Step-by-step topological frontier progression
        b0 = orch.board("prj-api", view="next_steps")
        assert [s["id"] for s in b0["ready_steps"]] == ["STP-A"]  # type: ignore[attr-defined]
        assert orch.board("prj-fe")["ready_steps"] == []

        orch.update_step(
            "prj-api", step_id="STP-A", agent_id="claude", outcome="done", summary="A ok"
        )
        b1 = orch.board("prj-api")
        assert [s["id"] for s in b1["ready_steps"]] == ["STP-B", "STP-C"]  # type: ignore[attr-defined]

        orch.update_step(
            "prj-api", step_id="STP-B", agent_id="cursor", outcome="done", summary="B ok"
        )
        b2 = orch.board("prj-api")
        assert [s["id"] for s in b2["ready_steps"]] == ["STP-C"]  # type: ignore[attr-defined]

        orch.update_step(
            "prj-api", step_id="STP-C", agent_id="claude", outcome="done", summary="C ok"
        )
        b3 = orch.board("prj-api")
        assert [s["id"] for s in b3["ready_steps"]] == ["STP-D"]  # type: ignore[attr-defined]

        orch.update_step(
            "prj-api", step_id="STP-D", agent_id="claude", outcome="done", summary="D ok"
        )
        b_status = orch.board("prj-api", view="status")
        assert b_status["ready_steps"] == []
        assert b_status["stages"][0]["status"] == "done"  # type: ignore[index]

        # Completing prj-api:STP-D automatically unblocks prj-fe:STP-UI across vaults!
        b_fe = orch.board("prj-fe")
        assert [s["id"] for s in b_fe["ready_steps"]] == ["STP-UI"]  # type: ignore[attr-defined]
    finally:
        eng.close()


# -- 2. Multi-agent lease conflict, advisory warnings, TTL expiry & plan approval ------------


def test_orchestration_leases_advisory_warnings_expiry_and_propose_plan(tmp_path: Path) -> None:
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    try:
        _register_project_vaults(
            eng, tmp_path, (("ws-main", "workspace", None), ("prj-a", "project", "ws-main"))
        )
        orch = eng.services.orchestration

        # Cyclic draft rejected before queuing approval
        with pytest.raises(EngineError) as exc_plan_cycle:
            orch.propose_plan(
                "prj-a",
                agent_id="claude",
                plan_draft={
                    "project_name": "Bad Plan",
                    "stages": [{"name": "S1", "work_items": []}],
                    "edges": [{"src": "s1", "dst": "s2"}, {"src": "s2", "dst": "s1"}],
                },
            )
        assert exc_plan_cycle.value.code == "CTX-ORCH-CYCLE"

        # Valid cold-start plan draft -> approval -> materialize
        proposal = orch.propose_plan(
            "prj-a",
            agent_id="claude",
            plan_draft={
                "project_name": "Payments Refactor",
                "goal": "Zero-downtime rollout",
                "stages": [
                    {
                        "name": "Implementation",
                        "work_items": [
                            {
                                "title": "Auth middleware",
                                "steps": [
                                    {"key": "s1", "title": "Add token check"},
                                    {"key": "s2", "title": "Update tests"},
                                ],
                            }
                        ],
                    }
                ],
                "edges": [{"src": "s2", "dst": "s1"}],
            },
        )
        assert proposal["status"] == "approval_required"
        mat = orch.approve_plan("prj-a", approval_id=str(proposal["approval_id"]))
        assert mat["status"] == "materialized"
        assert mat["steps"] == 2
        assert mat["edges"] == 1
        step_map = mat["step_map"]
        assert isinstance(step_map, dict)
        s1, s2 = str(step_map["s1"]), str(step_map["s2"])

        t0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
        c1 = orch.claim_step(
            "prj-a",
            step_id=s1,
            agent_id="claude",
            session_id="sess-1",
            ttl_minutes=15,
            lock_paths=["src/auth.py"],
            now=t0,
        )
        assert c1["status"] == "claimed"

        # Another agent cannot steal active step lease
        with pytest.raises(EngineError) as exc_conflict:
            orch.claim_step("prj-a", step_id=s1, agent_id="cursor", now=t0 + timedelta(minutes=5))
        assert exc_conflict.value.code == "HIVE-ORCH-010"

        # Overlapping file path on another step emits advisory warning without hard-locking
        c2 = orch.claim_step(
            "prj-a",
            step_id=s2,
            agent_id="cursor",
            ttl_minutes=15,
            lock_paths=["src/auth.py"],
            now=t0 + timedelta(minutes=5),
        )
        assert len(c2["advisory_warnings"]) == 1  # type: ignore[arg-type]
        leases_for_file = orch.active_file_leases(
            "prj-a", anchor="src/auth.py", now=t0 + timedelta(minutes=6)
        )
        assert {entry["agent_id"] for entry in leases_for_file} == {"claude", "cursor"}

        # TTL expiry releases orphaned steps so another agent can claim cleanly
        expired = orch.expire_leases("prj-a", now=t0 + timedelta(minutes=25))
        assert expired == 2
        c3 = orch.claim_step("prj-a", step_id=s1, agent_id="cursor", now=t0 + timedelta(minutes=26))
        assert c3["status"] == "claimed"
        assert c3["agent_id"] == "cursor"
    finally:
        eng.close()


# -- 3. Tier 1 MCP Bridge, Tier 2 sync_ingest (R2), and Tier 3 CLI adapters ------------------


def test_three_tier_connectors_redaction_echo_suppression_and_field_sot(tmp_path: Path) -> None:
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    try:
        _register_project_vaults(
            eng, tmp_path, (("ws-1", "workspace", None), ("prj-sync", "project", "ws-1"))
        )
        orch = eng.services.orchestration
        sync = eng.services.connector_sync
        authz = eng.services.authz
        plugins = eng.services.plugins

        proj = orch.create_project("prj-sync", name="SyncProj", goal="Track issues")
        s1 = orch.create_stage("prj-sync", project_id=str(proj["id"]), seq_order=1, name="Intake")
        s2 = orch.create_stage("prj-sync", project_id=str(proj["id"]), seq_order=2, name="Active")

        # --- Tier 2: Host-mediated sync_ingest (redaction + echo suppression + field-level SoT)
        raw_item = {
            "external_uid": "jira_id:10492",
            "display_uri": "jira://ENG-12",
            "kind": "ticket",
            "title": "Fix key ghp_abcdefghijklmnopqrstuvwxyz1234567890",
            "body": "Ask alice@example.com for details",
            "status": "open",
            "etag": '"v1"',
            "updated_at": "2026-06-01T10:00:00Z",
        }
        r1 = sync.sync_ingest(
            "prj-sync",
            agent_id="claude",
            provider="jira",
            items=[raw_item],
            stage_id=str(s1["id"]),
        )
        assert r1["created"] == 1
        assert r1["skipped_echo"] == 0

        # Identical re-ingest is suppressed via content_hash
        r2 = sync.sync_ingest("prj-sync", agent_id="claude", provider="jira", items=[raw_item])
        assert r2["skipped_echo"] == 1
        assert r2["created"] == 0
        assert r2["updated"] == 0

        # User moves work item to Stage 2 + Priority P0 locally; then remote renames URI + updates!
        def _tweak_local(env: EnvironmentFile) -> None:
            env.execute(
                "UPDATE orch_work_items SET stage_id = ?, priority = 'P0' WHERE external_uri = ?",
                [str(s2["id"]), "jira_id:10492"],
            )

        eng.services.handles.with_vault("prj-sync", _tweak_local)

        renamed_item = {
            **raw_item,
            "display_uri": "jira://PLATFORM-99",
            "title": "Renamed ticket",
            "status": "in_progress",
            "etag": '"v2"',
        }
        r3 = sync.sync_ingest("prj-sync", agent_id="claude", provider="jira", items=[renamed_item])
        assert r3["updated"] == 1
        assert r3["created"] == 0

        def _inspect(env: EnvironmentFile) -> tuple[object, object]:
            wi = env.execute(
                "SELECT stage_id, priority, title, status, description FROM orch_work_items "
                "WHERE external_uri = 'jira_id:10492'"
            ).fetchall()
            ref = env.execute(
                "SELECT display_uri, title_redacted, summary_redacted FROM orch_external_refs "
                "WHERE external_uid = 'jira_id:10492'"
            ).fetchall()
            return wi, ref

        wi_rows, ref_rows = eng.services.handles.with_vault("prj-sync", _inspect)
        assert len(wi_rows) == 1  # type: ignore[arg-type]  # No duplicate after rename!
        assert wi_rows[0][0] == str(s2["id"])  # type: ignore[index]  # Local stage preserved!
        assert wi_rows[0][1] == "P0"  # type: ignore[index]  # Local priority preserved!
        assert wi_rows[0][2] == "Renamed ticket"  # type: ignore[index]  # Remote title updated!
        assert wi_rows[0][3] == "in_progress"  # type: ignore[index]  # Remote status updated!
        assert "alice@example.com" not in str(ref_rows[0][2])  # type: ignore[index]
        assert "ghp_abcdefghijklmnopqrstuvwxyz1234567890" not in str(ref_rows[0][1])  # type: ignore[index]

        # --- Tier 1: Fake HTTP MCP bridge + NOT_CONNECTORS stdio check
        assert {"github", "jira", "linear", "confluence", "slack"} <= set(
            DEFAULT_CONNECTOR_TEMPLATES
        )
        with pytest.raises(RemoteError) as exc_nc:
            McpBridgeConnector(
                provider_id="bad_stdio",
                provider_name="bad",
                transport="stdio",
                command=("ollama", "serve"),
            )
        assert exc_nc.value.code == "CTX-SEC-062"

        def _fake_mcp_dispatch(
            _agent: str, method: str, params: Mapping[str, object]
        ) -> Mapping[str, object]:
            assert method == "tools/call"
            return {
                "items": [
                    {
                        "external_uid": "lin_id:LIN-77",
                        "display_uri": "linear://ENG-77",
                        "kind": "issue",
                        "title": "Linear sync item",
                        "body": "Body text",
                        "status": "open",
                        "etag": '"e7"',
                    }
                ]
            }

        http_srv = LoopbackMCPServer(
            authenticator=lambda tok: "bridge" if tok == "bridge-tok" else None,
            dispatcher=_fake_mcp_dispatch,
        )
        http_srv.start()
        try:
            http_bridge = McpBridgeConnector(
                provider_id="mcp_linear_http",
                provider_name="linear",
                transport="http",
                endpoint=http_srv.url,
                locality=Locality.LOCAL_LOOPBACK,
                bearer_token="bridge-tok",
            )
            plugins.register_connector(http_bridge, enabled=True, tier=1)
            authz.grant(
                subject_kind="trust_group",
                subject_id="trusted_local",
                scope_kind="connector",
                scope_id="mcp_linear_http",
                capability="read",
            )
            t1_http = sync.sync_connector(
                "prj-sync",
                agent_id="claude",
                provider_id="mcp_linear_http",
                query={"team": "ENG"},
            )
            assert t1_http["created"] == 1
            assert t1_http["synced_uids"] == ["lin_id:LIN-77"]
        finally:
            http_srv.close()

        bridge = McpBridgeConnector(
            provider_id="mcp_linear",
            provider_name="linear",
            transport="stdio",
            command=("npx", "linear-mcp"),
            locality=Locality.LOCAL_SUBPROCESS,
            tool_caller=lambda _tool, _args: _fake_mcp_dispatch("bridge", "tools/call", {}),
        )
        plugins.register_connector(bridge, enabled=True, tier=1)
        authz.grant(
            subject_kind="trust_group",
            subject_id="trusted_local",
            scope_kind="connector",
            scope_id="mcp_linear",
            capability="read",
        )
        t1_res = sync.sync_connector(
            "prj-sync",
            agent_id="claude",
            provider_id="mcp_linear",
            query={"team": "ENG"},
        )
        assert t1_res["skipped_echo"] == 1

        # --- Tier 3: Read-only argv-allowlisted gh & glab CLI adapters
        with pytest.raises(EngineError) as exc_mut:
            validate_readonly_argv(["gh", "issue", "close", "42"])
        assert exc_mut.value.code == "CTX-CLI-DENY"
        with pytest.raises(EngineError) as exc_bin:
            validate_readonly_argv(["rm", "-rf", "/tmp/x"])
        assert exc_bin.value.code == "CTX-CLI-DENY"

        gh_conn = GhCliConnector(
            repo="acme/app",
            runner=lambda _argv: json.dumps(
                [
                    {
                        "id": "I_kwDO999",
                        "number": 42,
                        "title": "Ship M3",
                        "body": "Track gh issue",
                        "state": "OPEN",
                        "url": "https://github.com/acme/app/issues/42",
                        "updatedAt": "2026-06-02T00:00:00Z",
                    }
                ]
            ),
        )
        glab_conn = GlabCliConnector(
            repo="acme/app",
            runner=lambda _argv: json.dumps(
                [
                    {
                        "id": 505,
                        "iid": 9,
                        "title": "GitLab issue",
                        "description": "Track glab",
                        "state": "opened",
                        "web_url": "https://gitlab.example/acme/app/-/issues/9",
                        "updated_at": "2026-06-02T01:00:00Z",
                    }
                ]
            ),
        )
        plugins.register_connector(gh_conn, enabled=True, tier=3)
        plugins.register_connector(glab_conn, enabled=True, tier=3)
        for cid in ("cli_gh", "cli_glab"):
            authz.grant(
                subject_kind="trust_group",
                subject_id="trusted_local",
                scope_kind="connector",
                scope_id=cid,
                capability="read",
            )
        gh_res = sync.sync_connector("prj-sync", agent_id="cursor", provider_id="cli_gh", query={})
        gl_res = sync.sync_connector(
            "prj-sync", agent_id="cursor", provider_id="cli_glab", query={}
        )
        assert gh_res["synced_uids"] == ["gh_node:I_kwDO999"]
        assert gl_res["synced_uids"] == ["glab_id:505"]
    finally:
        eng.close()


# -- 4. Consolidated 7-tool MCP contract + prompt-tax budget (<= 1,100 tokens) ---------------


def test_consolidated_seven_tool_mcp_contract_and_prompt_tax() -> None:
    class _StubBackend:
        def brain_recall(self, **kwargs: object) -> Mapping[str, object]:
            return {"verdict": "SUFFICIENT", "query": kwargs["query"], "nodes": []}

        def brain_context(self, **kwargs: object) -> Mapping[str, object]:
            return {"rules": [], "active_file_leases": [], "anchor": kwargs["anchor"]}

        def brain_get(self, **kwargs: object) -> Mapping[str, object]:
            return {"urn": kwargs["urn_or_id"], "level": kwargs["level"]}

        def brain_write(self, params: Mapping[str, object]) -> Mapping[str, object]:
            return {"status": "stored", "mode": params["mode"]}

        def orch_board(self, **kwargs: object) -> Mapping[str, object]:
            return {"view": kwargs["view"], "ready_steps": []}

        def orch_act(self, params: Mapping[str, object]) -> Mapping[str, object]:
            return {"status": "ok", "action": params["action"]}

        def sync_ingest(self, **kwargs: object) -> Mapping[str, object]:
            return {"created": len(kwargs["items"])}  # type: ignore[arg-type]

        def project_map(self) -> Mapping[str, object]:
            return {"stages": []}

        def evidence_by_urn(self, urn: str) -> Mapping[str, object]:
            return {"urn": urn}

    server = build_consolidated_server(_StubBackend())

    async def _inspect() -> tuple[list[object], list[object], int]:
        tools = await server.list_tools()
        prompts = await server.list_prompts()
        schema_blob = json.dumps(
            [
                {
                    "name": t.name,
                    "description": t.description,
                    "inputSchema": t.input_schema,
                }
                for t in tools
            ]
        )
        est_tokens = (len(schema_blob) + 3) // 4
        return list(tools), list(prompts), est_tokens

    tools, prompts, est_tokens = asyncio.run(_inspect())
    assert tuple(t.name for t in tools) == CORE_TOOL_NAMES  # type: ignore[attr-defined]
    assert len(tools) == 7
    assert tuple(p.name for p in prompts) == CORE_PROMPT_NAMES  # type: ignore[attr-defined]
    # Audit R3/R4 prompt-tax budget: <= 1,100 tokens for all 7 tool definitions combined.
    assert est_tokens <= 1100
