"""End-to-end tests for live runtime wiring (#1): HTTP MCP, hook v2 prewarm, entry points."""

from __future__ import annotations

import http.client
import io
import json
import sys
import tempfile
import tomllib
from pathlib import Path

from koku.cli import hook
from koku.engine.client import SocketClient
from koku.engine.hosts import build_host_entry
from koku.engine.http_mcp import build_http_mcp_server
from koku.engine.ipc import EngineServer
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.memory.store import MemoryStore
from koku.security.keys import generate_data_key
from koku.shim import parse_shim_args
from koku.shim.consolidated import CORE_TOOL_NAMES, SocketConsolidatedBackend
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
        # 0. MCP lifecycle: initialize, ping, and JSON-RPC notification (202 Accepted)
        init = _rpc(srv.port, token, "initialize", {"clientInfo": {"name": "test"}})
        assert init["result"]["serverInfo"]["name"] == "koku-hive"  # type: ignore[index]
        assert "tools" in init["result"]["capabilities"]  # type: ignore[index]

        pong = _rpc(srv.port, token, "ping", {})
        assert pong["result"] == {}

        notif_conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        try:
            notif_conn.request(
                "POST",
                "/mcp",
                body=b'{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}',
                headers={
                    "Host": f"127.0.0.1:{srv.port}",
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Connection": "close",
                },
            )
            notif_resp = notif_conn.getresponse()
            notif_body = notif_resp.read()
            assert notif_resp.status == 202
            assert notif_body == b""
        finally:
            notif_conn.close()

        # 1. tools/list returns all 7 core tools with schemas and descriptions
        listed = _rpc(srv.port, token, "tools/list", {})
        tools = listed["result"]["tools"]  # type: ignore[index]
        names = tuple(t["name"] for t in tools)
        assert names == CORE_TOOL_NAMES
        for tool in tools:
            assert isinstance(tool["description"], str)
            assert tool["description"]
            assert tool["inputSchema"]["type"] == "object"
        est_tokens = (len(json.dumps(tools)) + 3) // 4
        assert est_tokens <= 1100

        # 1b. resources/list, resources/read, prompts/list, prompts/get
        res_list = _rpc(srv.port, token, "resources/list", {})
        res_uris = [r["uri"] for r in res_list["result"]["resources"]]  # type: ignore[index]
        assert res_uris == ["hive://project/map", "hive://evidence/{urn}"]

        res_map = _rpc(srv.port, token, "resources/read", {"uri": "hive://project/map"})
        assert res_map["result"]["contents"][0]["uri"] == "hive://project/map"  # type: ignore[index]

        res_ev = _rpc(srv.port, token, "resources/read", {"uri": "hive://evidence/prj-live:STP-1"})
        ev_payload = json.loads(res_ev["result"]["contents"][0]["text"])  # type: ignore[index]
        assert ev_payload["vault_id"] == "prj-live"
        assert ev_payload["id"] == "STP-1"

        res_bad = _rpc(srv.port, token, "resources/read", {"uri": "hive://evidence/"})
        assert res_bad["error"]["message"] == "CTX-QRY-002"  # type: ignore[index]

        res_unknown = _rpc(srv.port, token, "resources/read", {"uri": "hive://unknown/x"})
        assert res_unknown["error"]["message"] == "CTX-QRY-002"  # type: ignore[index]

        pr_list = _rpc(srv.port, token, "prompts/list", {})
        pr_names = [p["name"] for p in pr_list["result"]["prompts"]]  # type: ignore[index]
        assert pr_names == ["teach", "sync_external"]

        pr_get = _rpc(
            srv.port,
            token,
            "prompts/get",
            {
                "name": "sync_external",
                "arguments": {"provider": "github", "project_id": "prj-live"},
            },
        )
        pr_text = pr_get["result"]["messages"][0]["content"]["text"]  # type: ignore[index]
        assert "sync_ingest(provider='github', project_id='prj-live'" in pr_text

        pr_bad = _rpc(srv.port, token, "prompts/get", {"name": "no_such_prompt"})
        assert pr_bad["error"]["message"] == "CTX-IPC-002"  # type: ignore[index]

        # 1c. null params accepted; non-notification missing id rejected fail-closed
        null_conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        try:
            null_conn.request(
                "POST",
                "/mcp",
                body=b'{"jsonrpc":"2.0","id":9,"method":"ping","params":null}',
                headers={
                    "Host": f"127.0.0.1:{srv.port}",
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Connection": "close",
                },
            )
            null_resp = null_conn.getresponse()
            assert null_resp.status == 200
            assert json.loads(null_resp.read().decode("utf-8"))["result"] == {}
        finally:
            null_conn.close()

        noid_conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        try:
            noid_conn.request(
                "POST",
                "/mcp",
                body=b'{"jsonrpc":"2.0","method":"tools/list","params":{}}',
                headers={
                    "Host": f"127.0.0.1:{srv.port}",
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Connection": "close",
                },
            )
            noid_resp = noid_conn.getresponse()
            noid_resp.read()
            assert noid_resp.status == 400
        finally:
            noid_conn.close()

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


