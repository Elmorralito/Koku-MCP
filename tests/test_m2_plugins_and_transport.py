"""Offline M2 tests: ProviderMembrane, AuthZ, dual IPC, HTTP MCP, push v2, 5-host sync."""

from __future__ import annotations

import ast
import http.client
import io
import json
import socket
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from koku.contracts.providers import (
    ExternalItem,
    Locality,
    ProviderCaps,
    SynthesisRequest,
    SynthesisResult,
)
from koku.engine.client import SocketClient
from koku.engine.errors import EngineError
from koku.engine.hosts import ALL_HOSTS, host_config_paths, sync_hosts, uninstall_hosts
from koku.engine.ipc import EngineServer
from koku.engine.keys import MemoryKeyStore
from koku.engine.push import (
    PREWARM_TOKEN_CAP,
    render_prewarm,
    sense_workspace_signals,
)
from koku.engine.service import Engine
from koku.model.enums import Sensitivity
from koku.resolvers.adapter import RemoteError
from koku.security.keys import generate_data_key
from koku.services.authz import require_interactive_tty
from koku.services.membrane import evaluate_locality_sensitivity
from koku.services.plugins import MAX_CONNECTORS_CONFIG_BYTES, load_connectors_config
from koku.shim.http_transport import LoopbackMCPServer
from koku.storage.environment import EnvironmentFile
from koku.vector.embed import HashingEmbedder

SRC = Path(__file__).resolve().parents[1] / "src" / "koku"


# -- Fake providers implementing contracts/providers.py Protocols ----------------------------


class _FakeSynthesis:
    def __init__(self, provider_id: str, locality: Locality) -> None:
        self._caps = ProviderCaps(
            provider_id=provider_id,
            kind="synthesis",
            locality=locality,
            max_input_chars=2000,
            supports_structured_json=True,
        )
        self.seen_prompts: list[str] = []

    def capabilities(self) -> ProviderCaps:
        return self._caps

    def is_available(self) -> bool:
        return True

    def complete_structured(self, req: SynthesisRequest) -> SynthesisResult:
        self.seen_prompts.append(req.prompt)
        return SynthesisResult(
            data={"ok": True, "task": req.task},
            tokens_in=40,
            tokens_out=20,
            model_id=self._caps.provider_id,
        )


class _FakeConnector:
    def __init__(self, provider_id: str, locality: Locality) -> None:
        self._caps = ProviderCaps(
            provider_id=provider_id,
            kind="connector",
            locality=locality,
            declares_env_vars=("GH_TOKEN",),
        )

    def capabilities(self) -> ProviderCaps:
        return self._caps

    def fetch_item(self, uri: str) -> ExternalItem:
        return ExternalItem(
            external_uid="gh_node:I_kwDO1234",
            display_uri=uri,
            provider=self._caps.provider_id,
            kind="issue",
            title="Fix token leak ghp_abcdefghijklmnopqrstuvwxyz1234567890",
            body=(
                "Contact alice@example.com with "
                "api_key=sk-1234567890abcdef1234567890abcdef"  # gitleaks:allow
            ),
            status="open",
            etag='"etag-1"',
            updated_at_iso="2026-06-01T12:00:00Z",
            metadata={"repo": "demo/app"},
        )

    def list_updates(
        self, query: Mapping[str, object], since_iso: str | None = None
    ) -> list[ExternalItem]:
        return [self.fetch_item("github://demo/app#42")]


# -- 1. Locality x Sensitivity fail-closed matrix --------------------------------------------


