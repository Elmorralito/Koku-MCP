"""v1 statement engine: setup, sync, query plans, recorded statements, session cards, daemon."""

import io
import json
import os
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from koku.cli import hook
from koku.cli import main as cli_main
from koku.engine import daemon
from koku.engine.client import SocketClient
from koku.engine.errors import EngineError
from koku.engine.ipc import EngineServer
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.graph.build import link_environment
from koku.mining.markdown import mine_markdown, persist_markdown_mine
from koku.model import (
    Concept,
    Edge,
    EdgeType,
    Sensitivity,
    StatementStatus,
    StatementType,
    concept_id,
)
from koku.retrieval import QueryError, Verdict, plan_version, run_plan
from koku.security.keys import DataKey
from koku.storage import EnvironmentFile
from koku.storage.repos import AssetRepo, ConceptRepo, EdgeRepo, StatementRepo
from tests.v1.conftest import make_asset, make_statement


def test_engine_setup_query_record_socket_and_rejected_sources(tmp_path: Path) -> None:
    keys = MemoryKeyStore()
    engine = Engine(tmp_path / "data", keys)
    root = tmp_path / "proj"
    root.mkdir()
    doc = root / "policy.md"
    doc.write_text("| Approver | Limit |\n| --- | --- |\n| Director | 5000 |\n", encoding="utf-8")
    try:
        env_id = engine.setup(root, "finance", "internal")
        assert engine.setup(root, "finance", "internal") == env_id
        assert engine.mine_path(env_id, doc) == 1
        status = engine.status(env_id)
        assert status["assets"] == 1
        assert status["statements"] == 1
        assert status["unmined"] == []
        resolved = engine.resolve(root)
        assert resolved == env_id
        pack = engine.query(env_id, "define", {"term": "Approver"}, 400)
        assert pack["verdict"] == "INSUFFICIENT"
        asset_uri = doc.resolve().as_posix()
        stored = engine.record(
            env_id, "Directors sign up to 5000", "| Director | 5000 |", asset_uri, "environment"
        )
        assert stored["result_type"] == "stored"
        with pytest.raises(EngineError, match="CTX-QRY-002"):
            engine.record(
                env_id, "Directors sign up to 5000", "| Director | 5000 |", asset_uri, "session"
            )
        made_up = engine.record(
            env_id, "Director signs", "Director signs", asset_uri, "environment"
        )
        assert made_up["result_type"] == "rejected"
        unknown = engine.record(env_id, "missing", "missing quote", "no/such.md", "environment")
        assert unknown == {
            "result_type": "rejected",
            "code": "CTX-REC-030",
            "reason": "asset_unknown",
        }
        view = engine.get_statement(env_id, str(stored["id"]), "evidence")
        assert view["text"] == "Directors sign up to 5000"
        body = engine.environment_map(env_id)
        assert "created_at" not in body
        # macOS rejects AF_UNIX paths longer than 104 bytes; pytest's tmp is longer.
        socket_path = Path(f"/tmp/koku-{os.getpid()}.sock")
        server = EngineServer(engine, socket_path)
        server.start()
        try:
            assert (socket_path.stat().st_mode & 0o777) == 0o600
            client = SocketClient(socket_path)
            remote = client.status(env_id)
            assert remote["statements"] == 2
            assert client.resolve(root) == env_id
        finally:
            server.close()
            socket_path.unlink(missing_ok=True)
    finally:
        engine.close()

    # Code is indexed, not mined; unsupported or unparseable sources are refused.
    engine = Engine(tmp_path / "data-sources", MemoryKeyStore())
    root = tmp_path / "sources"
    root.mkdir()
    code = root / "fee.py"
    code.write_text("def cost():\n    return 1\n", encoding="utf-8")
    sheet = root / "book.bin"
    sheet.write_bytes(b"not really")
    scalar = root / "values.yaml"
    scalar.write_text("just a string\n", encoding="utf-8")
    try:
        env_id = engine.setup(root, "finance", "internal")
        assert engine.mine_path(env_id, code) == 0
        with pytest.raises(EngineError, match="CTX-MIN-043"):
            engine.mine_path(env_id, sheet)
        with pytest.raises(EngineError, match="CTX-MIN-041"):
            engine.mine_path(env_id, scalar)
    finally:
        engine.close()


_TABLE = "| Approver | Limit |\n| --- | --- |\n| Director | 5000 |\n"


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    handle = Engine(tmp_path / "data", MemoryKeyStore())
    try:
        yield handle
    finally:
        handle.close()


