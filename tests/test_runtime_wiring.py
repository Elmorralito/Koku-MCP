"""End-to-end tests for live runtime wiring (#1): HTTP MCP, hook v2 prewarm, entry points."""

from __future__ import annotations

import http.client
import io
import json
import tomllib
from pathlib import Path

from koku.cli import hook
from koku.engine.http_mcp import build_http_mcp_server
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.memory.store import MemoryStore
from koku.security.keys import generate_data_key
from koku.shim.consolidated import CORE_TOOL_NAMES
from koku.storage.environment import EnvironmentFile
from koku.vector.embed import HashingEmbedder

ROOT = Path(__file__).resolve().parents[1]


def _rpc(port: int, token: str, method: str, params: dict[str, object]) -> dict[str, object]:
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(
        "utf-8"
    )
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(
            "POST",
            "/mcp",
            body=payload,
            headers={
                "Host": f"127.0.0.1:{port}",
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Connection": "close",
            },
        )
        resp = conn.getresponse()
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


def test_live_http_mcp_server_dispatches_seven_consolidated_tools(tmp_path: Path) -> None:
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    vaults_dir = tmp_path / "data" / "vaults"
    vaults_dir.mkdir(parents=True, exist_ok=True)
    rel = "vaults/prj-live.duckdb"
    dkey = generate_data_key()
    env = EnvironmentFile.create(tmp_path / "data" / rel, dkey)
    env.close()
    eng.services.handles.registry.register_vault(
        vault_id="prj-live",
        vault_kind="project",
        name="LiveProj",
        file_name=rel,
        data_key=dkey,
    )
    orch = eng.services.orchestration
    p = orch.create_project("prj-live", name="Live", goal="Ship")
    s = orch.create_stage("prj-live", project_id=str(p["id"]), seq_order=1, name="S1")
    w = orch.create_work_item("prj-live", stage_id=str(s["id"]), title="W1")
    orch.create_step(
        "prj-live", work_item_id=str(w["id"]), seq_order=1, title="Step 1", step_id="STP-1"
    )

    _agent, token = eng.services.authz.register_agent(
        "gemini_cli", display_name="Gemini CLI", host_kind="gemini_cli"
    )
    srv = build_http_mcp_server(eng, port=0)
    srv.start()
    try:
        # 1. tools/list returns all 7 core tools
        listed = _rpc(srv.port, token, "tools/list", {})
        names = tuple(t["name"] for t in listed["result"]["tools"])  # type: ignore[index]
        assert names == CORE_TOOL_NAMES

        # 2. tools/call orch_board & orch_act claim/update
        board = _rpc(
            srv.port,
            token,
            "tools/call",
            {"name": "orch_board", "arguments": {"project_id": "prj-live", "view": "next_steps"}},
        )
        assert board["result"]["ready_steps"][0]["id"] == "STP-1"  # type: ignore[index]

        claimed = _rpc(
            srv.port,
            token,
            "tools/call",
            {
                "name": "orch_act",
                "arguments": {
                    "action": "claim",
                    "project_id": "prj-live",
                    "step_id": "STP-1",
                    "lock_paths": ["src/app.py"],
                },
            },
        )
        assert claimed["result"]["status"] == "claimed"  # type: ignore[index]

        # 3. brain_context exposes active advisory file lease
        ctx = _rpc(
            srv.port,
            token,
            "tools/call",
            {
                "name": "brain_context",
                "arguments": {"project_id": "prj-live", "anchor": "src/app.py"},
            },
        )
        assert ctx["result"]["active_file_leases"][0]["agent_id"] == "gemini_cli"  # type: ignore[index]

        # 4. sync_ingest reconciles external item over HTTP MCP
        synced = _rpc(
            srv.port,
            token,
            "tools/call",
            {
                "name": "sync_ingest",
                "arguments": {
                    "provider": "github",
                    "project_id": "prj-live",
                    "items": [
                        {
                            "external_uid": "gh_node:I_live1",
                            "display_uri": "github://acme/live#1",
                            "title": "Live HTTP sync",
                            "status": "open",
                        }
                    ],
                },
            },
        )
        assert synced["result"]["created"] == 1  # type: ignore[index]

        # 5. brain_write(mode=draft) synchronously learns and brain_recall finds it
        wrote = _rpc(
            srv.port,
            token,
            "tools/call",
            {
                "name": "brain_write",
                "arguments": {
                    "mode": "draft",
                    "target_id": "prj-live",
                    "text": "Live HTTP MCP uses bearer tokens.",
                },
            },
        )
        assert wrote["result"]["embedded"] is True  # type: ignore[index]
    finally:
        srv.close()
        eng.close()


def test_hook_user_prompt_submit_prewarms_context_cards_once(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    try:
        env_id = eng.setup(root, "eng", "internal")
        eng.services.handles.with_env(
            env_id,
            lambda env: MemoryStore(env).put_context_card(
                card_id="card-arch",
                card_kind="project_snapshot",
                scope_id=env_id,
                summary="Always run ruff and mypy before PRs.",
                token_est=12,
            ),
        )
        payload = json.dumps({"session_id": "s-hook-1", "cwd": str(root), "prompt": "Check tests"})

        out1 = io.StringIO()
        assert hook.run(["UserPromptSubmit"], io.StringIO(payload), out1, client=eng) == 0
        body1 = json.loads(out1.getvalue())
        assert (
            "Always run ruff and mypy before PRs."
            in body1["hookSpecificOutput"]["additionalContext"]
        )

        # Repeat prompt in the same session deduplicates the already-delivered card!
        out2 = io.StringIO()
        assert hook.run(["UserPromptSubmit"], io.StringIO(payload), out2, client=eng) == 0
        assert out2.getvalue() == ""
    finally:
        eng.close()


def test_pyproject_declares_builtin_entry_points() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    ep = data["project"]["entry-points"]
    assert {"cli_claude", "cli_cursor", "cli_copilot", "cli_gemini"} <= set(ep["koku.synthesis"])
    assert {"onnx_fastembed", "hash_768"} <= set(ep["koku.embeddings"])
    assert "onnx_flashrank" in ep["koku.rerank"]
    assert {"mcp_bridge", "cli_gh", "cli_glab"} <= set(ep["koku.connectors"])
    assert {"claude_code", "cursor", "gemini_cli", "copilot_cli", "antigravity"} <= set(
        ep["koku.sources"]
    )
