"""The teaching protocol (ADR-069): node actions, audit, undo, the run vs a person, statements."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from koku.engine.errors import EngineError
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.memory import decay, teach
from koku.memory.recall import Query, recall
from koku.memory.store import MemoryStore, Pointer
from koku.mining.secrets import looks_like_secret
from koku.model.enums import StatementStatus
from koku.pointers.generator import run
from koku.redact import Redactor
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.storage.environment import EnvironmentFile
from koku.vector.embed import HashingEmbedder
from tests.support import NOW, Corpus, build_memory

GUARD = teach.Guard(may_store=lambda text: not looks_like_secret(text), redactor=Redactor())
QUESTION = "which package manager did we decide on for the frontend?"


def _apply(store: MemoryStore, action: str, node_id: str = "", **kw: object) -> dict:
    draft = teach.Draft(action=action, node_id=node_id, **kw)  # type: ignore[arg-type]
    return teach.apply(store.env, draft, GUARD, actor="cli", when=NOW, embedder=HashingEmbedder())


def _decision(store: MemoryStore, obj: str) -> Pointer:
    every = store.pointers(statuses=("active", "superseded", "decayed", "deactivated"))
    return next(p for p in every if p.kind == "decision" and p.object == obj)


def _rerun(store: MemoryStore) -> dict:
    """The background pointer run again over every episode, a day later."""
    store.env.execute("UPDATE mem_episodes SET pointer_pass = NULL")
    return run(store, redactor=Redactor(), when=NOW + timedelta(days=1)).as_dict()


def _answer(store: MemoryStore) -> str:
    body = recall(store, Query(QUESTION), HashingEmbedder())
    nodes = [n for n in body["nodes"] if n["kind"] == "decision"]
    return str(nodes[0]["text"]) if nodes else ""


@pytest.fixture
def brain(store: MemoryStore, corpus: Corpus, adapters: list) -> MemoryStore:
    build_memory(store, corpus, adapters)
    return store


def test_correct_supersedes_keeps_provenance_and_recall_follows_at_once(brain: MemoryStore) -> None:
    bun = _decision(brain, "bun")
    assert "bun" in _answer(brain)
    done = _apply(
        brain,
        "correct",
        bun.id,
        text="We use yarn for the frontend package manager.",
        why="moved after the CI cache issue",
        human_asserted=True,
    )
    new_id = done["result_id"]
    old, new = _decision(brain, "bun"), brain.pointers(ids=[new_id])[0]
    assert old.status == "superseded"
    assert old.superseded_by == new_id
    assert old.valid_to is not None
    assert new.tier == "human"
    assert new.trust >= 0.9
    assert new.key_hash == old.key_hash
    assert new.evidence[0]["node_id"] == done["tx"]
    assert new.evidence[0]["role"] == "human"
    assert "yarn" in _answer(brain)
    entry = teach.log_entry(brain.env, done["tx"])
    assert entry is not None
    assert entry["actor"] == "cli"
    assert entry["why"].startswith("moved")
    assert entry["before"][bun.id]["text"] == bun.text
    assert [c["id"] for c in teach.chain(brain, new)][-2:] == [bun.id, new_id]


def test_undo_restores_and_redo_reapplies(brain: MemoryStore) -> None:
    bun = _decision(brain, "bun")
    done = _apply(brain, "correct", bun.id, text="We use yarn now.", human_asserted=True)
    undone = _apply(brain, "undo", done["tx"])
    assert _decision(brain, "bun").status == "active"
    assert not brain.pointers(ids=[done["result_id"]])
    assert "bun" in _answer(brain)
    with pytest.raises(EngineError, match="CTX-TCH-094"):
        _apply(brain, "undo", done["tx"])  # already undone
    _apply(brain, "undo", undone["tx"])  # redo
    assert _decision(brain, "bun").status == "superseded"
    assert teach.log_entry(brain.env, done["tx"])["undone_by"] is None  # type: ignore[index]


def test_undo_refuses_after_a_later_change(brain: MemoryStore) -> None:
    bun = _decision(brain, "bun")
    confirmed = _apply(brain, "confirm", bun.id)
    _apply(brain, "deactivate", bun.id)
    with pytest.raises(EngineError, match="CTX-TCH-094"):
        _apply(brain, "undo", confirmed["tx"])


def test_deactivate_hides_reactivate_restores_and_the_run_does_not_revive(
    brain: MemoryStore,
) -> None:
    bun = _decision(brain, "bun")
    _apply(brain, "deactivate", bun.id)
    assert _decision(brain, "bun").status == "deactivated"
    assert "bun" not in _answer(brain)
    report = _rerun(brain)
    assert _decision(brain, "bun").status == "deactivated"
    assert "deactivated_key" in str(report)
    _apply(brain, "reactivate", bun.id)
    assert _decision(brain, "bun").status == "active"
    with pytest.raises(EngineError, match="CTX-TCH-090"):
        _apply(brain, "reactivate", bun.id)


def test_confirm_survives_reinforcement_and_a_rule_never_supersedes_a_person(
    brain: MemoryStore,
) -> None:
    bun = _decision(brain, "bun")
    _apply(brain, "confirm", bun.id)
    _rerun(brain)
    after = _decision(brain, "bun")
    assert after.tier == "human"
    assert after.trust >= 0.95
    assert after.status == "active"


def test_stale_base_is_refused(brain: MemoryStore) -> None:
    bun = _decision(brain, "bun")
    seen = teach.preview(brain.env, teach.Draft("confirm", bun.id), GUARD, when=NOW)
    _apply(brain, "relabel", bun.id, sensitivity="personal")
    with pytest.raises(EngineError, match="CTX-TCH-093"):
        _apply(brain, "confirm", bun.id, base=seen["base"])


def test_text_rules(brain: MemoryStore) -> None:
    bun = _decision(brain, "bun")
    for text in (
        "x" * 281,
        "token ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "mail ana@example.com",
        " ",
    ):
        with pytest.raises(EngineError, match="CTX-TCH-091"):
            _apply(brain, "correct", bun.id, text=text, human_asserted=True)
    with pytest.raises(EngineError, match="CTX-TCH-092"):
        _apply(brain, "correct", bun.id, text="We use yarn.")  # no evidence, not asserted
    with pytest.raises(EngineError, match="CTX-TCH-092"):
        _apply(brain, "correct", bun.id, text="We use yarn.", evidence=("TU-nope",))
    with pytest.raises(EngineError, match="CTX-TCH-096"):
        _apply(brain, "relabel", bun.id, sensitivity="public")
    with pytest.raises(EngineError, match="CTX-TCH-090"):
        _apply(brain, "forget", bun.id)


def test_correct_with_turn_evidence(brain: MemoryStore) -> None:
    bun = _decision(brain, "bun")
    turn = bun.evidence[0]["node_id"]
    done = _apply(brain, "correct", bun.id, text="We use bun 2 for the frontend.", evidence=(turn,))
    assert brain.pointers(ids=[done["result_id"]])[0].evidence[0]["node_id"] == turn


def test_merge_and_add_and_keep_both(brain: MemoryStore) -> None:
    added = _apply(
        brain,
        "add",
        kind="decision",
        text="We use pnpm workspaces for the monorepo.",
        human_asserted=True,
    )
    pointer = brain.pointers(ids=[added["result_id"]])[0]
    assert pointer.tier == "human"
    assert pointer.status == "active"
    with pytest.raises(EngineError, match="CTX-TCH-090"):
        _apply(
            brain,
            "add",
            kind="decision",
            text="We use pnpm workspaces for the monorepo.",
            human_asserted=True,
        )  # already known
    bun = _decision(brain, "bun")
    merged = _apply(brain, "merge", added["result_id"], other_id=bun.id)
    assert brain.pointers(ids=[added["result_id"]])[0].superseded_by == bun.id
    _apply(brain, "undo", merged["tx"])
    assert brain.pointers(ids=[added["result_id"]])[0].status == "active"
    _apply(brain, "keep_both", added["result_id"], other_id=bun.id, why="different repos")
    assert frozenset({added["result_id"], bun.id}) in teach.kept_pairs(brain.env)


def test_forget_scrubs_the_log(brain: MemoryStore) -> None:
    bun = _decision(brain, "bun")
    done = _apply(brain, "annotate", bun.id, why="the CI cache pinned this")
    decay.forget(brain, bun.id, "user")
    teach.record_forget(brain.env, bun.id)
    entry = teach.log_entry(brain.env, done["tx"])
    assert entry is not None
    assert entry["scrubbed"]
    assert entry["why"] == ""
    assert entry["before"] == {}
    assert entry["after"] == {}
    with pytest.raises(EngineError, match="CTX-TCH-094"):
        _apply(brain, "undo", done["tx"])


def test_explain_shows_history_notes_and_trust_parts(brain: MemoryStore) -> None:
    bun = _decision(brain, "bun")
    _apply(brain, "annotate", bun.id, why="chosen for install speed")
    body = teach.explain(brain.env, bun.id)
    assert body["notes"][0]["why"] == "chosen for install speed"
    assert body["trust_parts"]["tier"] == "T0"
    assert body["history"][0]["action"] == "annotate"
    assert "before" not in body["history"][0]


# -- the engine: statements, the unanswered signal, events, end to end ---------------------------

POLICY = "| Approver | Limit |\n| --- | --- |\n| Director | 5000 |\n| Manager | 1000 |\n"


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


def _approve(engine: Engine, env_id: str, draft: dict[str, object], actor: str = "mcp") -> dict:
    """What every approval channel does: preview, show the change, apply with its base."""
    seen = engine.teach_preview(env_id, draft)
    assert seen["changes"] or draft["action"] in {"annotate", "keep_both", "skip"}
    return dict(engine.teach_apply(env_id, {**draft, "base": seen["base"]}, actor))


def test_statements_keep_a_persons_answer_across_a_re_mine(engine: Engine, tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    policy = root / "policy.md"
    policy.write_text(POLICY, encoding="utf-8")
    env_id = engine.setup(root, "finance", "internal")
    engine.mine_path(env_id, policy)
    recorded = engine.record(
        env_id, "Directors approve up to 5000.", "Director", str(policy), "environment"
    )
    statement_id = str(recorded["id"])
    asked = engine.teach_candidates(env_id, reasons=["low_trust_statement"])
    assert [n["id"] for c in asked["candidates"] for n in c["nodes"]] == [statement_id]
    _approve(engine, env_id, {"action": "confirm", "node_id": statement_id})
    assert engine.get_statement(env_id, statement_id, "statement")["trust"] >= 0.9
    mined = [s for s in _statement_ids(engine, env_id) if s != statement_id]
    target = mined[0]
    _approve(engine, env_id, {"action": "deactivate", "node_id": target})
    policy.write_text(POLICY + "| Clerk | 100 |\n", encoding="utf-8")
    engine.mine_path(env_id, policy)  # rewrites the rows of the matched statements
    assert engine.get_statement(env_id, target, "statement")["status"] == "quarantined"
    assert engine.get_statement(env_id, statement_id, "statement")["trust"] >= 0.9
    _approve(engine, env_id, {"action": "reactivate", "node_id": target})
    assert engine.get_statement(env_id, target, "statement")["status"] == "active"
    explained = engine.teach_explain(env_id, statement_id)
    assert explained["confirmed"] is True


def _statement_ids(engine: Engine, env_id: str) -> list[str]:
    from koku.storage.repos import StatementRepo  # noqa: PLC0415

    return engine.handles.with_env(
        env_id, lambda env: [s.id for s in StatementRepo(env).list_statements()]
    )


def test_a_security_quarantine_is_not_reactivated(engine: Engine, tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "policy.md").write_text(POLICY, encoding="utf-8")
    env_id = engine.setup(root, "finance", "internal")
    engine.mine_path(env_id, root / "policy.md")
    target = _statement_ids(engine, env_id)[0]
    from koku.model.enums import StatementStatus  # noqa: PLC0415
    from koku.storage.repos import StatementRepo  # noqa: PLC0415

    engine.handles.with_env(
        env_id, lambda env: StatementRepo(env).set_status(target, StatementStatus.QUARANTINED)
    )
    with pytest.raises(EngineError, match="CTX-TCH-090"):
        engine.teach_preview(env_id, {"action": "reactivate", "node_id": target})


def _memory_env(engine: Engine, corpus: Corpus) -> str:
    env_id = engine.setup(corpus.root, "general", "internal")
    engine.memory_sources(env_id, "claude_code", enabled=True)
    engine.memory_cycle(env_id)
    return env_id


def _top_decision(engine: Engine, env_id: str) -> str:
    body = engine.memory_recall(env_id, QUESTION)
    nodes = [n for n in body["nodes"] if n["kind"] == "decision"]
    return str(nodes[0]["text"]) if nodes else ""


def test_teaching_session_end_to_end_changes_the_recall_answer(
    engine: Engine, corpus: Corpus
) -> None:
    env_id = _memory_env(engine, corpus)
    assert "bun" in _top_decision(engine, env_id)
    after = engine.events_poll()["next_seq"]
    # 1. the person asks to teach; 2. the agent finds what memory holds about the question
    explained = next(
        n for n in engine.memory_pointers(env_id, kind="decision")["nodes"] if "bun" in n["text"]
    )
    # 3. a draft, 4. its preview shown to the person, 5. the approved write
    draft = {
        "action": "correct",
        "node_id": explained["id"],
        "text": "We use yarn for the frontend package manager.",
        "why": "bun broke the CI cache",
        "human_asserted": True,
    }
    seen = engine.teach_preview(env_id, draft)
    fields = {c["field"] for c in seen["changes"]}
    assert {"status", "superseded_by", "*"} <= fields
    assert "yarn" not in _top_decision(engine, env_id)  # a preview writes nothing
    done = engine.teach_apply(env_id, {**draft, "base": seen["base"]}, "mcp")
    assert "yarn" in _top_decision(engine, env_id)
    events = engine.events_poll(after)["events"]
    assert [e["type"] for e in events] == ["node.corrected"]
    assert set(events[0]["ids"]) == {explained["id"], done["result_id"]}
    assert "yarn" not in json.dumps(events)
    log = engine.teach_log(env_id)["entries"]
    assert log[0]["actor"] == "mcp"
    assert log[0]["action"] == "correct"
    # the background cycle keeps the person's answer
    engine.memory_cycle(env_id)
    assert "yarn" in _top_decision(engine, env_id)


def test_unanswered_recall_becomes_a_candidate_and_add_answers_it(
    engine: Engine, corpus: Corpus
) -> None:
    env_id = _memory_env(engine, corpus)
    query = "when is the quarterly payroll freeze?"
    body = engine.memory_recall(env_id, query)
    assert body["sufficiency"]["verdict"] == "INSUFFICIENT"
    asked = engine.teach_candidates(env_id, reasons=["unanswered"])
    assert asked["candidates"][0]["query"] == query
    assert "{query}" in asked["candidates"][0]["question"]
    _approve(
        engine,
        env_id,
        {
            "action": "add",
            "kind": "domain_fact",
            "text": "The payroll deploy freeze window is the last two days of each month.",
            "human_asserted": True,
            "query": query,
        },
    )
    assert not engine.teach_candidates(env_id, reasons=["unanswered"])["candidates"]
    hits = engine.memory_recall(env_id, query)["nodes"]
    assert "freeze window" in str(hits[0]["text"])


def test_mcp_and_ui_cannot_forget_and_actors_are_checked(engine: Engine, corpus: Corpus) -> None:
    env_id = _memory_env(engine, corpus)
    pointer = engine.memory_pointers(env_id)["nodes"][0]["id"]
    with pytest.raises(EngineError, match="CTX-TCH-090"):
        engine.teach_apply(env_id, {"action": "forget", "node_id": pointer}, "ui")
    with pytest.raises(EngineError, match="CTX-TCH-090"):
        engine.teach_apply(env_id, {"action": "confirm", "node_id": pointer}, "agent")


def test_a_rule_never_supersedes_a_human_pointer() -> None:
    from koku.pointers.generator import RunReport, _supersede  # noqa: PLC0415

    class _Store:
        def __init__(self, pointers: list[Pointer]) -> None:
            self.items = pointers
            self.put: list[str] = []

        def pointers(self, *, kind: str = "", **_kw: object) -> list[Pointer]:
            return [p for p in self.items if p.kind == kind]

        def put_pointer(self, p: Pointer, _when: object) -> None:
            self.put.append(p.id)

    def pointer(pid: str, tier: str, obj: str, day: int) -> Pointer:
        return Pointer(
            id=pid,
            kind="decision",
            subject="frontend manager package",
            text=f"use {obj}",
            polarity="do",
            strength=1.0,
            trust=0.9,
            tier=tier,
            model="m",
            prompt_version="v",
            evidence=[{"node_id": "TU-x"}],
            key_hash=pid,
            valid_from=NOW + timedelta(days=day),
            object=obj,
        )

    human, machine = pointer("PT-h", "human", "yarn", 0), pointer("PT-m", "T0", "rush", 5)
    store = _Store([human])
    report = RunReport()
    _supersede(store, machine, NOW, report)  # type: ignore[arg-type]
    assert human.status == "active"
    assert machine.status == "active"
    assert "contradicts_human" in str(report.as_dict())
    older = pointer("PT-o", "T0", "npm", -5)
    _supersede(store, older, NOW, report)  # type: ignore[arg-type]
    assert older.status == "superseded"
    assert older.superseded_by == "PT-h"


def test_trust_recomputation_cannot_undo_a_persons_answer(engine: Engine, tmp_path: Path) -> None:
    from koku.memory.overrides import reapply  # noqa: PLC0415
    from koku.security.trust import refresh_trust  # noqa: PLC0415
    from koku.storage.repos import StatementRepo  # noqa: PLC0415

    root = tmp_path / "proj"
    root.mkdir()
    (root / "policy.md").write_text(POLICY, encoding="utf-8")
    env_id = engine.setup(root, "finance", "internal")
    engine.mine_path(env_id, root / "policy.md")
    confirmed, deactivated = _statement_ids(engine, env_id)[:2]
    _approve(engine, env_id, {"action": "confirm", "node_id": confirmed})
    _approve(engine, env_id, {"action": "deactivate", "node_id": deactivated})

    def recompute(env: EnvironmentFile) -> None:
        repo = StatementRepo(env)
        repo.set_trust(confirmed, 0.4)  # what a recomputation could write
        repo.set_status(deactivated, StatementStatus.ACTIVE)  # what a rewrite could write
        assert reapply(env, [confirmed, deactivated]) == 2
        refresh_trust(env, [confirmed], restore=True)

    engine.handles.with_env(env_id, recompute)
    assert engine.get_statement(env_id, confirmed, "statement")["trust"] >= 0.9
    assert engine.get_statement(env_id, deactivated, "statement")["status"] == "quarantined"


def test_undo_chains_keep_the_log_truthful(brain: MemoryStore) -> None:
    bun = _decision(brain, "bun")
    confirmed = _apply(brain, "confirm", bun.id)
    undo = _apply(brain, "undo", confirmed["tx"])
    redo = _apply(brain, "undo", undo["tx"])
    again = _apply(brain, "undo", redo["tx"])  # undo the redo: the confirm is off again
    assert _decision(brain, "bun").tier == "T0"
    entry = teach.log_entry(brain.env, confirmed["tx"])
    assert entry is not None
    assert entry["undone_by"] == undo["tx"]  # the log says the confirm is not in effect
    assert teach.log_entry(brain.env, undo["tx"])["undone_by"] is None  # type: ignore[index]
    assert teach.log_entry(brain.env, redo["tx"])["undone_by"] == again["tx"]  # type: ignore[index]


# -- review findings (independent review, 2026-11-17) ------------------------------------------


def test_forgetting_a_turn_reaches_a_deactivated_pointer(brain: MemoryStore) -> None:
    bun = _decision(brain, "bun")
    noted = _apply(brain, "annotate", bun.id, why="kept for the CI cache")
    _apply(brain, "deactivate", bun.id)
    decay.forget(brain, bun.evidence[0]["node_id"], "user")
    teach.record_forget(brain.env, bun.evidence[0]["node_id"])
    gone = brain.pointers(ids=[bun.id])[0]
    assert gone.status == "forgotten"
    assert gone.text == ""
    assert teach.log_entry(brain.env, noted["tx"])["scrubbed"]  # type: ignore[index]
    with pytest.raises(EngineError, match="CTX-QRY-001"):
        _apply(brain, "reactivate", bun.id)


def test_the_run_does_not_revive_a_corrected_recurring_preference(brain: MemoryStore) -> None:
    old = next(p for p in brain.pointers() if p.text.startswith("Recurring correction"))
    done = _apply(brain, "correct", old.id, text="Use the structured logger.", human_asserted=True)
    _rerun(brain)
    rows = brain.pointers_by_key([old.key_hash])[old.key_hash]
    assert [p.id for p in rows if p.status == "active"] == [done["result_id"]]
    assert brain.pointers(ids=[done["result_id"]])[0].text == "Use the structured logger."


def test_a_candidates_base_is_accepted_and_mcp_needs_one(brain: MemoryStore) -> None:
    from koku.memory.candidates import candidates  # noqa: PLC0415

    found = candidates(brain, when=NOW)["candidates"][0]["nodes"][0]
    draft = teach.Draft("confirm", found["id"], base=found["base"])
    teach.apply(brain.env, draft, GUARD, actor="mcp", when=NOW)  # no CTX-TCH-093
    other = next(p for p in brain.pointers() if p.tier != "human")
    with pytest.raises(EngineError, match="CTX-TCH-093"):
        teach.apply(brain.env, teach.Draft("confirm", other.id), GUARD, actor="ui", when=NOW)


def test_undo_keeps_what_the_run_learned_since(brain: MemoryStore) -> None:
    bun = _decision(brain, "bun")
    done = _apply(brain, "confirm", bun.id)
    later = brain.pointers(ids=[bun.id])[0]
    later.evidence.append(
        {"node_id": "TU-later", "raw_hash": "h", "session": "SE-x", "role": "user"}
    )
    brain.put_pointer(later, NOW)  # the background run reinforced it
    _apply(brain, "undo", done["tx"])
    after = brain.pointers(ids=[bun.id])[0]
    assert after.tier == "T0"
    assert "TU-later" in {e["node_id"] for e in after.evidence}


def test_undoing_an_undone_add_never_brings_back_forgotten_words(brain: MemoryStore) -> None:
    turn = _decision(brain, "bun").evidence[0]["node_id"]
    added = _apply(
        brain,
        "add",
        kind="domain_fact",
        text="Invoices are archived in cold storage.",
        evidence=(turn,),
    )
    undone = _apply(brain, "undo", added["tx"])
    decay.forget(brain, turn, "user")
    teach.record_forget(brain.env, turn)
    assert teach.log_entry(brain.env, added["tx"])["scrubbed"]  # type: ignore[index]
    with pytest.raises(EngineError, match="CTX-TCH-094"):
        _apply(brain, "undo", undone["tx"])


def test_a_merge_sticks_when_its_key_is_seen_again(engine: Engine, corpus: Corpus) -> None:
    from tests.support import claude_line, write_session  # noqa: PLC0415

    env_id = _memory_env(engine, corpus)
    prefs = engine.memory_pointers(env_id, kind="preference")["nodes"]
    tabs = next(p for p in prefs if "tabs" in str(p["text"]))
    keep = next(p for p in prefs if p["id"] != tabs["id"])
    _approve(engine, env_id, {"action": "merge", "node_id": tabs["id"], "other_id": keep["id"]})
    write_session(
        corpus,
        "later",
        [
            claude_line(
                corpus.root,
                "later",
                "u1",
                "user",
                "2026-11-01T10:00:00Z",
                "Never use tabs for indentation in the Makefile.",
            ),
            claude_line(corpus.root, "later", "a1", "assistant", "2026-11-01T10:00:05Z", "Noted."),
        ],
    )
    engine.memory_cycle(env_id)
    active = engine.memory_pointers(env_id, kind="preference")["nodes"]
    assert not [p for p in active if "tabs" in str(p["text"]) and p["id"] != keep["id"]]
    kept = engine.teach_explain(env_id, keep["id"])
    assert len(kept["evidence"]) > len(keep["evidence"])  # the new evidence went to the kept one


# -- full audit regressions (2026-11-17) -----------------------------------------------------------


def test_a_deep_undo_chain_keeps_the_log_true(brain: MemoryStore) -> None:
    bun = _decision(brain, "bun")
    confirmed = _apply(brain, "confirm", bun.id)
    tx = confirmed["tx"]
    chain = []
    for _ in range(4):  # undo, redo, undo, redo
        tx = _apply(brain, "undo", tx)["tx"]
        chain.append(tx)
    assert _decision(brain, "bun").tier == "human"  # the confirm is in effect again
    assert teach.log_entry(brain.env, confirmed["tx"])["undone_by"] is None  # type: ignore[index]
    assert teach.log_entry(brain.env, chain[-1])["undone_by"] is None  # type: ignore[index]
    _apply(brain, "undo", confirmed["tx"])  # and it can be undone, as the log says
    assert _decision(brain, "bun").tier != "human"


def test_removing_a_source_scrubs_the_log(brain: MemoryStore) -> None:
    from koku.engine import brain as engine  # noqa: PLC0415

    bun = _decision(brain, "bun")
    done = _apply(brain, "deactivate", bun.id, why="CI cache pinned it")
    assert teach.log_entry(brain.env, done["tx"])["before"]  # type: ignore[index]
    engine._drop_source(brain.env, "claude_code")
    entry = teach.log_entry(brain.env, done["tx"])
    assert entry is not None
    assert entry["scrubbed"] is True
    assert entry["before"] == {}
    assert entry["why"] == ""


def test_merging_a_persons_pointer_keeps_it_a_persons(brain: MemoryStore) -> None:
    added = _apply(
        brain,
        "add",
        kind="decision",
        text="We use pnpm workspaces for the monorepo.",
        human_asserted=True,
    )
    bun = _decision(brain, "bun")
    _apply(brain, "merge", added["result_id"], other_id=bun.id)
    kept = _decision(brain, "bun")
    assert kept.tier == "human"
    assert kept.trust >= teach.HUMAN_TRUST
    _rerun(brain)
    assert _decision(brain, "bun").status == "active"  # the run does not supersede it


def test_a_redo_never_makes_a_second_live_pointer_on_a_key(brain: MemoryStore) -> None:
    added = _apply(
        brain,
        "add",
        kind="decision",
        text="We use pnpm workspaces for the monorepo.",
        human_asserted=True,
    )
    undone = _apply(brain, "undo", added["tx"])
    row = teach.log_entry(brain.env, added["tx"])["after"][added["result_id"]]  # type: ignore[index]
    rival = teach.pointer_of(row)
    rival.id, rival.tier = "PT-rival-from-the-run", "T0"  # the run made one on that key since
    brain.put_pointer(rival, NOW)
    with pytest.raises(EngineError, match="CTX-TCH-094"):
        _apply(brain, "undo", undone["tx"])


def test_a_persons_pointer_is_asked_about_before_it_fades(brain: MemoryStore) -> None:
    from koku.memory import candidates  # noqa: PLC0415

    bun = _decision(brain, "bun")
    _apply(brain, "confirm", bun.id)
    brain.env.execute("UPDATE mem_pointers SET strength = 0.2 WHERE id = ?", [bun.id])
    brain.env.execute("DELETE FROM mem_teach_log")  # past the cooldown
    found = {
        (c.reason, n["id"])
        for c in candidates.collect(brain, when=NOW, reasons=["fading", "low_trust"])
        for n in c.nodes
    }
    assert ("fading", bun.id) in found
    assert ("low_trust", bun.id) not in found


def test_every_candidate_reason_is_found_and_the_cooldown_holds(brain: MemoryStore) -> None:
    from dataclasses import replace  # noqa: PLC0415

    from koku.memory import candidates  # noqa: PLC0415

    pref = next(p for p in brain.pointers() if p.kind == "preference" and p.trust >= 0.7)
    other = "+" if pref.polarity == "-" else "-"
    made = {
        "contradiction": replace(pref, id="PF-test-rival", key_hash="k-rival", polarity=other),
        "near_duplicate": replace(pref, id="PF-test-dup", key_hash="k-dup"),
        "open_thread": replace(
            pref,
            id="PT-test-thread",
            kind="open_thread",
            key_hash="k-thread",
            valid_from=NOW - timedelta(days=10),
        ),
        "fading": replace(
            pref,
            id="PF-test-fading",
            key_hash="k-fading",
            subject="unrelated",
            text="Prefer short commit subjects.",
            strength=0.2,
        ),
    }
    for pointer in made.values():
        brain.put_pointer(pointer, NOW)
    found = candidates.collect(brain, when=NOW, unanswered=["when is the payroll freeze?"])
    reasons = {c.reason for c in found}
    assert set(candidates.REASONS) <= reasons, set(candidates.REASONS) - reasons
    for reason, pointer in made.items():
        assert any(
            c.reason == reason and pointer.id in {n["id"] for n in c.nodes} for c in found
        ), reason
    scores = [c.score for c in found if c.reason != "unanswered"]
    assert scores == sorted(scores, reverse=True)  # best first
    _apply(brain, "skip", made["fading"].id)
    assert teach.answered_count(brain.env) == 0  # a skip is not an answer
    later = candidates.collect(brain, when=NOW + timedelta(days=1))
    assert made["fading"].id not in {n["id"] for c in later for n in c.nodes}  # cooldown
    after = candidates.collect(brain, when=NOW + teach.COOLDOWN + timedelta(days=1))
    assert made["fading"].id in {n["id"] for c in after for n in c.nodes}
    with pytest.raises(EngineError, match="CTX-QRY-002"):
        candidates.candidates(brain, when=NOW, reasons=["everything"])
