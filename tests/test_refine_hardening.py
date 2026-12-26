"""Targeted regression tests for /refine-changes security, concurrency, and correctness fixes."""

from __future__ import annotations

import concurrent.futures
import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from koku.cli.ui_server import FlightDeckServer
from koku.connectors.cli_adapters import GhCliConnector, GlabCliConnector
from koku.connectors.mcp_bridge import McpBridgeConnector
from koku.engine.errors import EngineError
from koku.engine.hosts import host_config_paths, sync_hosts
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.memory.federated import SessionLedger
from koku.security.keys import generate_data_key
from koku.storage.environment import EnvironmentFile
from koku.vector.embed import HashingEmbedder


def test_f1_concurrent_multi_vault_and_registry_access_never_races(tmp_path: Path) -> None:
    """Concurrent vault reads/writes beyond OPEN_FILES + registry writes stay race-free."""
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    try:
        vaults_dir = tmp_path / "data" / "vaults"
        vaults_dir.mkdir(parents=True, exist_ok=True)
        vault_ids = [f"prj-{i}" for i in range(6)]  # > OPEN_FILES (4)
        for vid in vault_ids:
            rel = f"vaults/{vid}.duckdb"
            dkey = generate_data_key()
            env = EnvironmentFile.create(tmp_path / "data" / rel, dkey)
            env.close()
            eng.services.handles.registry.register_vault(
                vault_id=vid,
                vault_kind="project",
                name=vid,
                file_name=rel,
                data_key=dkey,
            )

        def _worker(idx: int) -> int:
            vid = vault_ids[idx % len(vault_ids)]
            for step in range(4):
                with eng.services.runtime.vault_lock(vid):
                    eng.services.handles.with_vault(
                        vid,
                        lambda env: env.execute("SELECT count(*) FROM orch_steps").fetchone(),
                    )
                eng.services.authz.list_agents()
                eng.services.handles.registry.get_vault(vid)
                if step == 0:
                    eng.services.authz.register_agent(
                        f"agent-{idx}", display_name=f"A{idx}", host_kind="cursor"
                    )
            return idx

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(_worker, range(6)))
        assert sorted(results) == list(range(6))
    finally:
        eng.close()


def test_f3_flight_deck_malformed_params_return_400_json(tmp_path: Path) -> None:
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    srv = FlightDeckServer(eng)
    srv.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        try:
            conn.request(
                "POST",
                "/api/session",
                body=json.dumps({"key": srv.launch_key}).encode("utf-8"),
                headers={
                    "Host": f"127.0.0.1:{srv.port}",
                    "Content-Type": "application/json",
                    "Connection": "close",
                },
            )
            tok = str(json.loads(conn.getresponse().read())["token"])
        finally:
            conn.close()

        # Missing required fields in POST /api/orch/steps -> clean 400 (not 500/RemoteDisconnected)
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        try:
            conn.request(
                "POST",
                "/api/orch/steps",
                body=b"{}",
                headers={
                    "Host": f"127.0.0.1:{srv.port}",
                    "X-Hive-Token": tok,
                    "Content-Type": "application/json",
                    "Connection": "close",
                },
            )
            r1 = conn.getresponse()
            body1 = json.loads(r1.read())
            assert r1.status == 400
            assert body1["error"] == "invalid_params"
        finally:
            conn.close()

        # Non-integer query param on /api/events -> clean 400
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        try:
            conn.request(
                "GET",
                "/api/events?after=notanint",
                headers={
                    "Host": f"127.0.0.1:{srv.port}",
                    "X-Hive-Token": tok,
                    "Connection": "close",
                },
            )
            r2 = conn.getresponse()
            body2 = json.loads(r2.read())
            assert r2.status == 400
            assert body2["error"] == "invalid_params"
        finally:
            conn.close()
    finally:
        srv.close()
        eng.close()