@pytest.mark.parametrize(
    ("locality", "sensitivity", "kind", "remote_ok", "allow_sealed_idx", "expected"),
    [
        # SEALED: denied for synthesis & connectors everywhere; allowed only for local index opt-in
        (Locality.LOCAL_IN_PROCESS, Sensitivity.SEALED, "synthesis", True, False, False),
        (Locality.LOCAL_SUBPROCESS, Sensitivity.SEALED, "connector", True, False, False),
        (Locality.LOCAL_LOOPBACK, Sensitivity.SEALED, "connector", True, False, False),
        (Locality.REMOTE_NETWORK, Sensitivity.SEALED, "synthesis", True, False, False),
        (Locality.LOCAL_IN_PROCESS, Sensitivity.SEALED, "embedding", False, False, False),
        (Locality.LOCAL_IN_PROCESS, Sensitivity.SEALED, "embedding", False, True, True),
        # CONFIDENTIAL / PERSONAL: allowed locally, hard-denied remotely even with remote_ok=True
        (Locality.LOCAL_IN_PROCESS, Sensitivity.CONFIDENTIAL, "synthesis", False, False, True),
        (Locality.LOCAL_SUBPROCESS, Sensitivity.PERSONAL, "connector", False, False, True),
        (Locality.LOCAL_LOOPBACK, Sensitivity.CONFIDENTIAL, "connector", False, False, True),
        (Locality.REMOTE_NETWORK, Sensitivity.CONFIDENTIAL, "synthesis", True, False, False),
        (Locality.REMOTE_NETWORK, Sensitivity.PERSONAL, "connector", True, False, False),
        # PUBLIC / INTERNAL: allowed locally, remote requires explicit remote_ok=True
        (Locality.LOCAL_SUBPROCESS, Sensitivity.INTERNAL, "connector", False, False, True),
        (Locality.REMOTE_NETWORK, Sensitivity.INTERNAL, "synthesis", False, False, False),
        (Locality.REMOTE_NETWORK, Sensitivity.INTERNAL, "synthesis", True, False, True),
        (Locality.REMOTE_NETWORK, Sensitivity.PUBLIC, "connector", True, False, True),
        # Unknown label fails closed as SEALED
        (Locality.LOCAL_SUBPROCESS, "unknown_label", "connector", True, False, False),
    ],
)
def test_locality_sensitivity_matrix_fail_closed(
    locality: Locality,
    sensitivity: Sensitivity | str,
    kind: str,
    remote_ok: bool,
    allow_sealed_idx: bool,
    expected: bool,
) -> None:
    decision = evaluate_locality_sensitivity(
        locality,
        sensitivity,
        kind=kind,
        remote_approved=remote_ok,
        allow_sealed_local_index=allow_sealed_idx,
    )
    assert decision.allowed is expected


# -- 2. AST boundary: only plugins/membrane touch contracts.providers inside services/ -------


def test_ast_no_direct_provider_calls_outside_membrane_and_plugins() -> None:
    allowed_importers = {"plugins.py", "membrane.py"}
    for path in (SRC / "services").glob("*.py"):
        if path.name in allowed_importers:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "koku.contracts.providers":
                pytest.fail(f"{path.name} imports koku.contracts.providers directly")


# -- 3. ProviderMembrane, shared grants, approval workflow, workspace profile isolation ------


