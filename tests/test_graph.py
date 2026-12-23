"""The knowledge graph explorer's read models, explain recall, and link/unlink (ADR-071)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from koku.engine.errors import EngineError
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.memory import graph
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.sources.cursor import CursorAdapter
from koku.vector.embed import HashingEmbedder
from tests.support import LEAK_PROBES, Corpus

QUESTION = "which package manager does the frontend use?"


@pytest.fixture
def engine(tmp_path: Path, corpus: Corpus) -> Iterator[Engine]:
    eng = Engine(
        tmp_path / "data",
        MemoryKeyStore(),
        sources={
            "claude_code": ClaudeCodeAdapter(corpus.claude),
            "cursor": CursorAdapter(corpus.cursor_user, corpus.cursor_home),
        },
        embedder=HashingEmbedder(),
    )
    yield eng
    eng.close()


POLICY = "| Approver | Limit |\n| --- | --- |\n| Director | 5000 GRAPH-CANARY |\n"


@pytest.fixture
def env_id(engine: Engine, corpus: Corpus) -> str:
    (corpus.root / "policy.md").write_text(POLICY, encoding="utf-8")  # v1 statements to explore
    env = engine.setup(corpus.root, "general", "internal")
    engine.mine_path(env, corpus.root / "policy.md")
    engine.memory_sources(env, "claude_code", enabled=True)
    engine.memory_sources(env, "cursor", enabled=True)
    engine.memory_cycle(env)
    return env


def _ids(body: dict[str, Any], group: str = "") -> list[str]:
    return [n["id"] for n in body["nodes"] if not group or n["group"] == group]


def _edges(body: dict[str, Any], kind: str) -> set[tuple[str, str]]:
    return {(e["src"], e["dst"]) for e in body["edges"] if e["type"] == kind}


def _a_pointer(engine: Engine, env_id: str) -> dict[str, Any]:
    nodes = engine.memory_pointers(env_id)["nodes"]
    return next(n for n in nodes if str(n["id"]).startswith(("PT-", "PF-")))


# -- the overview and the projections ---------------------------------------------------------


def test_overview_clusters_the_whole_environment(engine: Engine, env_id: str) -> None:
    body = engine.graph_view(env_id)
    groups = {n["group"] for n in body["nodes"]}
    assert "cluster" in groups
    sources = {n["id"] for n in body["nodes"] if n["id"].startswith("CL:source:")}
    assert {"CL:source:claude_code", "CL:source:cursor"} <= sources
    assert any(n["id"].startswith("CL:kind:") for n in body["nodes"])
    # every pointer cluster is joined to the app its evidence came from, with a count
    joins = [e for e in body["edges"] if e["type"] == "evidence"]
    assert joins
    assert all(e["count"] > 0 for e in joins)
    assert body["totals"]["turns"] > 0
    assert body["shown"] <= body["limit"]
    assert "ME" not in _ids(body)  # no Me node registered


def test_overview_shows_the_me_node_withheld(engine: Engine, env_id: str) -> None:
    engine.me_init()
    me = next(n for n in engine.graph_view(env_id)["nodes"] if n["id"] == "ME")
    assert me["withheld"] is True
    assert me["label"] == "Me (sealed)"
    assert engine.graph_node(env_id, "ME")["withheld"] is True


def test_session_episode_and_turn_views(engine: Engine, env_id: str) -> None:
    by_source = engine.graph_view(env_id, "source", "claude_code")
    sessions = _ids(by_source, "session")
    assert sessions
    session = engine.graph_view(env_id, "session", sessions[0])
    episodes = _ids(session, "episode")
    assert episodes
    assert (sessions[0], episodes[0]) in _edges(session, "contains")
    episode = engine.graph_view(env_id, "episode", episodes[0])
    turns = _ids(episode, "turn")
    assert turns
    assert all((episodes[0], t) in _edges(episode, "contains") for t in turns)
    assert episode["turns_total"] >= len(turns)


def test_a_pointer_shows_where_it_came_from(engine: Engine, env_id: str) -> None:
    pointer = _a_pointer(engine, env_id)
    around = engine.graph_neighbors(env_id, pointer["id"])
    evidence = {dst for src, dst in _edges(around, "evidence") if src == pointer["id"]}
    assert evidence
    assert all(e.startswith("TU-") for e in evidence)
    kind_view = engine.graph_view(
        env_id, "kind", str(engine.graph_node(env_id, pointer["id"])["kind"])
    )
    assert pointer["id"] in _ids(kind_view, "pointer")
    assert _edges(kind_view, "evidence")


def test_file_view_and_overview_files(engine: Engine, env_id: str) -> None:
    body = engine.graph_view(env_id)
    files = [n for n in body["nodes"] if n["group"] == "file"]
    assert files
    assert not any(str(n["label"]).startswith("/") for n in files)  # paths stay relative
    one = engine.graph_view(env_id, "file", files[0]["id"])
    assert files[0]["id"] in _ids(one)
    assert _ids(one, "episode")
    assert {(e, files[0]["id"]) for e in _ids(one, "episode")} & _edges(one, "touched")


def test_timeline_buckets_and_items(engine: Engine, env_id: str) -> None:
    body = engine.graph_timeline(env_id, bucket="day")
    assert body["buckets"]
    assert sum(b.get("episode", 0) for b in body["buckets"]) > 0
    assert body["items"]
    starts = [b["start"] for b in body["buckets"]]
    assert starts == sorted(starts)
    with pytest.raises(EngineError, match="CTX-QRY-002"):
        engine.graph_timeline(env_id, bucket="hour")


# -- filters, level of detail -------------------------------------------------------------------


def test_filters_narrow_and_never_widen(engine: Engine, env_id: str) -> None:
    pointer = _a_pointer(engine, env_id)
    kind = str(engine.graph_node(env_id, pointer["id"])["kind"])
    every = engine.graph_view(env_id, "kind", kind)
    strict = engine.graph_view(env_id, "kind", kind, {"min_trust": 0.99})
    assert len(_ids(strict, "pointer")) < len(_ids(every, "pointer"))
    assert strict["filters"]["min_trust"] == 0.99
    only_sessions = engine.graph_view(env_id, "source", "", {"groups": ["session"]})
    assert {n["group"] for n in only_sessions["nodes"]} <= {"session", "cluster"}
    for bad in ({"statuses": ["nope"]}, {"min_trust": 2}, {"labels": ["secret"]}, {"since": 3}):
        with pytest.raises(EngineError, match="CTX-QRY-002"):
            engine.graph_view(env_id, "overview", "", bad)
    with pytest.raises(EngineError, match="CTX-QRY-002"):
        engine.graph_view(env_id, "everything")


def test_level_of_detail_folds_what_does_not_fit(engine: Engine, env_id: str) -> None:
    full = engine.graph_view(env_id, "source", "", limit=1000)
    assert len(_ids(full, "session")) > 2
    capped = engine.graph_view(env_id, "source", "", limit=2)
    assert len(_ids(capped, "session")) == 2
    more = next(n for n in capped["nodes"] if n["group"] == "cluster")
    assert more["count"] == len(_ids(full, "session")) - 2
    assert more["expand"] == {"projection": "source", "key": "", "offset": 2}
    page = engine.graph_view(env_id, "source", "", limit=2, offset=2)
    assert not set(_ids(page, "session")) & set(_ids(capped, "session"))
    overview = engine.graph_view(env_id, limit=1)  # the overview's own clusters are not capped
    assert overview["shown"] == 1
    assert overview["folded"] > 0
    assert "CL:files" in _ids(overview)  # the files that did not fit, as one node


def test_episode_turns_are_paged(
    engine: Engine, env_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(graph, "TURN_PAGE", 2)
    session = _ids(engine.graph_view(env_id, "source", "claude_code"), "session")[0]
    episodes = _ids(engine.graph_view(env_id, "session", session), "episode")
    body = next(
        b
        for b in (engine.graph_view(env_id, "episode", e) for e in episodes)
        if b["turns_total"] > 2
    )
    assert len(_ids(body, "turn")) == 2
    more = next(n for n in body["nodes"] if n["id"].startswith("CL:more:episode:"))
    assert more["expand"]["offset"] == 2


# -- privacy -----------------------------------------------------------------------------------


def test_sealed_and_forgotten_nodes_are_placeholders(engine: Engine, env_id: str) -> None:
    pointer = _a_pointer(engine, env_id)
    text = str(engine.graph_node(env_id, pointer["id"])["text"])
    assert text
    engine.handles.with_env(
        env_id,
        lambda env: env.execute(
            "UPDATE mem_pointers SET sensitivity = 'sealed' WHERE id = ?", [pointer["id"]]
        ),
    )
    shown = engine.graph_neighbors(env_id, pointer["id"])
    node = next(n for n in shown["nodes"] if n["id"] == pointer["id"])
    assert node["withheld"] is True
    assert node["label"] == ""
    detail = engine.graph_node(env_id, pointer["id"])
    assert detail["text"] == ""
    assert text not in str(detail)
    other = next(n for n in engine.memory_pointers(env_id)["nodes"] if n["id"] != pointer["id"])
    engine.memory_forget(env_id, str(other["id"]))  # forgotten: a placeholder too
    gone = engine.graph_node(env_id, str(other["id"]))
    assert gone["withheld"] is True
    assert str(other["text"]) not in str(gone)
    assert str(other["text"]) not in str(engine.graph_neighbors(env_id, str(other["id"])))


def test_no_secret_reaches_any_view(engine: Engine, env_id: str) -> None:
    seen = [engine.graph_view(env_id), engine.graph_timeline(env_id, bucket="day")]
    for source in ("claude_code", "cursor"):
        for session in _ids(engine.graph_view(env_id, "source", source), "session"):
            body = engine.graph_view(env_id, "session", session)
            seen.append(body)
            seen.extend(engine.graph_view(env_id, "episode", e) for e in _ids(body, "episode"))
    dump = str(seen)
    for probe in LEAK_PROBES:
        assert probe not in dump


# -- node detail -------------------------------------------------------------------------------


def test_pointer_detail_explains_how_it_works(engine: Engine, env_id: str) -> None:
    pointer = _a_pointer(engine, env_id)
    body = engine.graph_node(env_id, pointer["id"])
    for key in ("kind", "trust", "strength", "sensitivity", "status", "trust_parts", "evidence"):
        assert key in body, key
    assert body["decay"]["state"] in {"fresh", "fading", "decayed", "kept by a person"}
    assert body["decay"]["half_life_days"] > 0
    assert body["sources"]
    assert pointer["id"] in {c["id"] for c in body["chain"]}
    with pytest.raises(EngineError, match="CTX-QRY-001"):
        engine.graph_node(env_id, "PT-doesnotexist")
    with pytest.raises(EngineError, match="CTX-QRY-002"):
        engine.graph_node(env_id, "CL:source:cursor")


# -- explain recall ----------------------------------------------------------------------------


def test_explain_recall_shows_every_factor(engine: Engine, env_id: str) -> None:
    plain = engine.memory_recall(env_id, QUESTION)
    body = engine.memory_explain(env_id, QUESTION)
    assert [n["id"] for n in body["nodes"]] == [n["id"] for n in plain["nodes"]]  # same ranking
    explained = body["explain"]
    assert explained["candidates"]
    first = explained["candidates"][0]
    for key in (
        "vector_rank",
        "keyword_rank",
        "rrf",
        "trust_factor",
        "strength_factor",
        "pointer_boost",
        "score",
        "outcome",
    ):
        assert key in first, key
    assert first["outcome"] in {"delivered", "delivered_as_evidence"}
    assert first["score"] == pytest.approx(
        first["rrf"] * first["trust_factor"] * first["strength_factor"] * first["pointer_boost"],
        rel=1e-3,
    )
    assert body["sufficiency"]["verdict"] in {"SUFFICIENT", "LIKELY_SUFFICIENT", "INSUFFICIENT"}
    assert body["sufficiency"]["reasons"]
    assert explained["formula"].startswith("score = RRF")
    assert isinstance(explained["agreement"]["shared"], list)
    tight = engine.memory_explain(env_id, QUESTION, budget=200)["explain"]["candidates"]
    assert any(c["outcome"] == "cut_by_budget" for c in tight)


# -- link / unlink (ADR-069 D5) ------------------------------------------------------------------


def test_link_unlink_and_undo(engine: Engine, env_id: str) -> None:
    pointer = _a_pointer(engine, env_id)
    session = _ids(engine.graph_view(env_id, "source", "cursor"), "session")[0]
    episode = _ids(engine.graph_view(env_id, "session", session), "episode")[0]
    draft = {"action": "link", "node_id": pointer["id"], "other_id": episode, "why": "same topic"}
    seen = engine.teach_preview(env_id, draft)
    assert [c["field"] for c in seen["changes"]] == ["link"]
    assert not engine.teach_log(env_id)["entries"]  # a preview writes nothing
    linked = engine.teach_apply(env_id, {**draft, "base": seen["base"]}, "ui")
    assert linked["event"] == "nodes.linked"
    around = engine.graph_neighbors(env_id, pointer["id"])
    assert episode in _ids(around)
    assert any(e["type"] == "human" for e in around["edges"])
    detail = engine.graph_node(env_id, episode)
    assert [lk["tx"] for lk in detail["links"] if lk["type"] == "human"] == [linked["tx"]]
    with pytest.raises(EngineError, match="CTX-TCH-090"):  # already linked
        engine.teach_apply(env_id, draft, "cli")
    undone = engine.teach_apply(env_id, {"action": "undo", "node_id": linked["tx"]}, "cli")
    assert undone["event"] == "teach.undone"
    assert not [lk for lk in engine.graph_node(env_id, episode)["links"] if lk["type"] == "human"]
    engine.teach_apply(env_id, draft, "cli")
    gone = engine.teach_apply(
        env_id, {"action": "unlink", "node_id": episode, "other_id": pointer["id"]}, "cli"
    )
    assert gone["event"] == "nodes.unlinked"
    engine.teach_apply(env_id, {"action": "undo", "node_id": gone["tx"]}, "cli")
    assert [lk for lk in engine.graph_node(env_id, episode)["links"] if lk["type"] == "human"]


def test_only_a_persons_links_can_be_unlinked(engine: Engine, env_id: str) -> None:
    session = _ids(engine.graph_view(env_id, "source", "claude_code"), "session")[0]
    body = engine.graph_view(env_id, "session", session)
    src, dst = next(iter(_edges(body, "contains")))
    with pytest.raises(EngineError, match="CTX-TCH-090"):
        engine.teach_apply(env_id, {"action": "unlink", "node_id": src, "other_id": dst}, "cli")
    with pytest.raises(EngineError, match="CTX-QRY-001"):
        engine.teach_apply(
            env_id, {"action": "link", "node_id": src, "other_id": "EP-missing"}, "cli"
        )
    for bad in ("ME", "CL:files", "TX-123"):
        with pytest.raises(EngineError):
            engine.teach_apply(env_id, {"action": "link", "node_id": src, "other_id": bad}, "cli")


def test_forgetting_an_end_drops_the_link_and_blocks_its_return(
    engine: Engine, env_id: str
) -> None:
    pointer = _a_pointer(engine, env_id)
    other = next(
        n["id"] for n in engine.memory_pointers(env_id)["nodes"] if n["id"] != pointer["id"]
    )
    engine.teach_apply(
        env_id, {"action": "link", "node_id": pointer["id"], "other_id": other}, "cli"
    )
    gone = engine.teach_apply(
        env_id, {"action": "unlink", "node_id": pointer["id"], "other_id": other}, "cli"
    )
    engine.memory_forget(env_id, other)
    with pytest.raises(EngineError, match="CTX-TCH-094"):
        engine.teach_apply(env_id, {"action": "undo", "node_id": gone["tx"]}, "cli")


def test_a_link_is_an_event_the_explorer_sees(engine: Engine, env_id: str) -> None:
    after = int(engine.events_poll(0, 0.0, env_id)["next_seq"])
    pointer = _a_pointer(engine, env_id)
    other = next(
        n["id"] for n in engine.memory_pointers(env_id)["nodes"] if n["id"] != pointer["id"]
    )
    engine.teach_apply(
        env_id, {"action": "link", "node_id": pointer["id"], "other_id": other}, "cli"
    )
    events = engine.events_poll(after, 1.0, env_id)["events"]
    assert [e["type"] for e in events] == ["nodes.linked"]
    assert set(events[0]["ids"]) >= {pointer["id"], other}
    assert str(pointer["text"]) not in str(events)  # ids and counts only, never node text


# -- review regressions (2026-11-17) --------------------------------------------------------------


def _sql(engine: Engine, env_id: str, sql: str, params: list[object]) -> None:
    engine.handles.with_env(env_id, lambda env: env.execute(sql, params))


def _corrected(engine: Engine, env_id: str) -> tuple[str, str]:
    """A pointer corrected by a person: (old, new)."""
    old = _a_pointer(engine, env_id)["id"]
    done = engine.teach_apply(
        env_id,
        {
            "action": "correct",
            "node_id": old,
            "text": "Use the structured logger.",
            "human_asserted": True,
        },
        "cli",
    )
    return old, str(done["result_id"])


def test_statements_are_explored_and_a_sealed_one_shows_no_text(
    engine: Engine, env_id: str
) -> None:
    body = engine.graph_view(env_id, "statements", "")
    statement = next(n for n in body["nodes"] if n["group"] == "statement")
    assert _edges(body, "contains")  # the asset that holds it
    assert "GRAPH-CANARY" in str(engine.graph_node(env_id, statement["id"]))
    engine.teach_apply(
        env_id, {"action": "annotate", "node_id": statement["id"], "why": "GRAPH-NOTE"}, "cli"
    )
    _sql(
        engine,
        env_id,
        "UPDATE statements SET sensitivity = 'sealed' WHERE id = ?",
        [statement["id"]],
    )
    detail = engine.graph_node(env_id, statement["id"])
    assert detail["withheld"] is True
    assert "GRAPH-CANARY" not in str(detail)
    assert "GRAPH-NOTE" not in str(detail)
    assert "GRAPH-CANARY" not in str(engine.graph_view(env_id, "statements", ""))


def test_a_sealed_predecessor_is_scrubbed_from_the_chain(engine: Engine, env_id: str) -> None:
    old, new = _corrected(engine, env_id)
    before = next(c["text"] for c in engine.graph_node(env_id, new)["chain"] if c["id"] == old)
    assert before
    _sql(engine, env_id, "UPDATE mem_pointers SET sensitivity = 'sealed' WHERE id = ?", [old])
    detail = engine.graph_node(env_id, new)
    assert [c["text"] for c in detail["chain"] if c["id"] == old] == [""]
    assert before not in str(detail)
    assert detail["text"] == "Use the structured logger."  # the visible one still shows


def test_forgetting_an_episode_drops_its_files_links_and_notes(engine: Engine, env_id: str) -> None:
    pointer = _a_pointer(engine, env_id)["id"]
    session = _ids(engine.graph_view(env_id, "source", "claude_code"), "session")[0]
    episode = _ids(engine.graph_view(env_id, "session", session), "episode")[0]
    assert engine.graph_node(env_id, episode)["files"]
    engine.teach_apply(
        env_id,
        {"action": "link", "node_id": pointer, "other_id": episode, "why": "payroll migration"},
        "cli",
    )
    engine.memory_forget(env_id, episode)
    detail = engine.graph_node(env_id, episode)
    assert detail["withheld"] is True
    assert detail["files"] == []
    assert detail["links"] == []
    assert episode not in _ids(engine.graph_neighbors(env_id, pointer))
    entry = next(e for e in engine.teach_log(env_id)["entries"] if e["action"] == "link")
    assert entry["why"] == ""
    assert entry["scrubbed"] is True


def test_undoing_an_old_link_never_removes_a_newer_one(engine: Engine, env_id: str) -> None:
    a, b = [n["id"] for n in engine.memory_pointers(env_id)["nodes"]][:2]
    draft = {"action": "link", "node_id": a, "other_id": b}
    first = engine.teach_apply(env_id, draft, "cli")
    engine.teach_apply(env_id, {**draft, "action": "unlink"}, "cli")
    third = engine.teach_apply(env_id, draft, "cli")
    with pytest.raises(EngineError, match="CTX-TCH-094"):
        engine.teach_apply(env_id, {"action": "undo", "node_id": first["tx"]}, "cli")
    assert [lk for lk in engine.graph_node(env_id, a)["links"] if lk["type"] == "human"]
    engine.teach_apply(env_id, {"action": "undo", "node_id": third["tx"]}, "cli")
    assert not [lk for lk in engine.graph_node(env_id, a)["links"] if lk["type"] == "human"]


def test_timeline_items_respect_the_window(engine: Engine, env_id: str) -> None:
    every = engine.graph_timeline(env_id, bucket="day")
    latest = max(n["at"] for n in every["items"] if n["group"] == "session")
    body = engine.graph_timeline(env_id, {"since": latest}, bucket="day", limit=3)
    assert body["items"]
    assert all(n["at"] >= latest for n in body["items"])


def test_overflow_clusters_open_the_next_page(engine: Engine, env_id: str) -> None:
    kind = str(engine.graph_node(env_id, _a_pointer(engine, env_id)["id"])["kind"])
    every = _ids(engine.graph_view(env_id, "kind", kind, limit=1000), "pointer")
    if len(every) < 2:
        kind = "preference"
        every = _ids(engine.graph_view(env_id, "kind", kind, limit=1000), "pointer")
    first = engine.graph_view(env_id, "kind", kind, limit=1)
    more = next(n for n in first["nodes"] if n["group"] == "cluster")
    assert more["expand"]["offset"] == 1
    assert more["count"] == len(every) - 1
    second = engine.graph_view(env_id, "kind", kind, limit=1, offset=1)
    assert set(_ids(second, "pointer")) - set(_ids(first, "pointer"))
    # A file view pages its episodes the same way: the busiest file has more than one.
    busiest = next(n for n in engine.graph_view(env_id)["nodes"] if n["group"] == "file")
    assert int(busiest["count"]) > 1
    one = engine.graph_view(env_id, "file", busiest["id"], limit=2)  # the file and one episode
    assert len(_ids(one, "episode")) == 1
    rest = next(n for n in one["nodes"] if n["group"] == "cluster")
    assert rest["expand"] == {"projection": "file", "key": busiest["id"], "offset": 1}
    page = engine.graph_view(env_id, "file", busiest["id"], limit=2, offset=1)
    assert _ids(page, "episode") != _ids(one, "episode")


def test_no_phantom_turns_cluster(engine: Engine, env_id: str) -> None:
    for session in _ids(engine.graph_view(env_id, "source", ""), "session"):
        for episode in _ids(engine.graph_view(env_id, "session", session), "episode"):
            body = engine.graph_view(env_id, "episode", episode)
            turns = _ids(body, "turn")
            clusters = [n for n in body["nodes"] if n["id"].startswith("CL:more:episode:")]
            assert body["turns_total"] >= len(turns)
            if body["turns_total"] == len(turns):
                assert not clusters, episode


def test_context_nodes_follow_the_label_filter(engine: Engine, env_id: str) -> None:
    old, _new = _corrected(engine, env_id)
    kind = str(engine.graph_node(env_id, old)["kind"])
    assert old in _ids(engine.graph_view(env_id, "kind", kind))  # shown for the chain
    _sql(engine, env_id, "UPDATE mem_pointers SET sensitivity = 'confidential' WHERE id = ?", [old])
    narrowed = engine.graph_view(env_id, "kind", kind, {"labels": ["internal", "personal"]})
    assert old not in _ids(narrowed)


def test_resegmenting_episodes_keeps_a_persons_links(engine: Engine, env_id: str) -> None:
    from koku.memory.store import MemoryStore, now_utc  # noqa: PLC0415

    pointer = _a_pointer(engine, env_id)["id"]
    session = _ids(engine.graph_view(env_id, "source", "claude_code"), "session")[0]
    episode = _ids(engine.graph_view(env_id, "session", session), "episode")[0]
    engine.teach_apply(env_id, {"action": "link", "node_id": pointer, "other_id": episode}, "cli")
    engine.handles.with_env(
        env_id, lambda env: MemoryStore(env).put_episodes(session, [], now_utc())
    )
    kept = engine.handles.with_env(
        env_id,
        lambda env: env.execute(
            "SELECT count(*) FROM mem_links WHERE link_type = 'human'"
        ).fetchone()[0],
    )
    assert kept == 1
    assert episode not in _ids(engine.graph_neighbors(env_id, pointer))  # a gone end is skipped


def test_link_ids_with_the_separator_are_refused(engine: Engine, env_id: str) -> None:
    pointer = _a_pointer(engine, env_id)["id"]
    with pytest.raises(EngineError, match="CTX-TCH-090"):
        engine.teach_apply(
            env_id, {"action": "link", "node_id": pointer, "other_id": "path:a|b"}, "cli"
        )


def test_every_kind_of_node_opens_and_explains(engine: Engine, env_id: str) -> None:
    statements = engine.graph_view(env_id, "statements", "")
    statement = next(n["id"] for n in statements["nodes"] if n["group"] == "statement")
    around = engine.graph_neighbors(env_id, statement)
    assert statement in _ids(around)
    for concept in _ids(statements, "concept")[:1]:
        assert concept in _ids(engine.graph_neighbors(env_id, concept))
        assert engine.graph_node(env_id, concept)["group"] == "concept"
    asset = next(n["id"] for n in around["nodes"] if n["group"] == "file")
    assert statement in _ids(engine.graph_view(env_id, "file", asset))
    assert engine.graph_node(env_id, asset)["path"] == "policy.md"
    detail = engine.graph_node(env_id, statement)
    assert detail["evidence"][0]["path"] == "policy.md"
    session = _ids(engine.graph_view(env_id, "source", "cursor"), "session")[0]
    assert engine.graph_node(env_id, session)["episodes"] >= 1
    episode = _ids(engine.graph_view(env_id, "session", session), "episode")[0]
    turn = _ids(engine.graph_view(env_id, "episode", episode), "turn")[0]
    turn_detail = engine.graph_node(env_id, turn)
    assert turn_detail["text"]
    assert turn in _ids(engine.graph_neighbors(env_id, turn))
    assert _ids(engine.graph_view(env_id, "file", ""), "file")
    assert engine.graph_view(env_id, "statements", "nope")["shown"] == 0
    with pytest.raises(EngineError, match="CTX-QRY-001"):
        engine.graph_neighbors(env_id, "XX-unknown")


def test_filters_parse_every_wire_form(engine: Engine, env_id: str) -> None:
    body = engine.graph_view(
        env_id,
        "source",
        "",
        {
            "groups": "session,episode",
            "sources": ["cursor"],
            "since": "2026-01-01T00:00:00Z",
            "until": "2027-01-01",
            "labels": ["internal", "personal"],
            "statuses": ["active", "superseded"],
            "min_trust": "0.1",
        },
    )
    assert {n.get("source") for n in body["nodes"] if n["group"] == "session"} <= {"cursor"}
    assert body["filters"]["groups"] == ["session", "episode"]
    for bad in (
        {"since": "yesterday"},
        {"min_trust": "lots"},
        {"groups": [1]},
        {"min_trust": True},
    ):
        with pytest.raises(EngineError, match="CTX-QRY-002"):
            engine.graph_view(env_id, "overview", "", bad)
    month = engine.graph_timeline(env_id, {"groups": ["pointer"]}, bucket="month")
    assert all(set(b) <= {"start", "pointer"} for b in month["buckets"])


# -- full audit regressions (2026-11-17, second pass) ---------------------------------------------


def _links(engine: Engine, env_id: str, sql: str, params: list[object]) -> list[tuple]:
    return engine.handles.with_env(env_id, lambda env: env.execute(sql, params).fetchall())


def test_forgetting_a_turn_drops_the_threads_its_files_made(engine: Engine, env_id: str) -> None:
    pairs = _links(
        engine, env_id, "SELECT src_id, dst_id FROM mem_links WHERE link_type = 'same_thread'", []
    )
    assert pairs
    episode = str(pairs[0][0])
    turn = _links(engine, env_id, "SELECT id FROM mem_turns WHERE episode_id = ?", [episode])
    engine.memory_forget(env_id, str(turn[0][0]))
    left = _links(
        engine,
        env_id,
        "SELECT 1 FROM mem_links WHERE link_type = 'same_thread' AND (src_id = ? OR dst_id = ?)",
        [episode, episode],
    )
    assert left == []  # the next cycle rebuilds what the remaining files still share


def test_an_episode_view_shows_its_own_human_links(engine: Engine, env_id: str) -> None:
    pointer = _a_pointer(engine, env_id)["id"]
    session = _ids(engine.graph_view(env_id, "source", "cursor"), "session")[0]
    episode = _ids(engine.graph_view(env_id, "session", session), "episode")[0]
    engine.teach_apply(env_id, {"action": "link", "node_id": pointer, "other_id": episode}, "cli")
    for body in (
        engine.graph_view(env_id, "episode", episode),
        engine.graph_neighbors(env_id, episode),
    ):
        assert pointer in _ids(body)
        assert any(e["type"] == "human" for e in body["edges"])


def test_the_file_list_pages(engine: Engine, env_id: str) -> None:
    every = _ids(engine.graph_view(env_id, "file", "", limit=1000), "file")
    assert len(every) > 1
    first = engine.graph_view(env_id, "file", "", limit=1)
    more = next(n for n in first["nodes"] if n["group"] == "cluster")
    assert more["expand"]["offset"] == 1
    assert more["count"] == len(every) - 1
    second = engine.graph_view(env_id, "file", "", limit=1, offset=1)
    assert _ids(second, "file") != _ids(first, "file")
    overview = engine.graph_view(env_id, limit=1)
    files = next(n for n in overview["nodes"] if n["id"] == "CL:files")
    assert files["expand"]["offset"] == 1


def test_a_forgotten_episode_cannot_be_linked(engine: Engine, env_id: str) -> None:
    pointer = _a_pointer(engine, env_id)["id"]
    session = _ids(engine.graph_view(env_id, "source", "claude_code"), "session")[0]
    episode = _ids(engine.graph_view(env_id, "session", session), "episode")[0]
    engine.memory_forget(env_id, episode)
    with pytest.raises(EngineError, match="CTX-QRY-001"):
        engine.teach_apply(
            env_id, {"action": "link", "node_id": pointer, "other_id": episode}, "cli"
        )


def test_a_malformed_evidence_value_does_not_break_the_explorer(
    engine: Engine, env_id: str
) -> None:
    pointer = _a_pointer(engine, env_id)["id"]
    kind = str(engine.graph_node(env_id, pointer)["kind"])
    _sql(engine, env_id, "UPDATE mem_pointers SET evidence = 'not json' WHERE id = ?", [pointer])
    assert engine.graph_view(env_id)["nodes"]
    assert engine.graph_view(env_id, "kind", kind)["nodes"]


def test_a_two_node_change_needs_the_whole_preview(engine: Engine, env_id: str) -> None:
    a, b = [n["id"] for n in engine.memory_pointers(env_id, kind="preference")["nodes"]][:2]
    draft = {"action": "keep_both", "node_id": a, "other_id": b}
    seen = engine.teach_preview(env_id, draft)
    with pytest.raises(EngineError, match="CTX-TCH-093"):  # one node's base is not enough
        engine.teach_apply(env_id, {**draft, "base": seen["bases"][a]}, "ui")
    done = engine.teach_apply(env_id, {**draft, "base": seen["base"]}, "ui")
    assert done["action"] == "keep_both"


def test_explain_withholds_a_sealed_node(engine: Engine, env_id: str) -> None:
    pointer = _a_pointer(engine, env_id)["id"]
    text = str(engine.teach_explain(env_id, pointer)["text"])
    assert text
    _sql(engine, env_id, "UPDATE mem_pointers SET sensitivity = 'sealed' WHERE id = ?", [pointer])
    body = engine.teach_explain(env_id, pointer)
    assert body["withheld"] is True
    assert text not in str(body)
