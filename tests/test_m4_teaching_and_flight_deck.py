"""Offline M4 verification: Teaching Loop v2, synchronous learn, and Flight Deck Control Plane."""

from __future__ import annotations

import gzip
import http.client
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from koku.cli.ui_server import CSP, FlightDeckServer
from koku.engine.errors import EngineError
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.memory import candidates as mem_candidates
from koku.memory import teach as mem_teach
from koku.memory.store import Episode, MemoryStore, Pointer, StoredTurn
from koku.redact.redactor import for_home
from koku.security.keys import generate_data_key
from koku.storage.environment import EnvironmentFile
from koku.vector.embed import HashingEmbedder

UI_DIST = Path(__file__).resolve().parents[1] / "src" / "koku" / "ui_dist"


def _http_json(
    port: int,
    method: str,
    path: str,
    *,
    body: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req_headers = {"Host": f"127.0.0.1:{port}", "Connection": "close"}
    if headers:
        req_headers.update(headers)
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=payload, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, raw
    finally:
        conn.close()


# -- 1. Teaching Loop v2: VoI boosts + 3 new token/personalization triggers ------------------


def test_teaching_v2_triggers_and_voi_boosts(tmp_path: Path) -> None:
    env = EnvironmentFile.create(tmp_path / "teach_v2.duckdb", generate_data_key())
    try:
        store = MemoryStore(env)
        now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

        # Create 3 sessions across 2 different agent sources (claude_code + cursor).
        for idx, src in enumerate(("claude_code", "cursor", "claude_code"), start=1):
            sid = f"sess-{idx}"
            store.put_session(
                sid,
                source=src,
                external_id=f"ext-{idx}",
                cwd=str(tmp_path),
                branch="main",
                title=f"Session {idx}",
                sensitivity="internal",
                when=now,
            )
            store.put_turns(
                [
                    StoredTurn(
                        id=f"TU-{idx}",
                        session_id=sid,
                        role="user",
                        kind="message",
                        text="Check PGBOUNCER pooling settings before deploy",
                        redactions={},
                        raw_hash=f"rh-{idx}",
                        locator={},
                        at=now,
                        files=(),
                        tool="",
                        sensitivity="internal",
                    )
                ],
                now,
            )
            store.put_episodes(
                sid,
                [
                    Episode(
                        id=f"EP-{idx}",
                        session_id=sid,
                        first_seq=0,
                        last_seq=0,
                        started_at=now,
                        ended_at=now,
                        title=f"Ep {idx}",
                        summary="Read arch doc",
                        files=("docs/architecture.md",),
                        sensitivity="internal",
                    )
                ],
                now,
            )
            env.execute(
                "INSERT INTO mem_links (src_id, dst_id, link_type, weight, basis, created_at) "
                "VALUES (?, 'path:docs/architecture.md', 'touched', 1.0, '{}', ?)",
                [f"EP-{idx}", now.replace(tzinfo=None)],
            )

        # Add a non-human correction pointer so cross_agent_correction fires.
        store.put_pointer(
            Pointer(
                id="PT-corr-1",
                kind="correction",
                subject="tests",
                text="Always pass NO_PROXY=127.0.0.1 in loopback tests",
                polarity="prefer",
                strength=0.8,
                trust=0.8,
                tier="T1",
                model="rules",
                prompt_version="v1",
                evidence=[{"node_id": "TU-2", "session": "sess-2", "role": "user"}],
                key_hash="kh-corr-1",
                valid_from=now,
                reinforced_at=now,
                created_at=now,
            ),
            now,
        )

        base = mem_candidates.collect(store, when=now, active_project=False)
        boosted = mem_candidates.collect(store, when=now, active_project=True)
        reasons = {c.reason for c in base}
        assert {"recurring_shorthand", "repeated_doc_reread", "cross_agent_correction"} <= reasons

        # Active project multiplies VoI score by ACTIVE_PROJECT_BOOST (1.6x).
        base_map = {(c.reason, c.nodes[0]["id"]): c.score for c in base if c.nodes}
        boost_map = {(c.reason, c.nodes[0]["id"]): c.score for c in boosted if c.nodes}
        for key, b_score in base_map.items():
            assert (
                abs(boost_map[key] - round(b_score * mem_candidates.ACTIVE_PROJECT_BOOST, 4)) < 0.01
            )

        # Distilling a Context Card for path:docs/architecture.md resolves repeated_doc_reread!
        card = mem_teach.distill_context_card(
            store,
            card_id="card-arch",
            card_kind="doc_digest",
            scope_id="prj-demo",
            summary="Architecture summary: 3-tier encrypted vaults.",
            source_urns=["path:docs/architecture.md"],
            redactor=for_home(),
            when=now,
        )
        assert card["token_est"] > 0
        after_card = mem_candidates.collect(store, when=now, reasons=("repeated_doc_reread",))
        assert after_card == []
    finally:
        env.close()


# -- 2. Proactive teach.learn() synchronous embed & secret refusal ---------------------------


def test_proactive_learn_synchronous_embed_and_secret_refusal(tmp_path: Path) -> None:
    env = EnvironmentFile.create(tmp_path / "learn.duckdb", generate_data_key())
    try:
        store = MemoryStore(env)
        embedder = HashingEmbedder()
        redactor = for_home()

        res = mem_teach.learn(
            store,
            summary="Use strict mypy across all koku packages.",
            detail="CI fails on any untyped public function.",
            kind="preference",
            embedder=embedder,
            redactor=redactor,
        )
        assert res["embedded"] is True
        assert res["trust"] == mem_teach.LEARN_TRUST
        assert str(res["tx_id"]).startswith("TX-")

        # Vector is synchronously stored in mem_vectors immediately after learn().
        vec_row = env.execute(
            "SELECT count(*) FROM mem_vectors WHERE node_id = ?", [res["id"]]
        ).fetchone()
        assert vec_row is not None
        assert int(vec_row[0]) == 1

        # Credential-shaped text is rejected fail-closed with CTX-TCH-091.
        with pytest.raises(EngineError) as exc:
            mem_teach.learn(
                store,
                summary="Use token ghp_abcdefghijklmnopqrstuvwxyz1234567890",
                embedder=embedder,
                redactor=redactor,
            )
        assert exc.value.code == "CTX-TCH-091"
    finally:
        env.close()


# -- 3. UI bundle budget (<= 15 KB gzip) & zero innerHTML XSS gate ---------------------------


def test_flight_deck_ui_bundle_size_and_xss_safety() -> None:
    js_bytes = (UI_DIST / "app.js").read_bytes()
    css_bytes = (UI_DIST / "app.css").read_bytes()
    html_text = (UI_DIST / "index.html").read_text(encoding="utf-8")

    gz_js = gzip.compress(js_bytes)
    assert len(gz_js) <= 15 * 1024
    assert len(gzip.compress(css_bytes)) <= 10 * 1024

    js_text = js_bytes.decode("utf-8")
    for forbidden in ("innerHTML", "outerHTML", "document.write", "eval("):
        assert forbidden not in js_text
    assert '<script src="/app.js"' in html_text
    assert "http://" not in html_text
    assert "https://" not in html_text


# -- 4. Loopback Flight Deck security suite & 5-view Control Plane API smoke test ------------


def test_flight_deck_security_and_all_five_control_plane_views(tmp_path: Path) -> None:
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    vaults_dir = tmp_path / "data" / "vaults"
    vaults_dir.mkdir(parents=True, exist_ok=True)
    for vid, kind, parent in (
        ("brain", "brain", None),
        ("ws-acme", "workspace", None),
        ("prj-api", "project", "ws-acme"),
        ("prj-fe", "project", "ws-acme"),
    ):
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

    # Seed workspace steps, cross-project dep, agent, approval, and token metrics.
    orch = eng.services.orchestration
    p1 = orch.create_project("prj-api", name="API", goal="Ship v2")
    s1 = orch.create_stage("prj-api", project_id=str(p1["id"]), seq_order=1, name="Build")
    w1 = orch.create_work_item("prj-api", stage_id=str(s1["id"]), title="Core")
    orch.create_step(
        "prj-api", work_item_id=str(w1["id"]), seq_order=1, title="API", step_id="STP-1"
    )

    p2 = orch.create_project("prj-fe", name="FE", goal="Ship UI")
    s2 = orch.create_stage("prj-fe", project_id=str(p2["id"]), seq_order=1, name="Build")
    w2 = orch.create_work_item("prj-fe", stage_id=str(s2["id"]), title="UI")
    orch.create_step("prj-fe", work_item_id=str(w2["id"]), seq_order=1, title="FE", step_id="STP-2")
    orch.add_edge("prj-fe", src_step_id="STP-2", dst_step_id="prj:prj-api:STP-1")

    _agent, raw_tok = eng.services.authz.register_agent(
        "claude_code", display_name="Claude Code", host_kind="claude_code"
    )
    apr = eng.services.authz.request_approval(
        agent_id="claude_code",
        kind="connector_read",
        vault_id="prj-api",
        payload={"scope_kind": "connector", "scope_id": "cli_gh", "capability": "read"},
    )
    eng.services.handles.registry.record_token_economy(
        day="2026-06-01",
        agent_id="claude_code",
        vault_id="prj-api",
        queries=10,
        hits=9,
        tokens_delivered=2500,
        dedup_saved=1500,
        cutoff_saved=1000,
    )

    srv = FlightDeckServer(eng)
    srv.start()
    try:
        # Security 1: Host allowlist & Origin check & OPTIONS -> 403
        st_host, _, _ = _http_json(srv.port, "GET", "/", headers={"Host": "evil.example"})
        assert st_host == 403
        st_org, _, _ = _http_json(
            srv.port, "GET", "/", headers={"Origin": "https://attacker.example"}
        )
        assert st_org == 403
        st_opt, _, _ = _http_json(srv.port, "OPTIONS", "/api/workspaces")
        assert st_opt == 403

        # Security 2: Static assets carry strict CSP + no-store
        st_html, h_html, _ = _http_json(srv.port, "GET", "/workspaces/ws-acme")
        assert st_html == 200
        assert h_html["content-security-policy"] == CSP
        assert h_html["cache-control"] == "no-store"

        # Security 3: Single-use launch key exchange (second use fails 401!)
        st_unauth, _, _ = _http_json(srv.port, "GET", "/api/workspaces")
        assert st_unauth == 401
        st_s1, _, raw_s1 = _http_json(
            srv.port, "POST", "/api/session", body={"key": srv.launch_key}
        )
        assert st_s1 == 200
        token = str(json.loads(raw_s1)["token"])
        st_s2, _, _ = _http_json(srv.port, "POST", "/api/session", body={"key": srv.launch_key})
        assert st_s2 == 401
        auth = {"X-Hive-Token": token}

        # View 1: /workspaces/:id Cockpit & profile switch
        st, _, raw = _http_json(
            srv.port, "POST", "/api/workspaces/ws-acme/activate", body={}, headers=auth
        )
        assert st == 200
        st, _, raw = _http_json(srv.port, "GET", "/api/workspaces/ws-acme/cockpit", headers=auth)
        assert st == 200
        cockpit = json.loads(raw)
        assert cockpit["active"] is True
        assert len(cockpit["projects"]) == 2
        assert len(cockpit["cross_deps"]) == 1

        # View 2: /projects/:id Board & step transition
        st, _, raw = _http_json(srv.port, "GET", "/api/orch/prj-api/board", headers=auth)
        assert st == 200
        assert json.loads(raw)["ready_steps"][0]["id"] == "STP-1"
        st, _, _ = _http_json(
            srv.port,
            "POST",
            "/api/orch/steps/STP-1/transition",
            body={"project_id": "prj-api", "outcome": "done", "summary": "Finished API"},
            headers=auth,
        )
        assert st == 200

        # View 3: /graph Explorer
        st, _, raw = _http_json(
            srv.port, "GET", "/api/graph/combined?project_id=prj-api", headers=auth
        )
        assert st == 200
        assert any(n["id"] == "STP-1" for n in json.loads(raw)["nodes"])

        # View 4: /inbox Approvals, Quick-Learn & Doc-to-Card Distill
        st, _, raw = _http_json(srv.port, "GET", "/api/inbox?project_id=prj-api", headers=auth)
        assert st == 200
        assert json.loads(raw)["approvals"][0]["approval_id"] == apr.approval_id
        st, _, raw = _http_json(
            srv.port,
            "POST",
            "/api/authz/resolve",
            body={"approval_id": apr.approval_id, "approved": True, "share_with_hive": True},
            headers=auth,
        )
        assert st == 200
        grant_id = str(json.loads(raw)["grant_id"])

        st, _, raw = _http_json(
            srv.port,
            "POST",
            "/api/learn",
            body={"vault_id": "prj-api", "summary": "API responses always include request_id."},
            headers=auth,
        )
        assert st == 200
        assert json.loads(raw)["embedded"] is True

        st, _, raw = _http_json(
            srv.port,
            "POST",
            "/api/cards/distill",
            body={
                "vault_id": "prj-api",
                "card_id": "card-api",
                "summary": "API overview card.",
            },
            headers=auth,
        )
        assert st == 200

        # View 5: /connections Agents (no tokens leaked!), Grants, Revoke & Token Economy ROI
        st, _, raw = _http_json(srv.port, "GET", "/api/agents", headers=auth)
        assert st == 200
        assert raw_tok.encode() not in raw
        assert b"token_hash" not in raw

        st, _, raw = _http_json(srv.port, "GET", "/api/metrics/tokens", headers=auth)
        assert st == 200
        metrics = json.loads(raw)
        assert metrics["hit_rate"] == 0.9
        assert metrics["savings_pct"] == 50.0

        st, _, raw = _http_json(srv.port, "DELETE", f"/api/authz/grants/{grant_id}", headers=auth)
        assert st == 200
        assert json.loads(raw)["revoked"] is True

        # Reactive EventBus endpoint (IDs & counts only)
        st, _, raw = _http_json(srv.port, "GET", "/api/events?after=0&timeout=0", headers=auth)
        assert st == 200
        assert len(json.loads(raw)["events"]) >= 1
    finally:
        srv.close()
        eng.close()