@pytest.fixture
def short_socket() -> Iterator[Path]:
    # macOS rejects AF_UNIX paths longer than 104 bytes; pytest's tmp is longer.
    path = Path(f"/tmp/koku-w-{os.getpid()}-{time.monotonic_ns()}.sock")
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def _vendors(engine: Engine, tmp_path: Path) -> tuple[str, Path]:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "vendors.csv").write_text("Vendor,Status\nGlobex,Suspended\n", encoding="utf-8")
    env_id = engine.setup(root, "finance", "internal")
    assert engine.sync(env_id)["mined"] == 1
    return env_id, root


def test_record_rejects_quotes_missing_from_the_asset_and_credentials(
    engine: Engine, tmp_path: Path
) -> None:
    env_id, _root = _vendors(engine, tmp_path)
    made_up = engine.record(
        env_id,
        "Interns may approve any amount",
        "interns can approve unlimited amounts",
        "vendors.csv",
        "environment",
    )
    assert made_up == {
        "result_type": "rejected",
        "code": "CTX-REC-030",
        "reason": "quote_not_found",
    }
    for text, quote in (
        ("Use api_token: 3f9c1e to reach the vendor portal", "Globex,Suspended"),
        ("Globex is suspended", "db_password=hunter2"),
    ):
        rejected = engine.record(env_id, text, quote, "vendors.csv", "environment")
        assert rejected["reason"] == "secret_like"
    assert engine.status(env_id)["statements"] == 1


def test_daemon_serves_the_cli_and_refuses_a_second_instance(
    tmp_path: Path, short_socket: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "policy.md").write_text(_TABLE, encoding="utf-8")
    engine = Engine(tmp_path / "data", MemoryKeyStore())
    stop = threading.Event()
    worker = threading.Thread(
        target=daemon.run,
        args=(engine, short_socket, stop),
        kwargs={"poll_seconds": 0.05, "idle_seconds": 0.0},
    )
    worker.start()
    try:
        client = SocketClient(short_socket)
        deadline = time.monotonic() + 5
        while not client.ping() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert client.ping()
        with pytest.raises(EngineError, match="CTX-ENG-001"):
            daemon.run(engine, short_socket, threading.Event())
        env_id = client.setup(root, "finance", "internal")
        deadline = time.monotonic() + 10
        # A status call holds background work off while it runs (ADR-022): poll slowly.
        while client.status(env_id)["statements"] == 0 and time.monotonic() < deadline:
            time.sleep(0.3)
        assert client.status(env_id)["statements"] == 1
        assert client.refresh(env_id)["mined"] == 0

        monkeypatch.setenv("KOKU_SOCKET", str(short_socket))
        monkeypatch.setenv("KOKU_DATA_DIR", str(tmp_path / "other"))
        monkeypatch.setenv("KOKU_MASTER_KEY", "ab" * 32)
        assert cli_main(["engine"]) == 2
        assert cli_main(["mine", "--root", str(root)]) == 0
        assert cli_main(["query", "why", "--text", "Director", "--root", str(root)]) == 0
    finally:
        stop.set()
        worker.join(timeout=5)
        engine.close()
    assert not short_socket.exists()
    assert not SocketClient(short_socket).ping()
    assert not daemon.socket_answers(short_socket)


WHEN = datetime(2026, 10, 22, 15, 0, tzinfo=UTC)


def test_define_packs_the_matching_fact_asks_between_two_and_skips_roots(
    env: EnvironmentFile, tmp_path: Path, data_key: DataKey
) -> None:
    assert plan_version("define") == 4
    assert plan_version("why") == 4
    assert plan_version("modify") == 6
    with pytest.raises(QueryError, match="CTX-PLN-001"):
        run_plan(env, "compare", {})

    text = "| Approver | Limit |\n| --- | --- |\n| Director | 5000 |\n"
    mine = mine_markdown(
        text,
        uri="docs/policy.md",
        domain="finance",
        sensitivity=Sensitivity.INTERNAL,
        extracted_at=WHEN,
    )
    persist_markdown_mine(env, mine)
    ConceptRepo(env).upsert_concept(Concept(id=concept_id("Director"), name="Director"))
    link_environment(env, created_at=WHEN)
    pack = run_plan(env, "define", {"term": "Director"})
    assert pack.sufficiency.verdict is Verdict.SUFFICIENT
    assert pack.nodes[0].text == "Director / Limit: 5000"
    assert pack.nodes[0].evidence_uri == f"ctx://evidence/{pack.nodes[0].id}"
    assert "5000" in pack.render()
    rendered = repr(pack)
    assert "Pack(" in rendered
    assert "5000" not in rendered

    with EnvironmentFile.create(tmp_path / "two.duckdb", data_key) as two:
        ConceptRepo(two).upsert_concept(Concept(id="C-one", name="Approver"))
        ConceptRepo(two).upsert_concept(Concept(id="C-two", name="Approver"))
        pack = run_plan(two, "define", {"term": "Approver"})
        assert pack.result_type == "input_required"
        assert pack.form is not None
        assert pack.form["concept_ids"] == ["C-one", "C-two"]
        state = pack.form["requestState"]
        assert isinstance(state, str)
        assert state.startswith("Q-")

    with EnvironmentFile.create(tmp_path / "root.duckdb", data_key) as rooted:
        ConceptRepo(rooted).upsert_concept(Concept(id="C-root", name="Approver", is_root=True))
        pack = run_plan(rooted, "define", {"term": "Approver"})
        assert pack.sufficiency.verdict is Verdict.INSUFFICIENT
        assert "no concept matches" in pack.absence


