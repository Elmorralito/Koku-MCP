"""The one declared policy (ADR-072): every gate by every label, one decision point, the audit.

The expected outcomes below are written out by hand, not read from ``security.policy.LABELS``,
so a change to the policy table fails here until the matrix is changed on purpose.
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import stat
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from koku.cli import _parser as build_parser
from koku.cli import policy as policy_cli
from koku.engine import brain
from koku.engine.errors import EngineError
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.memory import decay, teach
from koku.memory.recall import Query, recall
from koku.memory.settings import memory_settings
from koku.memory.store import MemoryStore
from koku.mining import cli_provider, remote_gate
from koku.model.enums import Sensitivity
from koku.security import policy
from koku.security.policy import Gate
from koku.services.policy import AUDIT_FILE, PolicyService
from koku.sources.base import Boundary, ScanStats
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.vector.embed import HashingEmbedder
from tests.support import NOW, Corpus, build_memory, claude_line, slug

pytestmark = pytest.mark.security

SRC = Path(__file__).resolve().parents[2] / "src" / "koku"
GUARD = teach.Guard(may_store=lambda _text: True, redactor=brain.for_home())

#: label → (remote with --remote, UI shows text, recall without a scope, preserve without
#: opt-in, accepts "correct", accepts "unlink")
MATRIX = {
    Sensitivity.PUBLIC: (True, True, True, True, True, True),
    Sensitivity.INTERNAL: (True, True, True, True, True, True),
    Sensitivity.CONFIDENTIAL: (False, True, True, False, True, True),
    Sensitivity.PERSONAL: (False, True, True, False, True, True),
    Sensitivity.SEALED: (False, False, False, False, False, True),
}


@pytest.mark.parametrize("label", list(Sensitivity))
def test_every_gate_for_every_label(label: Sensitivity) -> None:
    remote, shows, recalls, preserves, corrects, unlinks = MATRIX[label]
    assert policy.remote(label, remote_enabled=True).allowed is remote
    assert policy.remote(label, remote_enabled=False).code == "remote_disabled"
    assert policy.shows_text(label) is shows
    assert policy.recallable(label) is recalls
    assert policy.recallable(label, scopes=frozenset({"me"})) is True
    assert policy.preserve(label, allow_sensitive=False) is preserves
    assert policy.preserve(label, allow_sensitive=True) is True
    assert policy.teach(label, "correct").allowed is corrects
    assert policy.teach(label, "unlink").allowed is unlinks
    assert policy.teach(label, "redo").allowed is (label != Sensitivity.SEALED)  # not an action
    assert policy.teach(label, "undo").allowed is True


def test_an_unknown_label_fails_closed() -> None:
    assert policy.rule("top-secret") == policy.rule(Sensitivity.SEALED)
    assert not policy.shows_text("top-secret")
    assert not policy.remote("", remote_enabled=True).allowed


def test_the_declared_model_clis_are_the_enforced_ones() -> None:
    # ADR-073 enforcement stays in cli_provider; the declaration must never drift from it.
    assert policy.MODEL_CLIS == cli_provider.MODEL_CLIS
    assert policy.describe()["model_clis"] == ["claude", "copilot", "cursor-agent", "gemini"]


def test_the_remote_gate_has_no_label_escape_hatch() -> None:
    assert "allow_labels" not in inspect.signature(remote_gate.authorize_remote).parameters
    for name in ("ClaudeCliClient", "CursorCliClient", "CopilotCliClient", "GeminiCliClient"):
        chat = getattr(cli_provider, name).chat
        assert "allow_labels" not in inspect.signature(chat).parameters, name


def test_no_gate_decides_on_a_label_outside_the_policy() -> None:
    """One decision point: nothing compares a value with the sealed label but the policy."""
    allowed = {SRC / "security" / "policy.py"}
    found: list[str] = []
    for path in SRC.rglob("*.py"):
        if path in allowed:
            continue
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if not isinstance(node, ast.Compare):
                continue
            if isinstance(node.left, ast.Name) and node.left.id == "key":
                continue  # ``params["sealed"]`` is a parameter name (the Me scope), not a label
            sides = [node.left, *node.comparators]
            if any(
                (isinstance(s, ast.Constant) and s.value == "sealed")
                or (isinstance(s, ast.Attribute) and s.attr == "SEALED")
                for s in sides
            ):
                found.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert found == []


@pytest.mark.retention
def test_every_gate_is_described() -> None:
    described = policy.describe()
    assert set(described["labels"]) == {label.value for label in Sensitivity}  # type: ignore[arg-type]
    assert described["retention"]["max_age_days"] == 365  # type: ignore[index]
    assert described["labels"]["sealed"] == {  # type: ignore[index]
        "store": True,
        "recall": "on_request",
        "display": "withheld",
        "teach": ["undo", "unlink"],
        "remote": "never",
        "preserve": "opt_in",
    }
    assert described["model_clis"] == ["claude", "copilot", "cursor-agent", "gemini"]
    assert {g.value for g in Gate} == {
        "store",
        "recall",
        "display",
        "teach",
        "remote",
        "preserve",
        "model_cli",
        "connector",
        "boundary",
        "retention",
    }


# -- the audit: codes and counts only ----------------------------------------------------------


def test_the_audit_holds_codes_and_counts_only(tmp_path: Path) -> None:
    policy.TALLY.drain()
    service = PolicyService(tmp_path)
    secret = "db_password=hunter2-AUDIT-CANARY"
    assert not service.may_store(secret)
    assert service.may_store("plain words")
    policy.shows_text("sealed", n=3)
    with pytest.raises(Exception, match="CTX-SEC-062"):
        cli_provider.require_model_cli("ollama")  # the gate counts its own refusals
    assert service.flush() >= 3
    path = tmp_path / AUDIT_FILE
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    raw = path.read_text("utf-8")
    assert "CANARY" not in raw
    assert "hunter2" not in raw
    rows = [json.loads(line) for line in raw.splitlines()]
    assert all(set(r) == {"day", "gate", "label", "outcome", "code", "n"} for r in rows)
    seen = {(r["gate"], r["outcome"], r["code"]): r["n"] for r in rows}
    assert seen[("store", "deny", "credential_shaped")] == 1
    assert seen[("display", "deny", "withheld")] == 3
    assert seen[("model_cli", "deny", "not_a_model_cli")] == 1
    assert service.flush() == 0  # drained
    audit = service.audit(days=30)["decisions"]
    assert {
        "gate": "display",
        "label": "sealed",
        "outcome": "deny",
        "code": "withheld",
        "n": 3,
    } in (
        audit  # type: ignore[operator]
    )


def test_a_failed_flush_keeps_the_counts(tmp_path: Path) -> None:
    policy.TALLY.drain()
    blocked = tmp_path / "file"
    blocked.write_text("x", encoding="utf-8")
    service = PolicyService(blocked)  # audit/ cannot be created below a file
    policy.count(Gate.STORE, policy.ALLOWED, 2)
    assert service.flush() == 0
    assert policy.TALLY.snapshot()[("store", "-", "allow", "allowed")] == 2
    assert PolicyService().flush() == 0  # no data folder: nothing to write


# -- the read paths an agent uses ---------------------------------------------------------------


@pytest.fixture
def brain_store(store: MemoryStore, corpus: Corpus, adapters: list) -> MemoryStore:
    build_memory(store, corpus, adapters)
    return store


def _seal(store: MemoryStore) -> str:
    pointer = next(p for p in store.pointers() if p.kind == "decision")
    store.env.execute("UPDATE mem_pointers SET sensitivity = 'sealed' WHERE id = ?", [pointer.id])
    return pointer.id


def test_a_sealed_node_never_reaches_an_agent(brain_store: MemoryStore) -> None:
    sealed = _seal(brain_store)
    text = brain_store.pointers(ids=[sealed])[0].text
    body = recall(brain_store, Query("package manager frontend decided", budget=4000), None)
    assert sealed not in json.dumps(body)
    listed = brain.list_pointers(brain_store.env, None, budget=8000)
    assert sealed not in json.dumps(listed)
    got = brain.get_node(brain_store.env, sealed, "evidence")
    assert got == {"id": sealed, "kind": "decision", "withheld": True, "text": ""}
    assert text not in json.dumps(got)


def test_a_sealed_node_accepts_only_undo_and_unlink(brain_store: MemoryStore) -> None:
    sealed = _seal(brain_store)
    draft = teach.Draft(action="correct", node_id=sealed, text="use yarn")
    with pytest.raises(EngineError, match="CTX-TCH-097"):
        teach.preview(brain_store.env, draft, GUARD, when=NOW)
    for action in ("confirm", "deactivate", "annotate"):
        with pytest.raises(EngineError, match="CTX-TCH-097"):
            teach.preview(
                brain_store.env,
                teach.Draft(action=action, node_id=sealed, why="x"),
                GUARD,
                when=NOW,
            )
    other = next(p for p in brain_store.pointers() if p.id != sealed)
    for action, ids in (("link", (other.id, sealed)), ("merge", (other.id, sealed))):
        draft = teach.Draft(action=action, node_id=ids[0], other_id=ids[1], why="x")
        with pytest.raises(EngineError, match="CTX-TCH-097"):  # the sealed end, either side
            teach.preview(brain_store.env, draft, GUARD, when=NOW)
    assert brain.forget(brain_store.env, sealed, "user")["pointers_forgotten"] == 1


def test_derived_text_is_never_labelled_below_its_source(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    from koku.memory.consolidate import consolidate  # noqa: PLC0415
    from koku.memory.ingest import ingest  # noqa: PLC0415
    from koku.redact import Redactor  # noqa: PLC0415

    # A sealed environment: personal data found in a turn must not lower it to "personal".
    ingest(store.env, corpus.root, adapters, redactor=Redactor(), sensitivity="sealed")
    consolidate(store)
    labels = {
        str(r[0])
        for table in ("mem_turns", "mem_episodes", "mem_sessions")
        for r in store.env.execute(f"SELECT DISTINCT sensitivity FROM {table}").fetchall()
    }
    assert labels == {"sealed"}
    assert recall(store, Query("billing email invoice frontend", budget=4000), None)["nodes"] == []
    assert policy.strictest("internal", "personal") == "personal"
    assert policy.strictest("sealed", "personal") == "sealed"
    assert policy.strictest("unknown") == "sealed"


def test_a_sealed_session_and_its_evidence_stay_out_of_reach(brain_store: MemoryStore) -> None:
    session = str(brain_store.env.execute("SELECT min(id) FROM mem_sessions").fetchone()[0])  # type: ignore[index]
    brain_store.env.execute(
        "UPDATE mem_sessions SET sensitivity = 'sealed' WHERE id = ?", [session]
    )
    assert brain.get_node(brain_store.env, session)["withheld"] is True
    brain_store.env.execute("UPDATE mem_turns SET sensitivity = 'sealed'")
    body = recall(brain_store, Query("package manager frontend decided", budget=4000), None)
    assert not any(n.get("evidence_of") for n in body["nodes"])  # type: ignore[union-attr]


def test_a_sealed_turn_is_blank_in_context(brain_store: MemoryStore) -> None:
    session = str(brain_store.env.execute("SELECT min(id) FROM mem_sessions").fetchone()[0])  # type: ignore[index]
    turn = brain_store.turns_of(session)[0]
    brain_store.env.execute("UPDATE mem_turns SET sensitivity = 'sealed' WHERE id = ?", [turn.id])
    assert brain.get_node(brain_store.env, turn.id)["withheld"] is True
    other = next(t for t in brain_store.turns_of(turn.session_id) if t.id != turn.id)
    context = brain.get_node(brain_store.env, other.id, "context")["context"]
    blanked = next(c for c in context if c["id"] == turn.id)  # type: ignore[union-attr]
    assert blanked["text"] == ""


# -- boundary: extra folders by exact match (D4) -------------------------------------------------


def test_an_extra_folder_is_admitted_exactly(tmp_path: Path) -> None:
    root = (tmp_path / "work" / "app").resolve()
    parent = root.parent
    sibling = parent / "other"
    for folder in (root / "src", sibling):
        folder.mkdir(parents=True)
    boundary = Boundary.of(root, (parent,))
    assert boundary.admits(str(root / "src"))
    assert boundary.admits(str(parent))
    assert not boundary.admits(str(sibling))  # a parent never admits its other children
    assert not boundary.admits("")
    assert not Boundary.of(root).admits(str(parent))


def test_sessions_started_in_an_extra_folder_are_ingested(corpus: Corpus) -> None:
    parent = corpus.root.parent
    sibling = parent / "billing"
    sibling.mkdir()
    folder = corpus.claude / slug(parent)
    folder.mkdir()
    lines = [
        claude_line(parent, "s-p", "u1", "user", "2026-11-01T10:00:00Z", "PARENT-WORDS in parent"),
        claude_line(sibling, "s-p", "u2", "user", "2026-11-01T10:01:00Z", "SIBLING-WORDS"),
    ]
    (folder / "s-p.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    adapter = ClaudeCodeAdapter(corpus.claude)
    plain = [t.text for b in adapter.scan(corpus.root, {}, ScanStats()) for t in b.turns]
    assert not any("PARENT-WORDS" in t for t in plain)
    stats = ScanStats()
    texts = [t.text for b in adapter.scan(corpus.root, {}, stats, (parent,)) for t in b.turns]
    assert any("PARENT-WORDS" in t for t in texts)
    assert not any("SIBLING-WORDS" in t for t in texts)
    assert stats.as_dict()["outside_boundary"] >= 1


@pytest.fixture
def engine(tmp_path: Path, corpus: Corpus) -> Iterator[Engine]:
    eng = Engine(
        tmp_path / "data",
        MemoryKeyStore(),
        sources={"claude_code": ClaudeCodeAdapter(corpus.claude)},
        embedder=HashingEmbedder(),
    )
    yield eng
    eng.close()


def test_extra_folders_live_in_the_registry(engine: Engine, corpus: Corpus) -> None:
    env_id = engine.setup(corpus.root, "general", "internal")
    parent = str(corpus.root.parent)
    assert engine.boundary(env_id)["extra_folders"] == []
    assert engine.boundary(env_id, "add", parent)["extra_folders"] == [parent]
    assert engine.boundary(env_id, "add", str(corpus.root / "web"))["unchanged"] is True
    other_root = corpus.root.parent / "other-project"
    (other_root / "src").mkdir(parents=True)
    engine.setup(other_root, "general", "confidential")
    for bad in (
        "relative/path",
        "/",
        str(corpus.root / "missing"),
        str(other_root),
        str(other_root / "src"),
    ):
        with pytest.raises(EngineError, match="CTX-QRY-002"):
            engine.boundary(env_id, "add", bad)
    with pytest.raises(EngineError, match="CTX-QRY-002"):
        engine.boundary(env_id, "rename", parent)
    assert engine.boundary(env_id, "remove", parent)["extra_folders"] == []
    assert not (corpus.root / ".koku" / "config.yaml").exists()  # never a committed file


# -- retention (D5) ----------------------------------------------------------------------------


def test_retention_forgets_whole_sessions_past_the_maximum_age(brain_store: MemoryStore) -> None:
    found = brain_store.env.execute("SELECT count(*) FROM mem_sessions").fetchone()
    sessions = int(found[0]) if found else 0
    later = NOW + timedelta(days=800)
    assert decay.expire(brain_store, 0)[0] == {"sessions_expired": 0}
    assert decay.expire(brain_store, 365, when=NOW)[0]["sessions_expired"] == 0
    first, expired = decay.expire(brain_store, 365, when=later, limit=2)
    assert first["sessions_expired"] == len(expired) == 2  # a few per cycle
    assert first["remaining"] == sessions - 2
    rest, more = decay.expire(brain_store, 365, when=later, limit=sessions)
    assert rest["remaining"] == 0
    assert len(expired) + len(more) == sessions
    left = brain_store.env.execute("SELECT count(*) FROM mem_turns WHERE text <> ''").fetchone()
    assert left == (0,)
    tombstones = brain_store.env.execute("SELECT count(*) FROM mem_tombstones").fetchone()
    assert tombstones is not None
    assert tombstones[0] > 0  # one per raw hash, so repeated identical turns share one
    tx = teach.record_forget(brain_store.env, [*expired, *more], actor="retention")
    entry = teach.log_entry(brain_store.env, tx)
    assert entry is not None
    assert entry["actor"] == "retention"
    assert decay.expire(brain_store, 365, when=later)[1] == []  # once only


def test_retention_stops_when_a_request_waits(brain_store: MemoryStore) -> None:
    later = NOW + timedelta(days=800)
    counts, expired = decay.expire(brain_store, 365, when=later, should_stop=lambda: True)
    assert expired == []
    assert counts["remaining"] > 0


def test_retention_keeps_what_newer_sessions_still_back(brain_store: MemoryStore) -> None:
    pointer = next(p for p in brain_store.pointers() if len(p.evidence) >= 1)
    old_turn = pointer.evidence[0]["node_id"]
    old_session = brain_store.turns([old_turn])[old_turn].session_id
    newer = next(
        t for t in brain_store.turns_of(_other_session(brain_store, old_session)) if t.text
    )
    # The pointer is also backed by a turn of another (newer) session.
    pointer.evidence = [*pointer.evidence, {"node_id": newer.id, "role": "user"}]
    human = brain_store.pointers(ids=[pointer.id])[0]
    with brain_store.env.transaction():
        brain_store.put_pointer(pointer, NOW)
        brain_store.env.execute("UPDATE mem_episodes SET pointer_pass = 'done'")
    decay.forget(brain_store, old_session, "retention", when=NOW, retention=True)
    gone = brain_store.pointers(ids=[pointer.id])[0]
    assert gone.status == "forgotten"  # derived text may quote the expired turn
    queued = brain_store.env.execute(
        "SELECT e.pointer_pass FROM mem_episodes e JOIN mem_turns t ON t.episode_id = e.id "
        "WHERE t.id = ?",
        [newer.id],
    ).fetchone()
    assert queued == (None,)  # the rules run again on the newer episode and rebuild it
    assert human.id == pointer.id


def test_retention_keeps_a_persons_pointer_with_its_newer_evidence(
    brain_store: MemoryStore,
) -> None:
    pointer = next(p for p in brain_store.pointers() if p.evidence)
    old_turn = pointer.evidence[0]["node_id"]
    old_session = brain_store.turns([old_turn])[old_turn].session_id
    newer = next(
        t for t in brain_store.turns_of(_other_session(brain_store, old_session)) if t.text
    )
    pointer.tier = "human"
    pointer.evidence = [*pointer.evidence, {"node_id": newer.id, "role": "user"}]
    with brain_store.env.transaction():
        brain_store.put_pointer(pointer, NOW)
    decay.forget(brain_store, old_session, "retention", when=NOW, retention=True)
    kept = brain_store.pointers(ids=[pointer.id])[0]
    assert kept.status != "forgotten"
    assert kept.text == pointer.text
    cited = {e["node_id"] for e in kept.evidence}
    assert newer.id in cited
    assert old_turn not in cited  # only the expired evidence went
    # A person's forget, unlike retention, still takes the whole pointer.
    decay.forget(brain_store, newer.session_id, "user", when=NOW)
    assert brain_store.pointers(ids=[pointer.id])[0].status == "forgotten"


def _other_session(store: MemoryStore, session: str) -> str:
    row = store.env.execute(
        "SELECT min(session_id) FROM mem_turns WHERE session_id <> ? AND text <> ''", [session]
    ).fetchone()
    assert row is not None
    return str(row[0])


@pytest.mark.retention
def test_a_repo_can_only_lengthen_retention_and_this_machine_decides_the_rest(
    corpus: Corpus, engine: Engine
) -> None:
    assert memory_settings(corpus.root).max_age_days == 365
    config = corpus.root / ".koku" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    for value, expected in (("1", 365), ("30", 365), ("0", 365), ("true", 365), ("400", 400)):
        config.write_text(f"memory:\n  retention:\n    max_age_days: {value}\n", encoding="utf-8")
        assert memory_settings(corpus.root).max_age_days == expected, value
    config.unlink()
    env_id = engine.setup(corpus.root, "general", "internal")
    assert engine.retention(env_id) == {"max_age_days": 365, "set_on_this_machine": False}
    assert engine.retention(env_id, 30)["max_age_days"] == 30
    assert engine.retention(env_id, 0)["max_age_days"] == 0
    with pytest.raises(EngineError, match="CTX-QRY-002"):
        engine.retention(env_id, 7)
    assert engine.retention(env_id, clear=True)["set_on_this_machine"] is False


# -- the command --------------------------------------------------------------------------------


def test_koku_policy_commands(
    engine: Engine, corpus: Corpus, capsys: pytest.CaptureFixture[str]
) -> None:
    engine.setup(corpus.root, "general", "internal")
    parser = build_parser()
    assert policy_cli.run(engine, parser.parse_args(["policy", "show"])) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["policy"]["labels"]["sealed"]["display"] == "withheld"
    assert policy_cli.run(engine, parser.parse_args(["policy", "audit", "--days", "7"])) == 0
    assert json.loads(capsys.readouterr().out)["days"] == 7
    args = ["policy", "boundary", "add", str(corpus.root.parent), "--root", str(corpus.root)]
    assert policy_cli.run(engine, parser.parse_args(args)) == 0
    out = capsys.readouterr().out
    assert json.dumps(str(corpus.root.parent)) in out
    assert "exactly" in out
    with pytest.raises(EngineError, match="CTX-QRY-002"):
        policy_cli.run(
            engine, parser.parse_args(["policy", "boundary", "add", "--root", str(corpus.root)])
        )
    with pytest.raises(EngineError, match="CTX-ENV-001"):
        policy_cli.run(
            engine, parser.parse_args(["policy", "boundary", "list", "--root", "/nowhere"])
        )


def test_the_audit_keeps_one_row_per_day_and_drops_old_days(tmp_path: Path) -> None:
    policy.TALLY.drain()
    service = PolicyService(tmp_path)
    path = tmp_path / AUDIT_FILE
    path.parent.mkdir(parents=True)
    old = {"day": "2020-01-01", "gate": "store", "label": "-", "outcome": "allow"}
    path.write_text(json.dumps({**old, "code": "allowed", "n": 9}) + "\nnot json\n", "utf-8")
    for _ in range(2):
        policy.count(Gate.STORE, policy.ALLOWED, 2)
        assert service.flush() == 1
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    assert len(rows) == 1  # the 2020 row aged out, the bad line was dropped, today's merged
    assert rows[0]["n"] == 4
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    policy.count(Gate.STORE, policy.ALLOWED)
    assert service.flush(force=False) == 0  # the tick waits for FLUSH_SECONDS
    assert policy.TALLY.snapshot()  # still counted, not lost


def test_a_damaged_audit_file_loses_no_counts_and_never_raises(tmp_path: Path) -> None:
    policy.TALLY.drain()
    service = PolicyService(tmp_path)
    path = tmp_path / AUDIT_FILE
    path.parent.mkdir(parents=True, mode=0o755)
    good = {"day": "2099-01-01", "gate": "store", "label": "-", "outcome": "allow", "n": 1}
    path.write_bytes(
        json.dumps(good).encode()  # no "code": skipped, not fatal
        + b"\n\xff\xfe not utf-8\n"
        + json.dumps({**good, "code": "allowed", "n": "x"}).encode()
        + b"\n"
    )
    (path.parent / "policy.jsonl.tmp").symlink_to(tmp_path / "elsewhere")
    policy.count(Gate.STORE, policy.ALLOWED, 3)
    assert service.audit(days=1)["decisions"][0]["n"] == 3  # type: ignore[index]
    assert service.flush() == 1
    assert not (tmp_path / "elsewhere").exists()  # the planted link was not written through
    if os.name != "nt":
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700  # tightened, not just created
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    assert [r["n"] for r in rows] == [3]


def test_audit_days_count_today_as_the_first_day(tmp_path: Path) -> None:
    from datetime import UTC, datetime  # noqa: PLC0415

    policy.TALLY.drain()
    service = PolicyService(tmp_path)
    path = tmp_path / AUDIT_FILE
    path.parent.mkdir(parents=True)
    yesterday = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
    row = {"day": yesterday, "gate": "store", "label": "-", "outcome": "allow", "code": "allowed"}
    path.write_text(json.dumps({**row, "n": 5}) + "\n", "utf-8")
    assert service.audit(days=1)["decisions"] == []
    assert service.audit(days=2)["decisions"][0]["n"] == 5  # type: ignore[index]