def test_f4_f5_cli_flag_injection_and_mcp_ssrf_prefix_blocked() -> None:
    gh = GhCliConnector(repo="acme/app", runner=lambda _argv: "{}")
    with pytest.raises(EngineError) as exc_flag:
        gh.fetch_item("github://--hostname=evil.com#1")
    assert exc_flag.value.code == "CTX-CLI-DENY"

    with pytest.raises(EngineError) as exc_num:
        gh.fetch_item("github://acme/app#--web")
    assert exc_num.value.code == "CTX-CLI-DENY"

    glab = GlabCliConnector(repo="acme/app", runner=lambda _argv: "[]")
    with pytest.raises(EngineError) as exc_glab:
        glab.list_updates({"repo": "--host=evil.com"})
    assert exc_glab.value.code == "CTX-CLI-DENY"

    # SSRF host-prefix spoofing must be rejected!
    bridge = McpBridgeConnector(
        provider_id="ssrf",
        provider_name="linear",
        transport="http",
        endpoint="http://127.0.0.1.evil.com/mcp",
    )
    with pytest.raises(EngineError) as exc_ssrf:
        bridge.fetch_item("linear://ENG-1")
    assert exc_ssrf.value.code == "CTX-CONN-URL"

    # F14: HTTP redirect SSRF must be refused fail-closed!
    class _RedirHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

    redir_srv = HTTPServer(("127.0.0.1", 0), _RedirHandler)
    t = threading.Thread(target=redir_srv.serve_forever, daemon=True)
    t.start()
    try:
        redir_bridge = McpBridgeConnector(
            provider_id="redir",
            provider_name="linear",
            transport="http",
            endpoint=f"http://127.0.0.1:{redir_srv.server_port}/mcp",
        )
        with pytest.raises(EngineError) as exc_redir:
            redir_bridge.fetch_item("linear://ENG-1")
        assert exc_redir.value.code == "CTX-CONN-URL"
    finally:
        redir_srv.shutdown()
        redir_srv.server_close()
        t.join(timeout=2)


def test_f6_f11_hosts_rejects_non_loopback_url_and_corrupt_json(tmp_path: Path) -> None:
    with pytest.raises(EngineError) as exc_url:
        sync_hosts(
            tokens={"gemini_cli": "tok"},
            http_url="http://192.168.1.50:41900/mcp",
            hosts=("gemini_cli",),
            home=tmp_path,
        )
    assert exc_url.value.code == "CTX-HTTP-LOOPBACK"

    cfg = host_config_paths(home=tmp_path)["cursor"]
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(EngineError) as exc_cfg:
        sync_hosts(
            tokens={"cursor": "tok"},
            http_url="http://127.0.0.1:41900/mcp",
            hosts=("cursor",),
            home=tmp_path,
        )
    assert exc_cfg.value.code == "CTX-HOST-CFG"


def test_f7_f8_f9_plan_vault_guard_empty_uri_guard_and_bounded_ledger(tmp_path: Path) -> None:
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    try:
        vaults_dir = tmp_path / "data" / "vaults"
        vaults_dir.mkdir(parents=True, exist_ok=True)
        for vid in ("prj-1", "prj-2"):
            rel = f"vaults/{vid}.duckdb"
            dkey = generate_data_key()
            env = EnvironmentFile.create(tmp_path / "data" / rel, dkey)
            env.close()
            eng.services.handles.registry.register_vault(
                vault_id=vid, vault_kind="project", name=vid, file_name=rel, data_key=dkey
            )

        # F7: approval for prj-1 cannot be materialized into prj-2!
        prop = eng.services.orchestration.propose_plan(
            "prj-1",
            agent_id="claude",
            plan_draft={"project_name": "P1", "stages": [{"name": "S1", "work_items": []}]},
        )
        with pytest.raises(EngineError) as exc_wrong_vault:
            eng.services.orchestration.approve_plan("prj-2", approval_id=str(prop["approval_id"]))
        assert exc_wrong_vault.value.code == "CTX-AUTHZ-404"

        # F8: empty display_uri never clobbers unrelated work item with external_uri=''
        proj = eng.services.orchestration.create_project("prj-1", name="P1", goal="G")
        stg = eng.services.orchestration.create_stage(
            "prj-1", project_id=str(proj["id"]), seq_order=1, name="S1"
        )
        unrelated = eng.services.orchestration.create_work_item(
            "prj-1", stage_id=str(stg["id"]), title="Local Unrelated", external_uri=""
        )
        eng.services.connector_sync.sync_ingest(
            "prj-1",
            agent_id="claude",
            provider="github",
            items=[
                {"external_uid": "gh_node:1", "display_uri": "", "title": "V1", "status": "open"}
            ],
        )
        eng.services.connector_sync.sync_ingest(
            "prj-1",
            agent_id="claude",
            provider="github",
            items=[
                {"external_uid": "gh_node:1", "display_uri": "", "title": "V2", "status": "open"}
            ],
        )
        title_row = eng.services.handles.with_vault(
            "prj-1",
            lambda env: env.execute(
                "SELECT title FROM orch_work_items WHERE id = ?", [unrelated["id"]]
            ).fetchone(),
        )
        assert title_row is not None
        assert str(title_row[0]) == "Local Unrelated"
    finally:
        eng.close()

    # F9: SessionLedger evicts oldest sessions once max_sessions is exceeded
    ledger = SessionLedger(max_sessions=2)
    ledger.mark("a", "s1", ["u1"])
    ledger.mark("a", "s2", ["u2"])
    ledger.mark("a", "s3", ["u3"])
    assert not ledger.has("a", "s1", "u1")
    assert ledger.has("a", "s2", "u2")
    assert ledger.has("a", "s3", "u3")