def test_why_and_modify_say_when_the_context_is_incomplete(
    env: EnvironmentFile, tmp_path: Path, data_key: DataKey
) -> None:
    # why includes the statement a newer one superseded.
    asset = make_asset("docs/why.md")
    AssetRepo(env).upsert_asset(asset)
    older = make_statement(asset, "limit was 1000", id="S-older00001", trust=0.8)
    newer = make_statement(asset, "limit is 5000", id="S-newer00001", trust=0.8)
    StatementRepo(env).insert_statement(older)
    StatementRepo(env).insert_statement(newer)
    EdgeRepo(env).add_edge(Edge(newer.id, older.id, EdgeType.SUPERSEDES, created_at=WHEN))
    StatementRepo(env).set_status(older.id, StatementStatus.SUPERSEDED)
    pack = run_plan(env, "why", {"id": newer.id})
    ids = {node.id for node in pack.nodes}
    assert newer.id in ids
    assert older.id in ids

    # why without a concept is never sufficient.
    with EnvironmentFile.create(tmp_path / "no-concept.duckdb", data_key) as bare:
        asset = make_asset("docs/approvals.md")
        AssetRepo(bare).upsert_asset(asset)
        for statement in (
            make_statement(asset, "approvals.second_approver_threshold: 5000", id="S-config00001"),
            make_statement(
                asset,
                "Amounts above the remaining budget require a second approver",
                id="S-decide00001",
                type=StatementType.DECISION,
            ),
        ):
            StatementRepo(bare).insert_statement(statement)
        pack = run_plan(bare, "why", {"query": "second approver"})
        assert pack.nodes
        assert pack.coverage == 0.0
        assert pack.sufficiency.verdict is Verdict.INSUFFICIENT
        assert "the seed is about no concept, so completeness cannot be checked" in pack.absence

    # why coverage counts every statement about the seed's concept.
    with EnvironmentFile.create(tmp_path / "coverage.duckdb", data_key) as covered:
        asset = make_asset("docs/why.md")
        AssetRepo(covered).upsert_asset(asset)
        concept = Concept(concept_id("Threshold"), "Threshold")
        ConceptRepo(covered).upsert_concept(concept)
        rule = make_statement(
            asset, "Threshold is 5000", id="S-rule0000001", type=StatementType.RULE
        )
        reason = make_statement(
            asset, "Threshold was raised for audit", id="S-dec00000001", type=StatementType.DECISION
        )
        for statement in (rule, reason):
            StatementRepo(covered).insert_statement(statement)
            EdgeRepo(covered).add_edge(
                Edge(statement.id, concept.id, EdgeType.ABOUT, created_at=WHEN)
            )
        full = run_plan(covered, "why", {"id": rule.id})
        assert {node.id for node in full.nodes} == {rule.id, reason.id}
        assert full.sufficiency.verdict is Verdict.SUFFICIENT
        near = run_plan(covered, "why", {"id": rule.id, "max_depth": "1"})
        assert near.coverage == 0.5
        assert near.sufficiency.verdict is Verdict.INSUFFICIENT

    # modify keeps to the plan's types and ranks the anchor's own rules ahead of neighbours.
    with EnvironmentFile.create(tmp_path / "ranking.duckdb", data_key) as ranked:
        asset = make_asset("src/pay.py")
        other = make_asset("docs/glossary.md")
        AssetRepo(ranked).upsert_asset(asset)
        AssetRepo(ranked).upsert_asset(other)
        concept = Concept(concept_id("Payment"), "Payment")
        ConceptRepo(ranked).upsert_concept(concept)
        own = make_statement(asset, "own rule", id="S-own00000001", type=StatementType.RULE)
        decision = make_statement(
            other, "neighbour decision", id="S-dec00000002", type=StatementType.DECISION, trust=0.95
        )
        definition = make_statement(
            other, "neighbour definition", id="S-def00000001", type=StatementType.DEFINITION
        )
        for statement in (own, decision, definition):
            StatementRepo(ranked).insert_statement(statement)
            EdgeRepo(ranked).add_edge(
                Edge(statement.id, concept.id, EdgeType.ABOUT, created_at=WHEN)
            )
        EdgeRepo(ranked).add_edge(Edge(asset.id, own.id, EdgeType.CONTAINS, created_at=WHEN))
        pack = run_plan(ranked, "modify", {"anchor": "src/pay.py"})
        assert [node.id for node in pack.nodes] == [own.id, decision.id]

    # modify is insufficient when a rule is stale.
    with EnvironmentFile.create(tmp_path / "stale.duckdb", data_key) as staled:
        asset = make_asset("src/app.py")
        AssetRepo(staled).upsert_asset(asset)
        live = make_statement(asset, "live rule", id="S-live0000001", type=StatementType.RULE)
        stale = make_statement(asset, "old rule", id="S-stale000001", type=StatementType.RULE)
        StatementRepo(staled).insert_statement(live)
        StatementRepo(staled).insert_statement(stale)
        StatementRepo(staled).set_status(stale.id, StatementStatus.STALE)
        for statement in (live, stale):
            EdgeRepo(staled).add_edge(
                Edge(asset.id, statement.id, EdgeType.CONTAINS, created_at=WHEN)
            )
        pack = run_plan(staled, "modify", {"anchor": "src/app.py#missing"})
        assert pack.sufficiency.verdict is Verdict.INSUFFICIENT
        assert any("stale" in reason for reason in pack.sufficiency.reasons)
        assert "symbol is not in the asset index" in pack.warnings