def test_membrane_redaction_budget_shared_grants_and_workspace_isolation(tmp_path: Path) -> None:
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    try:
        authz = eng.services.authz
        plugins = eng.services.plugins
        membrane = eng.services.membrane

        # Register 2 agents in the shared local trust group.
        agent_claude, tok_claude = authz.register_agent(
            "claude_code", display_name="Claude Code", host_kind="claude_code"
        )
        agent_cursor, _tok_cursor = authz.register_agent(
            "cursor", display_name="Cursor", host_kind="cursor"
        )
        assert agent_claude.token_hash != tok_claude
        assert authz.authenticate_token(tok_claude) == agent_claude
        assert authz.authenticate_token("wrong-token") is None

        # Register 2 workspaces + 2 child projects to prove zero cross-workspace bleed.
        for vid, kind, parent in (
            ("ws-acme", "workspace", None),
            ("ws-other", "workspace", None),
            ("prj-alpha", "project", "ws-acme"),
            ("prj-beta", "project", "ws-other"),
        ):
            rel = f"vaults/{vid}.duckdb"
            (tmp_path / "data" / "vaults").mkdir(parents=True, exist_ok=True)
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

        activated = authz.activate_workspace("ws-acme")
        assert activated == {"workspace_id": "ws-acme", "projects": ["prj-alpha"]}
        assert authz.workspace_allows_vault("prj-alpha")
        assert authz.workspace_allows_vault("brain")
        assert not authz.workspace_allows_vault("prj-beta")

        # Register synthesis and connector plugins.
        synth = _FakeSynthesis("remote_synth", Locality.REMOTE_NETWORK)
        conn = _FakeConnector("gh_local", Locality.LOCAL_SUBPROCESS)
        plugins.register_synthesis(synth, enabled=True)
        plugins.register_connector(conn, enabled=True)

        req = SynthesisRequest(
            task="extract_pointers",
            prompt="Email bob@example.com with ghp_abcdefghijklmnopqrstuvwxyz1234567890",
            json_schema={"type": "object"},
            max_output_tokens=200,
        )

        # Ungranted agent is rejected.
        with pytest.raises(EngineError) as exc_ungranted:
            membrane.invoke_synthesis(
                agent_id="claude_code",
                vault_id="prj-alpha",
                provider_id="remote_synth",
                sensitivity=Sensitivity.INTERNAL,
                req=req,
                remote_approved=True,
            )
        assert exc_ungranted.value.code == "CTX-AUTHZ-001"

        # Approval queue -> approve & share with local hive -> Cursor inherits grant immediately.
        apr = authz.request_approval(
            agent_id="claude_code",
            kind="synthesis",
            vault_id="prj-alpha",
            payload={
                "scope_kind": "connector",
                "scope_id": "remote_synth",
                "capability": "synthesis",
            },
        )
        assert len(authz.pending_approvals()) == 1
        resolved = authz.resolve_approval(apr.approval_id, approved=True, share_with_hive=True)
        assert resolved["status"] == "approved"
        assert resolved["shared"] is True
        grant_id = str(resolved["grant_id"])

        # Cross-workspace vault is blocked even with a valid connector grant.
        with pytest.raises(EngineError) as exc_ws:
            membrane.invoke_synthesis(
                agent_id=agent_cursor.agent_id,
                vault_id="prj-beta",
                provider_id="remote_synth",
                sensitivity=Sensitivity.INTERNAL,
                req=req,
                remote_approved=True,
            )
        assert exc_ws.value.code == "CTX-AUTHZ-WS"

        # Personal data is hard-denied on REMOTE_NETWORK even with remote_approved=True.
        with pytest.raises(EngineError) as exc_sec:
            membrane.invoke_synthesis(
                agent_id=agent_cursor.agent_id,
                vault_id="prj-alpha",
                provider_id="remote_synth",
                sensitivity=Sensitivity.PERSONAL,
                req=req,
                remote_approved=True,
            )
        assert exc_sec.value.code == "CTX-SEC-061"

        # Budget cap enforced before invocation.
        with pytest.raises(EngineError) as exc_budget:
            membrane.invoke_synthesis(
                agent_id=agent_cursor.agent_id,
                vault_id="prj-alpha",
                provider_id="remote_synth",
                sensitivity=Sensitivity.INTERNAL,
                req=req,
                remote_approved=True,
                daily_token_cap=100,
                spent_tokens=50,
            )
        assert exc_budget.value.code == "CTX-MEM-BUDGET"

        # Cursor executes via shared grant and outbound prompt is redacted!
        res = membrane.invoke_synthesis(
            agent_id=agent_cursor.agent_id,
            vault_id="prj-alpha",
            provider_id="remote_synth",
            sensitivity=Sensitivity.INTERNAL,
            req=req,
            remote_approved=True,
        )
        assert res.data["ok"] is True
        assert "bob@example.com" not in synth.seen_prompts[0]
        assert "ghp_abcdefghijklmnopqrstuvwxyz1234567890" not in synth.seen_prompts[0]

        # Inbound ExternalItem title/body scrubbed by Redactor before returning.
        authz.grant(
            subject_kind="trust_group",
            subject_id="trusted_local",
            scope_kind="connector",
            scope_id="gh_local",
            capability="read",
        )
        item = membrane.invoke_connector_fetch(
            agent_id="claude_code",
            vault_id="prj-alpha",
            provider_id="gh_local",
            uri="github://demo/app#42",
        )
        assert item.external_uid == "gh_node:I_kwDO1234"
        assert "alice@example.com" not in item.body
        assert "ghp_abcdefghijklmnopqrstuvwxyz1234567890" not in item.title

        # Revoking grant immediately blocks both agents.
        assert authz.revoke_grant(grant_id) is True
        with pytest.raises(EngineError) as exc_revoked:
            membrane.invoke_synthesis(
                agent_id=agent_cursor.agent_id,
                vault_id="prj-alpha",
                provider_id="remote_synth",
                sensitivity=Sensitivity.INTERNAL,
                req=req,
                remote_approved=True,
            )
        assert exc_revoked.value.code == "CTX-AUTHZ-001"
    finally:
        eng.close()


