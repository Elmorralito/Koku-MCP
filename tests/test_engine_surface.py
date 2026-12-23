"""Characterization tests for the engine surface.

They pin what the engine does today through its public API and the IPC dispatcher, for the
paths that had no test before the service-layer refactor: relocation, purge, the Me node,
hook pushes, replay, origins, preserve, remote resolvers, pointer runs and release. The
refactor must keep every assertion here unchanged.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from koku.engine import ipc
from koku.engine.client import API_VERSION
from koku.engine.errors import EngineError
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.resolvers.adapter import Adapter, RemoteError
from koku.resolvers.spec import DEFAULTS
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.vector.embed import HashingEmbedder
from tests.support import Corpus

POLICY = "| Approver | Limit |\n| --- | --- |\n| Director | 5000 |\n"


class _FakeJira:
    """A connector that answers ``getJiraIssue`` from memory; no process, no network."""

    def __init__(self) -> None:
        self.calls = 0

    def call(self, tool: str, arguments: Mapping[str, object]) -> object:
        self.calls += 1
        if tool != "getJiraIssue" or arguments.get("issueIdOrKey") != "ABC-1":
            raise RemoteError("CTX-RES-050")
        return {
            "fields": {
                "updated": "2026-11-01T10:00:00Z",
                "summary": "Approval limits",
                "description": "Directors approve purchases up to 5000.",
            }
        }

    def close(self) -> None:
        """Nothing to stop."""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "policy.md").write_text(POLICY, encoding="utf-8")
    return root


@pytest.fixture
def engine(tmp_path: Path, corpus: Corpus) -> Iterator[Engine]:
    eng = Engine(
        tmp_path / "data",
        MemoryKeyStore(),
        remotes={"jira": Adapter(DEFAULTS["jira"], _FakeJira())},
        sources={"claude_code": ClaudeCodeAdapter(corpus.claude)},
        embedder=HashingEmbedder(),
    )
    yield eng
    eng.close()


def _mined(engine: Engine, root: Path) -> str:
    env_id = engine.setup(root, "finance", "internal")
    assert engine.mine_path(env_id, root / "policy.md") == 1
    return env_id


def _call(engine: Engine, method: str, **params: object) -> dict[str, object]:
    raw = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": {"api_version": API_VERSION, **params},
        }
    ).encode()
    answer: dict[str, object] = json.loads(ipc._dispatch(engine, raw))
    return answer


def _outcome(answer: Mapping[str, object]) -> str:
    error = answer.get("error")
    if isinstance(error, dict):
        return str(error["message"])
    return "ok"


# -- environment lifecycle ----------------------------------------------------------------------


def test_purge_removes_the_environment_and_its_files(
    engine: Engine, project: Path, tmp_path: Path
) -> None:
    env_id = _mined(engine, project)
    files = tmp_path / "data" / "environments"
    assert any(path.name.startswith(env_id) for path in files.iterdir())
    assert engine.purge(env_id) == {"env_id": env_id, "purged": True}
    assert not any(path.name.startswith(env_id) for path in files.iterdir())
    assert engine.environments() == []
    with pytest.raises(EngineError, match="CTX-ENV-001"):
        engine.status(env_id)
    with pytest.raises(EngineError, match="CTX-ENV-001"):
        engine.purge(env_id)
    assert engine.resolve(project) is None


def test_move_relocates_the_assets_to_the_new_root(
    engine: Engine, project: Path, tmp_path: Path
) -> None:
    env_id = _mined(engine, project)
    moved = tmp_path / "moved"
    project.rename(moved)
    answer = engine.register(moved, "finance", "internal", env_id)
    assert answer == {"env_id": env_id, "moved_from": str(project.resolve())}
    assert engine.resolve(moved) == env_id
    assert engine.status(env_id)["assets"] == 1
    stored = engine.record(
        env_id,
        "Directors sign up to 5000",
        "| Director | 5000 |",
        (moved / "policy.md").resolve().as_posix(),
        "environment",
    )
    assert stored["result_type"] == "stored"
    # A second root asking for the same environment conflicts.
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(EngineError, match="CTX-ENV-004"):
        engine.register(moved, "finance", "internal", "env-not-this-one")


def test_release_closes_the_file_and_the_next_call_reopens_it(
    engine: Engine, project: Path
) -> None:
    env_id = _mined(engine, project)
    engine.release(env_id)
    engine.release(env_id)  # releasing a closed file is a no-op
    assert engine.status(env_id)["statements"] == 1


def test_origins_lists_nothing_without_a_download_origin(engine: Engine, project: Path) -> None:
    env_id = _mined(engine, project)
    assert engine.origins(env_id) == {"origins": []}
    with pytest.raises(EngineError, match="CTX-ENV-001"):
        engine.origins("missing")


# -- Me node (ADR-048) ---------------------------------------------------------------------------


def test_me_node_lifecycle(engine: Engine, project: Path) -> None:
    assert engine.me_list() == {"enabled": False, "facts": []}
    assert engine.me_wipe() == {"wiped": False}
    with pytest.raises(EngineError, match="CTX-ME-090"):
        engine.me_add("I prefer short answers")
    with pytest.raises(EngineError, match="CTX-ME-090"):
        engine.me_forget("anything")

    me_env = engine.me_init()["env_id"]
    assert engine.me_init() == {"env_id": me_env}  # once
    fact = engine.me_add("I prefer short answers")
    assert set(fact) == {"id"}
    with pytest.raises(EngineError, match="CTX-REC-030"):
        engine.me_add("   ")
    listed = engine.me_list()
    assert listed == {
        "enabled": True,
        "facts": [{"id": fact["id"], "text": "I prefer short answers"}],
    }

    env_id = _mined(engine, project)
    hidden = engine.query(env_id, "define", {"term": "Approver"}, 400)
    assert "me" not in hidden
    withheld = hidden["withheld"]
    assert isinstance(withheld, dict)
    assert "me" in withheld["sealed_not_searched"]
    shown = engine.query(env_id, "define", {"term": "Approver", "sealed": "me"}, 400)
    assert shown["me"] == [{"id": fact["id"], "text": "I prefer short answers"}]

    with pytest.raises(EngineError, match="CTX-QRY-001"):
        engine.me_forget("unknown-id")
    assert engine.me_forget(str(fact["id"])) == {"forgotten": fact["id"]}
    assert engine.me_list() == {"enabled": True, "facts": []}
    assert engine.me_wipe() == {"wiped": True}
    assert engine.me_list() == {"enabled": False, "facts": []}


# -- hook pushes (ADR-046) -----------------------------------------------------------------------


#: A table whose constraints the modify plan pushes before the file is edited.
SCHEMA = (
    "CREATE TABLE invoices (\n  id INTEGER PRIMARY KEY,\n"
    "  amount INTEGER NOT NULL CHECK (amount > 0),\n  currency TEXT NOT NULL\n);\n"
)


def _schema(engine: Engine, root: Path) -> tuple[str, str]:
    """An environment with ``schema.sql`` mined: its constraints are what a push delivers."""
    env_id = _mined(engine, root)
    (root / "schema.sql").write_text(SCHEMA, encoding="utf-8")
    assert engine.mine_path(env_id, root / "schema.sql") >= 1
    return env_id, (root / "schema.sql").resolve().as_posix()


def test_push_context_sends_each_statement_once_per_session(engine: Engine, project: Path) -> None:
    env_id, path = _schema(engine, project)
    with pytest.raises(EngineError, match="CTX-QRY-002"):
        engine.push_context(env_id, "", [path])
    first = engine.push_context(env_id, "s1", [path, path])
    assert set(first) == {"text", "ids"}
    assert len(first["ids"]) >= 3  # the table's NOT NULL and CHECK constraints
    assert len(set(first["ids"])) == len(first["ids"])  # the path twice: each one once
    text = str(first["text"])
    assert "schema.sql" in text
    assert all(f"[{node_id}]" in text for node_id in first["ids"])
    again = engine.push_context(env_id, "s1", [path])
    assert again == {"text": "", "ids": []}  # nothing new in this session
    other = engine.push_context(env_id, "s2", [path])
    assert other["ids"] == first["ids"]  # another session gets them again
    # Facts are not pushed before an edit: the approval table alone gives nothing.
    table = engine.push_context(env_id, "s4", [(project / "policy.md").resolve().as_posix()])
    assert table == {"text": "", "ids": []}
    unknown = engine.push_context(env_id, "s3", [(project / "nope.md").as_posix()])
    assert unknown == {"text": "", "ids": []}
    pushed = engine.services.session.stats  # push against pull: counts only
    assert pushed["calls"] == 5
    assert pushed["deliveries"] == 2
    assert pushed["statements"] == 2 * len(first["ids"])
    assert pushed["tokens_delivered"] > 0
    assert engine.memory_status(env_id)["push"] == dict(pushed)


def test_push_for_prompt_uses_named_and_recent_files(engine: Engine, project: Path) -> None:
    env_id, path = _schema(engine, project)
    with pytest.raises(EngineError, match="CTX-QRY-002"):
        engine.push_for_prompt(env_id, "", "anything")
    assert engine.push_for_prompt(env_id, "p1", "nothing named here") == {"text": "", "ids": []}
    named = engine.push_for_prompt(env_id, "p2", f"please change {path} now")
    assert named["ids"]
    direct = engine.push_context(env_id, "p3", [path])
    assert named["ids"] == direct["ids"]
    # Edited lately in p3: the fallback offers the file, already delivered there.
    recent = engine.push_for_prompt(env_id, "p3", "nothing named here")
    assert recent["ids"] == []
    # A name relative to the root resolves to the same stored file.
    assert engine.push_for_prompt(env_id, "p5", "edit schema.sql please")["ids"] == direct["ids"]


def test_prompt_paths_include_absolute_ones_but_not_urls_or_numbers() -> None:
    from koku.engine.push import paths_in  # noqa: PLC0415

    prompt = (
        "change schema.sql, src/db/schema.sql and /Users/me/proj/schema.sql; "
        "see https://example.com/a.html, version 3.14 and schema.sql again"
    )
    assert paths_in(prompt) == ["schema.sql", "src/db/schema.sql", "/Users/me/proj/schema.sql"]


def test_session_start_after_compaction_resets_what_was_pushed(
    engine: Engine, project: Path
) -> None:
    env_id, path = _schema(engine, project)
    first = engine.push_context(env_id, "s1", [path])
    assert first["ids"]
    assert engine.push_context(env_id, "s1", [path])["ids"] == []
    assert engine.session_start(env_id, "s1", "startup") == {"card": ""}
    assert engine.push_context(env_id, "s1", [path])["ids"] == []  # startup keeps the set
    card = engine.session_start(env_id, "s1", "compact")
    assert set(card) == {"card"}
    # Compaction dropped the turns that held the pushed text: it is pushed again.
    assert engine.push_context(env_id, "s1", [path])["ids"] == first["ids"]


# -- remote resolvers (ADR-051) ------------------------------------------------------------------


def test_remote_pull_and_recheck_through_a_fake_connector(engine: Engine, project: Path) -> None:
    env_id = _mined(engine, project)
    with pytest.raises(EngineError, match="CTX-RES-053"):
        engine.remote_pull(env_id, "not an anchor")
    with pytest.raises(EngineError, match="CTX-RES-053"):
        engine.remote_pull(env_id, "confluence://123")
    with pytest.raises(EngineError, match="CTX-RES-050"):
        engine.remote_pull(env_id, "jira://XYZ-9")
    pulled = engine.remote_pull(env_id, "jira://ABC-1")
    assert set(pulled) == {"statements", "calls"}
    assert isinstance(pulled["statements"], int)
    report = engine.remote_recheck(env_id)
    assert isinstance(report, dict)
    assert engine.status(env_id)["assets"] == 2


# -- pointers (ADR-055) --------------------------------------------------------------------------


def test_pointers_run_on_t0(engine: Engine, corpus: Corpus) -> None:
    env_id = engine.setup(corpus.root, "general", "internal")
    engine.memory_sources(env_id, "claude_code", enabled=True)
    engine.memory_cycle(env_id, pointers=False)
    report = engine.pointers_run(env_id)
    assert isinstance(report, dict)
    assert report
    assert all(isinstance(key, str) for key in report)
    with pytest.raises(EngineError, match="CTX-ENV-001"):
        engine.pointers_run("missing")


# -- IPC dispatch: every method, pinned error codes ---------------------------------------------

#: Outcome of each method called with no parameters on a fresh engine.
EMPTY_PARAMS = {
    "admin.ping": "ok",
    "admin.purge": "CTX-QRY-002",
    "remote.pull": "CTX-QRY-002",
    "remote.recheck": "CTX-QRY-002",
    "origin.list": "CTX-QRY-002",
    "me.init": "ok",
    "me.add": "CTX-QRY-002",
    "me.list": "ok",
    "me.forget": "CTX-QRY-002",
    "me.wipe": "ok",
    "admin.recovery_key": "ok",
    "admin.rotate_key": "CTX-QRY-002",
    "admin.rotate_master": "ok",
    "admin.sync": "CTX-QRY-002",
    "mine.progress": "CTX-QRY-002",
    "admin.setup": "CTX-QRY-002",
    "admin.status": "CTX-QRY-002",
    "admin.mine": "CTX-QRY-002",
    "env.resolve": "CTX-QRY-002",
    "env.map": "CTX-QRY-002",
    "query.run": "CTX-QRY-002",
    "statement.get": "CTX-QRY-002",
    "statement.record": "CTX-QRY-002",
    "session.items": "CTX-QRY-002",
    "session.save": "CTX-QRY-002",
    "session.start": "CTX-QRY-002",
    "push.context": "CTX-QRY-002",
    "push.prompt": "CTX-QRY-002",
    "memory.recall": "CTX-QRY-002",
    "memory.pointers": "CTX-QRY-002",
    "memory.get": "CTX-QRY-002",
    "memory.status": "CTX-QRY-002",
    "admin.sources": "CTX-QRY-002",
    "admin.ingest": "CTX-QRY-002",
    "admin.pointers_run": "CTX-QRY-002",
    "admin.forget": "CTX-QRY-002",
    "admin.memory_verify": "CTX-QRY-002",
}

#: Every string parameter filled in, for an environment that does not exist.
FILLED = {
    "env_id": "missing",
    "id": "x",
    "text": "x",
    "uri": "x",
    "dest": "/tmp/koku-never-written",
    "root": "/",
    "cwd": "/",
    "path": "/x",
    "domain": "general",
    "sensitivity": "internal",
    "plan": "define",
    "query": "x",
    "source": "claude_code",
    "session_id": "s",
    "evidence_quote": "x",
    "asset_uri": "x",
}

FILLED_OUTCOMES = {
    "admin.ping": "ok",
    "admin.purge": "CTX-ENV-001",
    "remote.pull": "CTX-ENV-001",
    "remote.recheck": "CTX-ENV-001",
    "origin.list": "CTX-ENV-001",
    "me.init": "ok",
    "me.add": "ok",
    "me.list": "ok",
    "me.forget": "CTX-QRY-001",
    "me.wipe": "ok",
    "admin.recovery_key": "ok",
    "admin.rotate_key": "CTX-ENV-001",
    "admin.rotate_master": "ok",
    "admin.sync": "CTX-ENV-001",
    "mine.progress": "ok",
    "admin.setup": "CTX-ENV-001",
    "admin.status": "CTX-ENV-001",
    "admin.mine": "CTX-ENV-001",
    "env.resolve": "CTX-ENV-001",
    "env.map": "CTX-ENV-001",
    "query.run": "CTX-ENV-001",
    "statement.get": "CTX-ENV-001",
    "statement.record": "CTX-ENV-001",
    "session.items": "CTX-ENV-001",
    "session.save": "CTX-ENV-001",
    "session.start": "ok",
    "push.context": "CTX-ENV-001",
    "push.prompt": "CTX-ENV-001",
    "memory.recall": "CTX-ENV-001",
    "memory.pointers": "CTX-ENV-001",
    "memory.get": "CTX-ENV-001",
    "memory.status": "CTX-ENV-001",
    "admin.sources": "CTX-ENV-001",
    "admin.ingest": "CTX-ENV-001",
    "admin.pointers_run": "CTX-ENV-001",
    "admin.forget": "CTX-ENV-001",
    "admin.memory_verify": "CTX-ENV-001",
}


def test_every_ipc_method_with_no_parameters(engine: Engine) -> None:
    outcomes = {method: _outcome(_call(engine, method)) for method in EMPTY_PARAMS}
    assert outcomes == EMPTY_PARAMS
    assert set(EMPTY_PARAMS) <= set(ipc._METHODS)


def test_every_ipc_method_with_parameters_for_a_missing_environment(engine: Engine) -> None:
    outcomes = {method: _outcome(_call(engine, method, **FILLED)) for method in FILLED_OUTCOMES}
    assert outcomes == FILLED_OUTCOMES


def test_ipc_envelope_errors(engine: Engine) -> None:
    assert _outcome(json.loads(ipc._dispatch(engine, b"not json"))) == "CTX-IPC-001"
    assert _outcome(json.loads(ipc._dispatch(engine, b"[1, 2]"))) == "CTX-IPC-001"
    bad_params = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "me.list", "params": [1]})
    assert _outcome(json.loads(ipc._dispatch(engine, bad_params.encode()))) == "CTX-IPC-001"
    no_version = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "me.list", "params": {}})
    assert _outcome(json.loads(ipc._dispatch(engine, no_version.encode()))) == "CTX-API-001"
    assert _outcome(_call(engine, "no.such")) == "CTX-IPC-002"
    assert _outcome(_call(engine, "env.resolve", cwd="relative/path")) == "CTX-QRY-002"
    assert _outcome(_call(engine, "memory.recall", env_id="e", query="q", since=5)) == (
        "CTX-IPC-001"
    )
    assert _outcome(_call(engine, "memory.recall", env_id="e", query="q", budget="9")) == (
        "CTX-QRY-002"
    )
    assert _outcome(_call(engine, "session.save", env_id="e", session_id="s", ids=[1])) == (
        "CTX-QRY-002"
    )
    assert _outcome(_call(engine, "admin.recovery_key", replace="yes")) == "CTX-QRY-002"
    assert _outcome(_call(engine, "query.run", env_id="e", plan="p", params=[])) == "CTX-QRY-002"
    assert _outcome(_call(engine, "query.run", env_id="e", plan="p", max_tokens="1")) == (
        "CTX-QRY-002"
    )