DECISION = "Refunds above 2,000 USD need a second approver from finance."


PINNED = "PR #57 must not merge before the ledger migration."


@pytest.fixture
def rig(tmp_path: Path) -> tuple[Engine, str, Path]:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "notes.md").write_text("# Notes\n\nNothing here.\n", encoding="utf-8")
    engine = Engine(tmp_path / "data", MemoryKeyStore())
    env_id = engine.setup(root, "general", "internal")
    engine.refresh(env_id)
    return engine, env_id, root


def _hook(engine: Engine, event: str, **payload: object) -> str:
    out = io.StringIO()
    code = hook.run([event], io.StringIO(json.dumps(payload)), out, client=engine)
    assert code == 0
    return out.getvalue()


def test_an_item_survives_compaction_through_the_hooks(
    rig: tuple[Engine, str, Path], tmp_path: Path
) -> None:
    engine, env_id, root = rig
    try:
        for kind, text in (("decision", DECISION), ("pinned", PINNED)):
            stored = engine.record(env_id, text, "", "", "session", kind=kind, session_id="a")
            assert stored["result_type"] == "stored"
        engine.record(
            env_id, "Another agent's note.", "", "", "session", kind="open", session_id="b"
        )
        transcript = tmp_path / "t.jsonl"
        transcript.write_text(
            json.dumps({"input": {"text": DECISION, "kind": "decision"}})
            + "\n"
            + json.dumps({"input": {"text": PINNED}})
            + "\n",
            encoding="utf-8",
        )
        assert (
            _hook(
                engine,
                "PreCompact",
                session_id="cc1",
                cwd=str(root),
                transcript_path=str(transcript),
            )
            == ""
        )
        out = _hook(engine, "SessionStart", session_id="cc1", cwd=str(root), source="compact")
        context = json.loads(out)["hookSpecificOutput"]
        assert context["hookEventName"] == "SessionStart"
        assert DECISION in context["additionalContext"]
        assert PINNED in context["additionalContext"]
        assert "Another agent" not in context["additionalContext"]
        # The compacted session may come back under a new id: the latest claimed one is used.
        again = _hook(engine, "SessionStart", session_id="cc2", cwd=str(root), source="resume")
        assert DECISION in json.loads(again)["hookSpecificOutput"]["additionalContext"]
        assert (
            _hook(engine, "SessionStart", session_id="cc1", cwd=str(root), source="startup") == ""
        )
    finally:
        engine.close()


def test_session_items_never_reach_a_search_or_a_pack(rig: tuple[Engine, str, Path]) -> None:
    engine, env_id, _root = rig
    try:
        engine.record(env_id, DECISION, "", "", "session", kind="decision", session_id="a")
        pack = engine.query(env_id, "why", {"query": "second approver finance"}, 1500)
        assert "second approver" not in json.dumps(pack)
    finally:
        engine.close()