# -- 4. Declarative connectors.yaml validation -----------------------------------------------


def test_connectors_config_size_secret_and_non_connector_guards(tmp_path: Path) -> None:
    good = tmp_path / "connectors.json"
    good.write_text(
        json.dumps(
            {
                "connectors": [
                    {
                        "id": "gh_cli",
                        "provider": "github",
                        "tier": 3,
                        "locality": "local_subprocess",
                        "enabled": True,
                        "env_vars": ["GH_TOKEN"],
                        "command": ["gh", "issue", "list"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    specs = load_connectors_config(good)
    assert len(specs) == 1
    assert specs[0].connector_id == "gh_cli"
    assert specs[0].env_vars == ("GH_TOKEN",)

    # Inline secret key rejected.
    secret_cfg = tmp_path / "secret.json"
    secret_cfg.write_text(
        json.dumps({"connectors": [{"id": "x", "token": "plain-secret"}]}),
        encoding="utf-8",
    )
    with pytest.raises(EngineError) as exc_secret:
        load_connectors_config(secret_cfg)
    assert exc_secret.value.code == "CTX-PLUG-SECRET"

    # Oversized (> 64 KiB) rejected.
    huge = tmp_path / "huge.json"
    huge.write_bytes(b"{" + b" " * (MAX_CONNECTORS_CONFIG_BYTES + 10) + b"}")
    with pytest.raises(EngineError) as exc_size:
        load_connectors_config(huge)
    assert exc_size.value.code == "CTX-PLUG-SIZE"

    # Non-connector model/agent binary rejected via ADR-066 NOT_CONNECTORS.
    bad_conn = tmp_path / "non_conn.json"
    bad_conn.write_text(
        json.dumps(
            {
                "connectors": [
                    {
                        "id": "bad",
                        "tier": 1,
                        "locality": "local_subprocess",
                        "command": ["ollama", "serve"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(RemoteError) as exc_nc:
        load_connectors_config(bad_conn)
    assert exc_nc.value.code == "CTX-SEC-062"


# -- 5. Dual IPC transport: authenticated 127.0.0.1 loopback ipc.json ------------------------


def test_windows_loopback_ipc_transport_and_token_auth(tmp_path: Path) -> None:
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    ipc_desc = tmp_path / "ipc.json"
    server = EngineServer(eng, ipc_desc)
    server.start()
    try:
        assert ipc_desc.is_file()
        meta = json.loads(ipc_desc.read_text(encoding="utf-8"))
        assert meta["host"] == "127.0.0.1"
        assert isinstance(meta["port"], int)
        assert len(meta["token"]) == 64

        client = SocketClient(ipc_desc)
        root = tmp_path / "proj"
        root.mkdir()
        env_id = client.setup(root, "eng", "internal")
        assert env_id
        assert client.resolve(root) == env_id

        # Raw TCP frame without valid ipc_token is rejected with CTX-IPC-AUTH.
        bad_frame = (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "env.resolve",
                    "params": {"api_version": 1, "cwd": str(root)},
                    "ipc_token": "forged-token",
                }
            ).encode("utf-8")
            + b"\n"
        )
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw_sock:
            raw_sock.connect(("127.0.0.1", int(meta["port"])))
            raw_sock.sendall(bad_frame)
            resp = json.loads(raw_sock.recv(4096).decode("utf-8"))
        assert resp["error"]["message"] == "CTX-IPC-AUTH"
    finally:
        server.close()
        eng.close()
    assert not ipc_desc.exists()


# -- 6. Streamable HTTP loopback MCP server auth / Host / Origin checks ----------------------


def test_loopback_http_mcp_auth_host_and_origin_guards() -> None:
    with pytest.raises(EngineError) as exc_bind:
        LoopbackMCPServer(
            authenticator=lambda _t: "a",
            dispatcher=lambda _a, _m, _p: {},
            host="0.0.0.0",
        )
    assert exc_bind.value.code == "CTX-HTTP-LOOPBACK"

    tokens = {"valid-secret-token": "gemini_cli"}

    def _dispatch(agent_id: str, method: str, params: Mapping[str, object]) -> Mapping[str, object]:
        return {"agent": agent_id, "method": method, "echo": params.get("q", "")}

    srv = LoopbackMCPServer(authenticator=tokens.get, dispatcher=_dispatch)
    srv.start()
    try:
        # 1. Non-loopback Host rejected (DNS rebinding guard)
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        try:
            conn.request(
                "GET", "/health", headers={"Host": "evil.example.com", "Connection": "close"}
            )
            r_host = conn.getresponse()
            r_host.read()
            assert r_host.status == 403
        finally:
            conn.close()

        # 2. Non-loopback Origin rejected (CSRF guard)
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        try:
            conn.request(
                "GET",
                "/health",
                headers={
                    "Host": f"127.0.0.1:{srv.port}",
                    "Origin": "https://attacker.example",
                    "Authorization": "Bearer valid-secret-token",
                    "Connection": "close",
                },
            )
            r_origin = conn.getresponse()
            r_origin.read()
            assert r_origin.status == 403
        finally:
            conn.close()

        # 3. Missing/wrong Bearer token rejected
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        try:
            conn.request(
                "POST",
                "/mcp",
                body=b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{}}',
                headers={
                    "Host": f"127.0.0.1:{srv.port}",
                    "Authorization": "Bearer wrong",
                    "Connection": "close",
                },
            )
            r_auth = conn.getresponse()
            r_auth.read()
            assert r_auth.status == 401
        finally:
            conn.close()

        # 4. Valid loopback Host + Origin + Bearer token succeeds
        body = json.dumps(
            {"jsonrpc": "2.0", "id": 7, "method": "koku_recall", "params": {"q": "hello"}}
        ).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        try:
            conn.request(
                "POST",
                "/mcp",
                body=body,
                headers={
                    "Host": f"127.0.0.1:{srv.port}",
                    "Origin": "http://localhost:5173",
                    "Authorization": "Bearer valid-secret-token",
                    "Content-Type": "application/json",
                    "Connection": "close",
                },
            )
            r_ok = conn.getresponse()
            payload = json.loads(r_ok.read().decode("utf-8"))
            assert r_ok.status == 200
            assert payload["id"] == 7
            assert payload["result"] == {
                "agent": "gemini_cli",
                "method": "koku_recall",
                "echo": "hello",
            }
        finally:
            conn.close()
    finally:
        srv.close()


# -- 7. R2-04 non-interactive TTY refusal ----------------------------------------------------


def test_r2_04_non_interactive_tty_refusal() -> None:
    non_tty = io.StringIO("")
    with pytest.raises(EngineError) as exc:
        require_interactive_tty("authz grant", stdin=non_tty)
    assert exc.value.code == "CTX-AUTHZ-TTY"

    class _FakeTTY:
        def isatty(self) -> bool:
            return True

    require_interactive_tty("authz grant", stdin=_FakeTTY())
    require_interactive_tty(
        "authz grant",
        stdin=non_tty,
        ui_token="one-time-ui-tok",
        expected_ui_token="one-time-ui-tok",
    )


# -- 8. 5-Host x 3-OS sync_hosts, drift check, and clean uninstall ---------------------------


def test_five_host_sync_drift_check_windows_launcher_and_uninstall(tmp_path: Path) -> None:
    tokens = {host: f"tok-{host}" for host in ALL_HOSTS}
    http_url = "http://127.0.0.1:41900/mcp"

    # Seed an unrelated existing MCP server in Cursor to prove non-destructive merge.
    cursor_cfg = host_config_paths(home=tmp_path, platform="win32")["cursor"]
    cursor_cfg.parent.mkdir(parents=True, exist_ok=True)
    cursor_cfg.write_text(
        json.dumps({"mcpServers": {"other_tool": {"command": "other"}}}),
        encoding="utf-8",
    )

    # Check before sync detects drift across all 5 hosts.
    before = sync_hosts(
        tokens=tokens,
        http_url=http_url,
        home=tmp_path,
        platform="win32",
        check_only=True,
    )
    assert before["ok"] is False
    assert set(before["drift"]) == set(ALL_HOSTS)  # type: ignore[arg-type]

    # Perform sync for Windows: stdio hosts get koku-shim.exe, HTTP hosts get Bearer header.
    synced = sync_hosts(
        tokens=tokens,
        http_url=http_url,
        home=tmp_path,
        platform="win32",
        check_only=False,
    )
    assert synced["ok"] is True
    assert set(synced["updated"]) == set(ALL_HOSTS)  # type: ignore[arg-type]

    cursor_data = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert "other_tool" in cursor_data["mcpServers"]
    assert cursor_data["mcpServers"]["koku"]["command"] == "koku-shim.exe"

    # Re-running --check passes cleanly with zero drift.
    after = sync_hosts(
        tokens=tokens,
        http_url=http_url,
        home=tmp_path,
        platform="win32",
        check_only=True,
    )
    assert after["ok"] is True
    assert after["drift"] == []

    # Clean uninstall removes ONLY koku and preserves other_tool.
    uninstalled = uninstall_hosts(home=tmp_path, platform="win32")
    assert set(uninstalled["removed"]) == set(ALL_HOSTS)  # type: ignore[arg-type]
    cursor_after = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert "other_tool" in cursor_after["mcpServers"]
    assert "koku" not in cursor_after["mcpServers"]


# -- 9. push.py v2 deterministic pre-warming (<150 ms, <= 250 tokens) ------------------------


def test_push_v2_prewarm_budget_aliases_dedup_and_latency(tmp_path: Path) -> None:
    def _fake_git(args: Sequence[str], _cwd: Path) -> str:
        if args[0] == "rev-parse":
            return "feat/m2-plugins\n"
        return " M src/koku/services/membrane.py\n?? tests/test_m2.py\n"

    t0 = time.perf_counter()
    signals = sense_workspace_signals(
        tmp_path,
        "Update k8s ingress in src/koku/services/membrane.py",
        aliases={"k8s": "kubernetes", "tf": "terraform"},
        git_runner=_fake_git,
    )
    assert signals.branch == "feat/m2-plugins"
    assert "src/koku/services/membrane.py" in signals.dirty_files
    assert signals.matched_aliases == (("k8s", "kubernetes"),)

    cards = [
        {"urn": "brain:card-1", "summary": "Always run ruff and mypy strict."},
        {"urn": "prj:card-2", "summary": "Already seen card should dedup."},
    ]
    items = [
        {"urn": "prj:PT-1", "text": "Use ProviderMembrane for all plugin calls.", "ce_prob": 0.91},
        {"urn": "prj:PT-LOW", "text": "Low confidence habit filtered out.", "ce_prob": 0.40},
        {"urn": "prj:PT-HUGE", "text": "x" * 2000, "ce_prob": 0.95},
    ]

    text, delivered, already = render_prewarm(
        signals=signals,
        cards=cards,
        items=items,
        delivered_urns={"prj:card-2"},
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 150.0
    assert (len(text) + 3) // 4 <= PREWARM_TOKEN_CAP
    assert "brain:card-1" in delivered
    assert "prj:PT-1" in delivered
    assert "prj:PT-LOW" not in delivered
    assert "prj:PT-HUGE" not in delivered
    assert already == ["prj:card-2"]
    assert "aliases(k8s=kubernetes)" in text
