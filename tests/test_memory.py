"""The memory pipeline: episodes, links, recall, sufficiency, forgetting and decay (docs/v2/04)."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.memory import decay
from koku.memory.consolidate import build_episode, consolidate, segment
from koku.memory.decay import FLOOR, strength
from koku.memory.ingest import ingest
from koku.memory.link import link
from koku.memory.recall import Query, _apply_rerank, _sufficiency, _top_term_coverage, recall
from koku.memory.store import MemoryStore
from koku.redact import Redactor
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.vector.embed import HashingEmbedder, quantize
from koku.vector.index import embed_missing
from tests.support import NOW, Corpus, build_memory, claude_line, turn_row, write_session


def test_ingest_counts_and_idempotence(store: MemoryStore, corpus: Corpus, adapters: list) -> None:
    counts = build_memory(store, corpus, adapters)
    assert counts["turns_stored"] > 15
    assert counts["outside_boundary"] >= 3
    first = store.counts()
    again = ingest(store.env, corpus.root, adapters, redactor=Redactor())
    assert again.get("turns_stored", 0) == 0
    consolidate(store)
    assert store.counts()["turns"] == first["turns"]


def test_nothing_without_opt_in(env, corpus: Corpus, adapters: list) -> None:
    counts = ingest(env, corpus.root, adapters, redactor=Redactor())
    assert counts.get("turns_stored", 0) == 0
    assert counts["source_not_opted_in:claude_code"] == 1


def test_pointers_cite_evidence_and_supersede(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    build_memory(store, corpus, adapters)
    every = store.pointers(statuses=("active", "superseded", "decayed"))
    assert every
    turn_ids = set(store.turns(e["node_id"] for p in every for e in p.evidence))
    for p in every:
        assert p.evidence
        assert {e["node_id"] for e in p.evidence} <= turn_ids
    decisions = {p.object: p for p in every if p.kind == "decision"}
    assert decisions["pnpm"].status == "superseded"
    assert decisions["pnpm"].superseded_by == decisions["bun"].id
    assert decisions["bun"].status == "active"
    tabs = [p for p in every if p.kind == "preference" and "tabs" in p.subject]
    assert {p.status for p in tabs} == {"active", "superseded"}
    assert next(p for p in tabs if p.status == "active").polarity == "avoid"
    threads = [p for p in every if p.kind == "open_thread"]
    assert threads
    assert threads[0].status == "superseded"  # closed by "fixed and merged"
    recurring = [p for p in every if p.text.startswith("Recurring correction")]
    assert recurring
    assert recurring[0].sensitivity == "personal"


def test_cross_app_thread_and_file_links(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    build_memory(store, corpus, adapters)
    rows = store.env.execute(
        "SELECT l.src_id, l.dst_id FROM mem_links l WHERE link_type = 'same_thread'"
    ).fetchall()
    sources = set()
    for src, dst in rows:
        for node in (src, dst):
            session = store.episodes([node])[0].session_id
            sources.add(store.session_meta([session])[session]["source"])
    assert sources == {"claude_code", "cursor"}
    touched = store.env.execute(
        "SELECT dst_id FROM mem_links WHERE link_type = 'touched'"
    ).fetchall()
    assert ("path:web/package.json",) in touched


def test_recall_answers_what_was_decided_and_why(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    build_memory(store, corpus, adapters)
    body = recall(
        store,
        Query("what did I decide about the frontend package manager and why?"),
        HashingEmbedder(),
    )
    nodes = body["nodes"]
    texts = " ".join(str(n["text"]) for n in nodes)
    assert "bun" in texts
    assert any(n["kind"] == "decision" for n in nodes)
    assert body["coverage"]["encoder"] == "hash-768-v1"
    assert body["tokens"] <= 1200 * 0.9
    assert body["sufficiency"]["verdict"] in {"SUFFICIENT", "LIKELY_SUFFICIENT"}


def test_recall_time_window_and_kinds(store: MemoryStore, corpus: Corpus, adapters: list) -> None:
    build_memory(store, corpus, adapters)
    october_start = recall(
        store,
        Query(
            "invoice storage",
            since=datetime(2026, 10, 1, tzinfo=UTC),
            until=datetime(2026, 10, 3, tzinfo=UTC),
            kinds=("turn",),
        ),
        None,
    )
    assert october_start["nodes"]
    assert all(n["kind"] == "turn" and n["at"] <= "2026-10-03" for n in october_start["nodes"])
    assert october_start["coverage"]["encoder"] == "fts-only"


def test_recall_with_nothing_matching(store: MemoryStore, corpus: Corpus, adapters: list) -> None:
    build_memory(store, corpus, adapters)
    body = recall(store, Query("zzqx unrelated words"), None)
    assert body["nodes"] == []
    assert body["sufficiency"]["verdict"] == "INSUFFICIENT"


def test_forget_tombstones_and_blocks_reingest(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    build_memory(store, corpus, adapters)
    turn_id = store.env.execute(
        "SELECT id FROM mem_turns WHERE text LIKE '%pnpm instead of npm%'"
    ).fetchone()[0]
    result = decay.forget(store, turn_id, "test")
    assert result["turns_forgotten"] == 1
    assert (
        store.env.execute("SELECT text FROM mem_turns WHERE id = ?", [turn_id]).fetchone()[0] == ""
    )
    forgotten = store.pointers(statuses=("forgotten",))
    assert any(p.kind == "decision" for p in forgotten)
    store.env.execute("DELETE FROM mem_cursors")
    counts = ingest(store.env, corpus.root, adapters, redactor=Redactor())
    assert counts["tombstoned"] >= 1
    assert "pnpm instead of npm" not in " ".join(
        str(r[0]) for r in store.env.execute("SELECT text FROM mem_turns").fetchall()
    )


def test_decay_retires_old_pointers(store: MemoryStore, corpus: Corpus, adapters: list) -> None:
    build_memory(store, corpus, adapters)
    result = decay.apply(store, when=NOW + timedelta(days=400))
    assert result["decayed"] > 0
    assert not store.pointers()


def test_episode_embedding_follows_text_changes(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    build_memory(store, corpus, adapters)
    assert embed_missing(store, HashingEmbedder())["embedded"] == 0
    store.env.execute("UPDATE mem_episodes SET summary = summary || ' edited'")
    assert embed_missing(store, HashingEmbedder())["embedded"] > 0


T0 = datetime(2026, 10, 2, 9, tzinfo=UTC)


def test_segmentation_and_episode_fields() -> None:
    gaps = [
        turn_row(0, "user", "storage options for invoices"),
        turn_row(1, "assistant", "blob store please", minutes=1),
        turn_row(2, "user", "back after lunch: storage again", minutes=120),
        turn_row(3, "user", "compacted summary of the work", minutes=121, kind="summary"),
    ]
    assert [[t.seq for t in run] for run in segment(gaps)] == [[0, 1], [2], [3]]
    same = [
        turn_row(i, "user", "invoice storage blob encryption settings", minutes=i) for i in range(6)
    ]
    shift = turn_row(
        6, "user", "completely different gardening tomatoes watering schedule", minutes=7
    )
    assert len(segment([*same, shift])) == 2  # topic shift after six turns
    ep = build_episode(
        "SE-1",
        [
            turn_row(0, "user", "pick the invoice storage backend"),
            turn_row(
                1,
                "assistant",
                "Edit src/a.py",
                kind="tool_call",
                files=("src/a.py",),
                sensitivity="personal",
            ),
            turn_row(2, "assistant", "thanks", minutes=2),
        ],
    )
    assert (ep.title, ep.files, ep.sensitivity) == (
        "pick the invoice storage backend",
        ("src/a.py",),
        "personal",
    )
    assert (ep.first_seq, ep.last_seq) == (0, 2)
    assert "→ thanks" in ep.summary


def test_hashing_encoder_quantization_and_decay() -> None:
    enc = HashingEmbedder()
    a, b, c = enc.encode(
        ["invoice storage backend", "storage backend for invoices", "gardening tomatoes"]
    )
    assert enc.encode(["invoice storage backend"])[0] == a  # deterministic
    assert (enc.model_id, len(a)) == ("hash-768-v1", enc.dim)

    def cos(x: list[float], y: list[float]) -> float:
        return sum(i * j for i, j in zip(x, y, strict=True))

    assert cos(a, b) > cos(a, c)  # lexical: shared words score higher
    assert quantize([1.0, -1.0, 0.5, 0.0]) == [127, -127, 64, 0]
    assert strength(0, 45) == 1.0
    assert math.isclose(strength(45, 45), 0.5)
    assert strength(45 * 3, 45) < FLOOR


def test_source_filter_keeps_other_sources_pointers_out(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    build_memory(store, corpus, adapters)
    for source in ("cursor", "claude_code"):
        pack = recall(
            store,
            Query("decide prefer always never invoice", budget=4000, sources=(source,)),
            HashingEmbedder(),
        )
        nodes = pack["nodes"]
        assert isinstance(nodes, list)
        assert nodes
        for node in nodes:
            if "evidence_of" in node:
                continue
            assert source in str(node["source"]).split(","), node


def test_sufficiency_verdict() -> None:
    pack = {
        "nodes": [
            {"id": "PT-1", "kind": "decision"},
            {"id": "TU-1", "kind": "turn", "evidence_of": "PT-1"},
            {"id": "TU-2", "kind": "turn"},
        ]
    }
    # Every candidate fit: never SUFFICIENT. A clear gap to a node left out: SUFFICIENT (the
    # evidence turn beside the pointer is not a ranked node).
    assert _sufficiency([(0.9, "PT-1"), (0.1, "TU-2")], pack)["verdict"] == "LIKELY_SUFFICIENT"
    assert (
        _sufficiency([(0.9, "PT-1"), (0.8, "TU-2"), (0.1, "TU-3")], pack)["verdict"] == "SUFFICIENT"
    )
    one = {"nodes": [{"id": "TU-1", "kind": "turn"}]}
    scored = [(0.9, "TU-1"), (0.1, "TU-2")]
    assert _sufficiency(scored, one, agree=False)["verdict"] == "INSUFFICIENT"  # rankings disagree
    assert _sufficiency(scored, one, agree=True)["verdict"] == "LIKELY_SUFFICIENT"
    assert _sufficiency(scored, one)["verdict"] == "LIKELY_SUFFICIENT"  # keyword-only
    # Low query term coverage abstains in both keyword-only and hybrid modes (issue #14).
    assert _sufficiency(scored, one, term_coverage=0.20)["verdict"] == "INSUFFICIENT"
    assert _sufficiency(scored, one, term_coverage=0.50)["verdict"] == "LIKELY_SUFFICIENT"
    assert _sufficiency(scored, one, agree=True, term_coverage=0.15)["verdict"] == "INSUFFICIENT"
    assert (
        _sufficiency(scored, one, agree=True, term_coverage=0.30)["verdict"] == "LIKELY_SUFFICIENT"
    )
    # Dense semantic encoders with agreeing rankings allow zero-overlap paraphrases,
    # while disagreeing rankings still abstain.
    assert (
        _sufficiency(scored, one, agree=True, term_coverage=0.0, semantic=True)["verdict"]
        == "LIKELY_SUFFICIENT"
    )
    assert (
        _sufficiency(scored, one, agree=False, term_coverage=0.0, semantic=True)["verdict"]
        == "INSUFFICIENT"
    )
    # _top_term_coverage skips short queries (<3 content words) and unions top 5 delivered nodes.
    assert _top_term_coverage("bun frontend", one) is None
    assert _top_term_coverage("frontend package manager bun", {"nodes": []}) == 0.0
    multi = {
        "nodes": [
            {"id": "PT-1", "text": "Use bun for frontend"},
            {"id": "TU-1", "text": "We switched the package manager"},
        ]
    }
    assert _top_term_coverage("frontend package manager bun", multi) == 1.0


def test_apply_rerank_promotes_cross_encoder_match_and_degrades_on_error() -> None:
    class _FakeReranker:
        def rerank(self, query: str, passages: list[tuple[str, str]]) -> dict[str, float]:
            assert query == "package manager"
            return {pid: (0.95 if pid == "TU-2" else 0.10) for pid, _ in passages}

    class _BrokenReranker:
        def rerank(self, query: str, passages: list[tuple[str, str]]) -> dict[str, float]:
            raise RuntimeError("boom")

    scored = [(0.9, "TU-1"), (0.5, "TU-2")]
    nodes: dict[str, dict[str, object]] = {
        "TU-1": {"text": "generic note"},
        "TU-2": {"text": "use bun as package manager"},
    }
    promoted = _apply_rerank("package manager", scored, nodes, _FakeReranker())  # type: ignore[arg-type]
    assert promoted[0][1] == "TU-2"
    fallback = _apply_rerank("package manager", scored, nodes, _BrokenReranker())  # type: ignore[arg-type]
    assert fallback == scored


def test_forget_leaves_no_derived_text(store: MemoryStore, corpus: Corpus, adapters: list) -> None:
    build_memory(store, corpus, adapters)
    target = next(p for p in store.pointers() if len(p.evidence) >= 2)
    decay.forget(store, target.evidence[-1]["node_id"], "test")  # one of several evidence turns
    (after,) = store.pointers(ids=[target.id])
    assert after.status == "forgotten"
    assert (after.text, after.subject, after.object) == ("", "", "")
    vectors = store.env.execute("SELECT count(*) FROM mem_vectors WHERE node_id = ?", [target.id])
    assert vectors.fetchone() == (0,)
    session = str(
        store.env.execute("SELECT id FROM mem_sessions WHERE title <> '' LIMIT 1").fetchone()[0]
    )
    decay.forget(store, session, "test")
    assert not store.session_meta([session])[session].get("title")


def test_forgotten_recurring_preference_stays_forgotten(store: MemoryStore, corpus: Corpus) -> None:
    adapters = [ClaudeCodeAdapter(corpus.claude)]
    root = corpus.root

    def correction(n: int) -> list[str]:
        day = f"2026-10-{10 + n:02d}T10:00:"
        return [
            claude_line(
                root, f"c{n}", f"c{n}a", "assistant", day + "00Z", "I removed the retry loop."
            ),
            claude_line(
                root,
                f"c{n}",
                f"c{n}u",
                "user",
                day + "30Z",
                # The third sentence differs per session so the turn is not a repeated template;
                # the correction uses the first two, so every session reinforces the same key.
                "No, you broke the invoice export retry again. Keep the retry loop. "
                f"This is attempt {n}.",
            ),
        ]

    for n in (1, 2):
        write_session(corpus, f"c{n}", correction(n))
    build_memory(store, corpus, adapters)
    recurring = [
        p
        for p in store.pointers(kind="preference")
        if "Recurring" in p.text and "export retry" in p.text
    ]
    assert recurring
    decay.forget(store, recurring[0].id, "test")
    write_session(corpus, "c3", correction(3))
    build_memory(store, corpus, adapters)
    (after,) = store.pointers(ids=[recurring[0].id])
    assert after.status == "forgotten"


def test_idle_relink_does_nothing_and_a_new_turn_relinks_one_episode(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    build_memory(store, corpus, adapters)
    assert link(store, corpus.root)["episodes_linked"] == 0
    path = next(corpus.claude.glob("*/session_a.jsonl"))
    with path.open("a", encoding="utf-8") as handle:
        handle.write(
            claude_line(
                corpus.root,
                "sess-a",
                "a99",
                "user",
                "2026-10-02T09:05:00Z",
                "Also keep the invoice PDFs compressed.",
            )
            + "\n"
        )
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    consolidate(store)
    assert link(store, corpus.root)["episodes_linked"] == 1


def test_ingest_yields_when_asked(store: MemoryStore, corpus: Corpus, adapters: list) -> None:
    counts = ingest(store.env, corpus.root, adapters, redactor=Redactor(), should_stop=lambda: True)
    assert counts.get("deferred", 0) >= 1
    assert store.counts()["turns"] == 0


def test_touched_file_links_to_its_v1_asset(tmp_path: Path, corpus: Corpus) -> None:
    doc = corpus.root / "docs" / "guide.md"
    doc.write_text("# Guide\n\nInvoices are kept for seven years.\n", encoding="utf-8")
    write_session(
        corpus,
        "edit",
        [
            claude_line(
                corpus.root, "e1", "e1u", "user", "2026-11-01T10:00:00Z", "Update the guide."
            ),
            claude_line(
                corpus.root,
                "e1",
                "e1a",
                "assistant",
                "2026-11-01T10:00:10Z",
                [{"type": "tool_use", "name": "Edit", "input": {"file_path": str(doc)}}],
            ),
        ],
    )
    engine = Engine(
        tmp_path / "data",
        MemoryKeyStore(),
        sources={"claude_code": ClaudeCodeAdapter(corpus.claude)},
        embedder=HashingEmbedder(),
    )
    try:
        env_id = engine.setup(corpus.root, "general", "internal")
        engine.sync(env_id)
        engine.memory_sources(env_id, "claude_code", enabled=True)
        engine.memory_cycle(env_id, pointers=False)

        def read(env: object) -> list[tuple[str, str]]:
            return [
                (str(r[0]), str(r[1]))
                for r in env.execute(  # type: ignore[attr-defined]
                    "SELECT dst_id, basis FROM mem_links WHERE link_type = 'touched'"
                ).fetchall()
            ]

        touched = engine.handles.with_env(env_id, read)
    finally:
        engine.close()
    guide = [dst for dst, basis in touched if "docs/guide.md" in basis]
    assert guide
    assert all(not dst.startswith("path:") for dst in guide)


def test_closures_work_in_any_order_and_are_never_served(
    store: MemoryStore, corpus: Corpus
) -> None:
    adapters = [ClaudeCodeAdapter(corpus.claude)]
    root = corpus.root
    done = "The invoice export retry is fixed and merged."
    write_session(
        corpus,
        "later",
        [claude_line(root, "later", "l1", "user", "2026-11-02T10:00:00Z", done)],
    )
    build_memory(store, corpus, adapters)  # the closing session is processed first
    todo = "TODO: revisit the invoice export retry tomorrow."
    write_session(
        corpus,
        "earlier",
        [claude_line(root, "earlier", "e1", "user", "2026-11-01T10:00:00Z", todo)],
    )
    build_memory(store, corpus, adapters)
    threads = [
        p
        for p in store.pointers(kind="open_thread", statuses=("active", "superseded"))
        if "retry" in p.subject
    ]
    assert threads
    assert all(p.status == "superseded" for p in threads)
    pack = recall(store, Query("fixed merged done", budget=4000), HashingEmbedder())
    assert all(n.get("kind") != "closure" for n in pack["nodes"])  # type: ignore[union-attr]


@given(st.text(max_size=200))
def test_hashing_vectors_are_unit_or_zero(text: str) -> None:
    vec = HashingEmbedder(dim=64).encode([text])[0]
    norm = math.sqrt(sum(x * x for x in vec))
    assert norm == 0 or math.isclose(norm, 1.0, rel_tol=1e-9)


@given(
    st.lists(
        st.tuples(
            st.sampled_from(["user", "assistant"]),
            st.text(min_size=1, max_size=40),
            st.integers(0, 90),
        ),
        max_size=40,
    )
)
def test_segments_cover_all_turns_in_order(rows: list[tuple[str, str, int]]) -> None:
    minute = 0
    turns = []
    for seq, (role, text, gap) in enumerate(rows):
        minute += gap
        turns.append(turn_row(seq, role, text, minutes=minute))
    runs = segment(turns)
    assert [t.seq for run in runs for t in run] == list(range(len(turns)))
    assert all(run for run in runs)
    # causal: the segmentation of a prefix is a prefix of the segmentation
    if len(turns) > 1:
        head = segment(turns[:-1])
        assert [[t.seq for t in r] for r in head][:-1] == [[t.seq for t in r] for r in runs][
            : len(head) - 1
        ]


# -- stage timings and query feedback ----------------------------------------------


def test_the_cycle_reports_how_long_each_stage_took(tmp_path: Path, corpus: Corpus) -> None:
    engine = Engine(
        tmp_path / "data",
        MemoryKeyStore(),
        sources={"claude_code": ClaudeCodeAdapter(corpus.claude)},
        embedder=HashingEmbedder(),
    )
    try:
        env_id = engine.setup(corpus.root, "general", "internal")
        engine.memory_sources(env_id, "claude_code", enabled=True)
        body = engine.memory_cycle(env_id)
    finally:
        engine.close()
    stages = body["timings_ms"]
    assert set(stages) == {  # type: ignore[arg-type]
        "ingest",
        "consolidate",
        "link",
        "pointers",
        "embed",
        "decay",
        "retention",
    }
    assert all(isinstance(ms, int) and ms >= 0 for ms in stages.values())  # type: ignore[union-attr]
    ingest_counts = body["ingest"]
    assert {"ms_read", "ms_redact", "ms_store"} <= set(ingest_counts)  # type: ignore[arg-type]


def test_new_turns_are_written_in_chunks_and_a_repeat_in_one_batch_keeps_the_last(
    store: MemoryStore, monkeypatch
) -> None:
    from koku.memory import store as store_module  # noqa: PLC0415
    from koku.memory.store import StoredTurn  # noqa: PLC0415

    monkeypatch.setattr(store_module, "_INSERT_ROWS", 3)
    with store.env.transaction():
        store.put_session(
            "SE-c",
            source="claude_code",
            external_id="c",
            cwd="",
            branch="",
            title="t",
            sensitivity="internal",
            when=NOW,
        )

    def turn(n: int, text: str) -> StoredTurn:
        return StoredTurn(
            id=f"TU-c{n}",
            session_id="SE-c",
            role="user",
            kind="text",
            text=text,
            redactions={},
            raw_hash=f"h{n}",
            locator={},
            at=NOW,
            files=(),
            tool="",
            sensitivity="internal",
        )

    batch = [turn(n, f"turn {n}") for n in range(7)] + [turn(2, "turn 2, edited")]
    with store.env.transaction():
        assert store.put_turns(batch, NOW) == 7
    rows = store.env.execute(
        "SELECT seq, text FROM mem_turns WHERE session_id = 'SE-c' ORDER BY seq"
    ).fetchall()
    assert [r[0] for r in rows] == list(range(7))
    assert rows[2][1] == "turn 2, edited"


def test_a_forgotten_session_does_not_come_back_from_its_source(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    from koku.engine.brain import forget  # noqa: PLC0415

    build_memory(store, corpus, adapters)
    session = str(store.env.execute("SELECT min(id) FROM mem_sessions").fetchone()[0])  # type: ignore[index]
    forget(store.env, session, "user")
    store.env.execute("DELETE FROM mem_cursors")  # the source is read again from the start
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    row = store.env.execute(
        "SELECT title, cwd FROM mem_sessions WHERE id = ?", [session]
    ).fetchone()
    assert row == ("", "")