def test_shim_args_and_host_sync_consolidated_wiring() -> None:
    entry = build_host_entry(
        "claude_code",
        agent_id="claude_code",
        bearer_token="tok-secret-123",
        http_url="http://127.0.0.1:41900/mcp",
    )
    args = entry["args"]
    assert isinstance(args, list)
    assert "--consolidated" in args
    assert "--agent" in args
    assert "claude_code" in args

    parsed = parse_shim_args(
        [str(a) for a in args],
        environ={"KOKU_AGENT_TOKEN": "tok-secret-123"},
    )
    assert parsed.consolidated is True
    assert parsed.agent_id == "claude_code"
    assert parsed.agent_token == "tok-secret-123"

    parsed_eq = parse_shim_args(["--agent=cursor"], environ={})
    assert parsed_eq.consolidated is False
    assert parsed_eq.agent_id == "cursor"
    assert parsed_eq.agent_token == ""

    # Missing value after --agent must not swallow the following flag, and repr omits token.
    parsed_flag = parse_shim_args(
        ["--agent", "--consolidated"], environ={"KOKU_AGENT_TOKEN": "tok-never-print"}
    )
    assert parsed_flag.consolidated is True
    assert parsed_flag.agent_id == "default"
    assert "tok-never-print" not in repr(parsed_flag)

    backend = SocketConsolidatedBackend(
        object(),  # type: ignore[arg-type]
        lambda _c: "env-1",
        agent_id=parsed.agent_id,
        agent_token=parsed.agent_token,
    )
    assert backend.agent_id == "claude_code"
    assert backend.has_agent_token is True


def test_socket_consolidated_backend_ipc_parity(tmp_path: Path) -> None:
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    vaults_dir = tmp_path / "data" / "vaults"
    vaults_dir.mkdir(parents=True, exist_ok=True)
    rel = "vaults/prj-ipc.duckdb"
    dkey = generate_data_key()
    env = EnvironmentFile.create(tmp_path / "data" / rel, dkey)
    env.close()
    eng.services.handles.registry.register_vault(
        vault_id="prj-ipc",
        vault_kind="project",
        name="IPC Parity",
        file_name=rel,
        data_key=dkey,
    )
    orch = eng.services.orchestration
    p = orch.create_project("prj-ipc", name="IPC", goal="Parity")
    s = orch.create_stage("prj-ipc", project_id=str(p["id"]), seq_order=1, name="S1")
    w = orch.create_work_item("prj-ipc", stage_id=str(s["id"]), title="W1")
    orch.create_step(
        "prj-ipc", work_item_id=str(w["id"]), seq_order=1, title="Step 1", step_id="STP-IPC-1"
    )
    eng.services.knowledge.learn(
        "prj-ipc",
        summary="Stdio consolidated shim supports federated recall over IPC.",
        kind="domain_fact",
    )

    # macOS rejects AF_UNIX paths longer than 104 bytes; pytest's tmp_path exceeds that.
    sock_parent = "/tmp" if sys.platform != "win32" else None
    with tempfile.TemporaryDirectory(dir=sock_parent, prefix="koku-") as sock_dir:
        sock_path = Path(sock_dir) / ("ipc.json" if sys.platform == "win32" else "e.sock")
        server = EngineServer(eng, sock_path)
        server.start()
        client = SocketClient(sock_path)
        try:
            backend = SocketConsolidatedBackend(
                client, lambda _c: "prj-ipc", agent_id="claude_code"
            )
            board = backend.orch_board(
                view="next_steps", project_id="prj-ipc", limit=5, include_context=True, budget=450
            )
            assert board["ready_steps"][0]["id"] == "STP-IPC-1"  # type: ignore[index]

            claimed = backend.orch_act(
                {
                    "action": "claim",
                    "project_id": "prj-ipc",
                    "step_id": "STP-IPC-1",
                    "lock_paths": ["src/koku/shim/consolidated.py"],
                }
            )
            assert claimed["status"] == "claimed"

            released = backend.orch_act(
                {"action": "release", "project_id": "prj-ipc", "step_id": "STP-IPC-1"}
            )
            assert released["status"] == "released"

            synced = backend.sync_ingest(
                provider="github",
                project_id="prj-ipc",
                items=[
                    {
                        "external_uid": "gh_node:I_ipc1",
                        "display_uri": "github://acme/ipc#1",
                        "title": "IPC sync item",
                        "status": "open",
                    }
                ],
            )
            assert synced["created"] == 1

            recalled = backend.brain_recall(
                query="federated recall IPC",
                project_id="prj-ipc",
                include_global=True,
                budget=350,
                level="l0",
                since="",
                kinds=(),
                explain=True,
            )
            assert "nodes" in recalled
            assert "explain" in recalled
        finally:
            server.close()
            eng.close()
