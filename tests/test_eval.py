"""``koku eval --live`` on the synthetic corpus, and the YAML writer (ADR-062, amended)."""

from __future__ import annotations

import argparse
import io
import json
import os
import random
from dataclasses import asdict
from pathlib import Path

import pytest

from koku.cli.evaluate import add_eval_arguments
from koku.eval.live import (
    FROZEN,
    PRIVATE,
    LiveQuestion,
    _encoder,
    _hold_out,
    _reranker,
    _with_ci,
    load_questions,
    make_questions,
    mcnemar_exact,
    render,
    run_live,
    score_labels,
)
from koku.memory.consolidate import consolidate
from koku.memory.ingest import ingest
from koku.memory.link import link
from koku.memory.store import MemoryStore
from koku.pointers.generator import run
from koku.redact import Redactor
from koku.vector.onnx import FastEmbedOnnxEmbedder, FlashRankReranker
from tests.support import Corpus, claude_line, write_session


def _extra_sessions(corpus: Corpus, count: int) -> None:
    """More Claude Code sessions, each with a cue the assistant restates in other words."""
    for n in range(count):
        day = f"2026-10-{10 + n:02d}T10:00:"
        cue = (
            f"Let's use the staging bucket number {n} for the ledger exports "
            "because the auditors read from there."
        )
        reply = [{"type": "text", "text": f"Understood, exports go to store {n} now."}]
        write_session(
            corpus,
            f"extra-{n}",
            [
                claude_line(corpus.root, f"extra-{n}", f"x{n}u", "user", day + "00Z", cue),
                claude_line(corpus.root, f"extra-{n}", f"x{n}a", "assistant", day + "20Z", reply),
            ],
        )


def _run(corpus: Corpus, out: Path, **kwargs: object):
    defaults: dict[str, object] = {
        "gemini_base": out / "_no_gemini",
        "antigravity_base": out / "_no_antigravity",
    }
    defaults.update(kwargs)
    return run_live(
        root=corpus.root,
        sessions=50,
        questions=40,
        out_root=out,
        claude_base=corpus.claude,
        cursor_user=corpus.cursor_user,
        cursor_home=corpus.cursor_home,
        home=corpus.root.parent.parent,
        **defaults,  # type: ignore[arg-type]
    )


def test_live_eval_writes_private_outputs_only(
    tmp_path: Path, corpus: Corpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    _extra_sessions(corpus, 8)
    out = tmp_path / "repo"
    old = os.umask(0o022)  # a permissive umask must not leak into the private files
    try:
        report, out_dir = _run(corpus, out)
    finally:
        os.umask(old)
    assert out_dir.is_relative_to(out / PRIVATE)
    if os.name != "nt":
        assert out_dir.stat().st_mode & 0o077 == 0
        for name in ("questions.jsonl", "results.json", "pointers_to_label.jsonl"):
            assert (out_dir / name).stat().st_mode & 0o077 == 0
    assert report.boundary == "one project"
    assert report.questions.get("echo", 0) >= 1
    metrics = report.per_encoder["hash-768-v1"]
    assert metrics["budget"] == 1200
    answerable = metrics["answerable"]
    assert isinstance(answerable, dict)
    low, high = answerable["recall@5"]["ci95"]
    assert low <= answerable["recall@5"]["value"] <= high
    assert 0 < answerable["tokens_per_question"] <= 1200
    assert answerable["tokens_per_answered"] is None or (
        answerable["tokens_per_answered"] >= answerable["tokens_per_question"]
    )
    pair = report.comparisons["fts-only vs hash-768-v1"]
    assert 0.0 <= float(pair["p_mcnemar_exact"]) <= 1.0  # type: ignore[arg-type]
    text = render(report)
    assert "answerable" in text
    for line in (out_dir / "questions.jsonl").read_text().splitlines():
        question = json.loads(line)
        assert question["text"] not in text  # aggregate output carries no question text
    assert not list(tmp_path.glob("koku-live-*"))  # scratch environment removed


def test_echo_questions_come_from_the_reply_not_the_gold(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    _extra_sessions(corpus, 4)
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    consolidate(store)
    qs = [q for q in make_questions(store, 30) if q.type == "echo"]
    assert qs
    for q in qs:
        assert q.exclude
        assert q.exclude[0] not in q.gold
        reply = store.turns([q.exclude[0]])[q.exclude[0]]
        assert reply.role == "assistant"
        assert q.text in reply.text
        gold = store.turns(q.gold)[q.gold[0]]
        assert gold.role == "user"
        assert q.text not in gold.text


def test_held_out_sessions_are_gone_and_their_questions_unanswerable(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    _extra_sessions(corpus, 8)
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    before = store.counts()["sessions"]
    held = _hold_out(store, 0.4, random.Random(3))
    assert held
    assert store.counts()["sessions"] < before
    stored = [str(r[0]) for r in store.env.execute("SELECT text FROM mem_turns").fetchall()]
    for h in held:
        assert not any(h.text in text for text in stored)
    qs = make_questions(store, 40, held=held)
    assert any(q.type == "unanswerable" and not q.gold for q in qs)


def test_superseded_pointers_make_current_questions(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    consolidate(store)
    link(store, corpus.root)
    run(store, redactor=Redactor())
    current = [q for q in make_questions(store, 40) if q.type == "current"]
    assert current
    for q in current:
        assert q.stale
        assert not set(q.stale) & set(q.gold)


def test_frozen_set_round_trip_and_human_edits(tmp_path: Path, corpus: Corpus) -> None:
    _extra_sessions(corpus, 6)
    out = tmp_path / "repo"
    first, _ = _run(corpus, out, freeze=True, holdout=0.0)
    frozen = out / PRIVATE / FROZEN
    if os.name != "nt":
        assert frozen.stat().st_mode & 0o077 == 0
    rows = [json.loads(line) for line in frozen.read_text().splitlines()]
    echo = next(r for r in rows if r["type"] == "echo")
    echo["text"], echo["origin"] = "where do the ledger exports go?", "human"
    frozen.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    second, _ = _run(corpus, out, questions_file=frozen, holdout=0.0)
    assert sum(second.questions.values()) == sum(first.questions.values())
    assert "origin:human" in second.per_encoder["hash-768-v1"]


def test_mcnemar_and_bootstrap() -> None:
    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_exact(3, 3) == 1.0
    assert mcnemar_exact(0, 5) == pytest.approx(0.0625)
    assert mcnemar_exact(10, 0) == pytest.approx(2 / 1024)
    ranks = [1, None, 3, 7, None, 2, 1, None, 4, 1]
    a = _with_ci(ranks, 5, random.Random(1))
    b = _with_ci(ranks, 5, random.Random(1))
    assert a == b
    assert a["value"] == 0.6
    low, high = a["ci95"]  # type: ignore[misc]
    assert low < 0.6 < high


def test_pointer_labels_give_precision_with_an_interval(tmp_path: Path) -> None:
    path = tmp_path / "labels.jsonl"
    rows = (
        [{"kind": "decision", "label": "correct"}] * 8
        + [{"kind": "decision", "label": "incorrect"}] * 2
        + [{"kind": "preference", "label": "unsure"}, {"kind": "preference", "label": ""}]
    )
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    result = score_labels(path)
    decision = result["decision"]
    assert isinstance(decision, dict)
    assert decision["precision"] == 0.8
    low, high = decision["ci95"]
    assert low < 0.8 < high
    assert result["preference"] == {"n": 0, "precision": None, "unsure": 1}


def test_frozen_set_keeps_its_held_out_sessions_out(tmp_path: Path, corpus: Corpus) -> None:
    _extra_sessions(corpus, 10)
    out = tmp_path / "repo"
    first, _ = _run(corpus, out, freeze=True, holdout=0.4)
    assert first.questions.get("unanswerable", 0) >= 1
    second, _ = _run(corpus, out, questions_file=out / PRIVATE / FROZEN)
    removed = [n for n in second.notes if "held-out sessions of the frozen set removed" in n]
    assert removed
    assert not removed[0].startswith("0 ")
    metrics = second.per_encoder["hash-768-v1"]["type:unanswerable"]
    assert metrics["false_sufficient"] == 0.0  # type: ignore[index]


def test_live_eval_ingests_gemini_and_antigravity_and_handles_missing_dirs(
    tmp_path: Path, corpus: Corpus
) -> None:
    gemini_chats = tmp_path / "gemini_tmp" / "proj" / "chats"
    gemini_chats.mkdir(parents=True)
    (gemini_chats / "session-1.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "g1",
                        "role": "user",
                        "cwd": str(corpus.root),
                        "content": (
                            "Let's use PostgreSQL 16 for the billing ledger "
                            "because we need strict serializable transactions."
                        ),
                        "timestamp": "2026-10-15T10:00:00Z",
                    }
                ),
                json.dumps(
                    {
                        "id": "g2",
                        "role": "model",
                        "cwd": str(corpus.root),
                        "content": "Understood, billing ledger will run on PostgreSQL 16.",
                        "timestamp": "2026-10-15T10:00:20Z",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    agy_logs = tmp_path / "agy_brain" / "conv-live-1" / ".system_generated" / "logs"
    agy_logs.mkdir(parents=True)
    (agy_logs / "transcript.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "a1",
                        "role": "user",
                        "cwd": str(corpus.root),
                        "text": (
                            "Always prefer ruff format over black for formatting "
                            "because it matches our CI configuration."
                        ),
                        "timestamp": "2026-10-16T10:00:00Z",
                    }
                ),
                json.dumps(
                    {
                        "id": "a2",
                        "role": "assistant",
                        "cwd": str(corpus.root),
                        "text": "Got it, formatting will use ruff format to match CI.",
                        "timestamp": "2026-10-16T10:00:20Z",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    out = tmp_path / "repo"
    report, _ = run_live(
        root=corpus.root,
        sessions=20,
        questions=20,
        holdout=0.0,
        out_root=out,
        claude_base=tmp_path / "missing_claude",
        cursor_user=tmp_path / "missing_cursor_user",
        cursor_home=tmp_path / "missing_cursor_home",
        gemini_base=tmp_path / "gemini_tmp",
        antigravity_base=tmp_path / "agy_brain",
        home=tmp_path,
    )
    assert report.ingest["sessions"] == 2
    assert report.counts["turns"] == 4
    assert report.counts["pointers_active"] >= 2
    assert report.questions.get("echo", 0) >= 2
    metrics = report.per_encoder["hash-768-v1"]
    assert "source:gemini_cli" in metrics
    assert "source:antigravity" in metrics

    # Missing directories across all four sources must succeed cleanly.
    empty_report, _ = run_live(
        root=corpus.root,
        sessions=20,
        questions=20,
        holdout=0.0,
        out_root=tmp_path / "empty_repo",
        claude_base=tmp_path / "no_claude",
        cursor_user=tmp_path / "no_cursor_user",
        cursor_home=tmp_path / "no_cursor_home",
        gemini_base=tmp_path / "no_gemini",
        antigravity_base=tmp_path / "no_agy",
        home=tmp_path,
    )
    assert empty_report.ingest.get("sessions", 0) == 0
    assert empty_report.counts["turns"] == 0


def test_eval_cli_accepts_onnx_encoder_and_fails_cleanly_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parser = argparse.ArgumentParser()
    add_eval_arguments(parser)
    parsed = parser.parse_args(["--live", "--encoder", "onnx", "--encoder", "hash"])
    assert parsed.encoder == ["onnx", "hash"]

    monkeypatch.setattr(FastEmbedOnnxEmbedder, "is_available", staticmethod(lambda: False))
    with pytest.raises(RuntimeError, match="fastembed"):
        _encoder("onnx")

    monkeypatch.setattr(FastEmbedOnnxEmbedder, "is_available", staticmethod(lambda: True))

    def _fail_load(_self: FastEmbedOnnxEmbedder) -> None:
        raise OSError("missing cache")

    monkeypatch.setattr(FastEmbedOnnxEmbedder, "load", _fail_load)
    with pytest.raises(RuntimeError, match="not cached locally"):
        _encoder("onnx")

    monkeypatch.setattr(FastEmbedOnnxEmbedder, "load", lambda _self: None)
    loaded = _encoder("onnx")
    assert isinstance(loaded, FastEmbedOnnxEmbedder)

    monkeypatch.setattr(FlashRankReranker, "is_available", staticmethod(lambda: False))
    with pytest.raises(RuntimeError, match="flashrank"):
        _reranker()


def test_live_eval_progress_output_and_quiet_flag(tmp_path: Path, corpus: Corpus) -> None:
    parser = argparse.ArgumentParser()
    add_eval_arguments(parser)
    assert parser.parse_args(["--live"]).quiet is False
    assert parser.parse_args(["--live", "--quiet"]).quiet is True
    assert parser.parse_args(["--live", "--rerank"]).rerank is True

    buf = io.StringIO()
    run_live(
        root=corpus.root,
        sessions=20,
        questions=10,
        holdout=0.0,
        out_root=tmp_path / "repo",
        claude_base=corpus.claude,
        cursor_user=corpus.cursor_user,
        cursor_home=corpus.cursor_home,
        gemini_base=tmp_path / "no_gemini",
        antigravity_base=tmp_path / "no_agy",
        home=tmp_path,
        progress=buf,
    )
    out = buf.getvalue()
    assert "[eval] ingesting sessions..." in out
    assert "[eval] consolidating & linking..." in out
    assert "[eval] generating T0 pointers..." in out
    assert "embed hash" in out
    assert "score hash" in out
    assert "score fts-only" in out


def test_load_questions_rejects_duplicate_qid_hash_and_source_mismatch(
    tmp_path: Path, store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    row = store.env.execute(
        "SELECT t.raw_hash, s.source FROM mem_turns t JOIN mem_sessions s ON s.id = t.session_id "
        "WHERE t.role = 'user' AND t.text <> '' LIMIT 1"
    ).fetchone()
    assert row is not None
    raw_hash, real_source = str(row[0]), str(row[1])
    wrong_source = "antigravity" if real_source != "antigravity" else "cursor"
    frozen = tmp_path / "frozen.jsonl"
    rows = [
        LiveQuestion(
            qid="EC001",
            type="echo",
            text="Valid question",
            gold_hash=raw_hash,
            source=real_source,
        ),
        # Duplicate qid
        LiveQuestion(
            qid="EC001",
            type="echo",
            text="Dup qid",
            gold_hash=raw_hash,
            source=real_source,
        ),
        # Duplicate (type, gold_hash) with new qid
        LiveQuestion(
            qid="EC002",
            type="echo",
            text="Dup hash",
            gold_hash=raw_hash,
            source=real_source,
        ),
        # Source mismatch (wrong source claiming another source's turn)
        LiveQuestion(
            qid="EC003",
            type="echo",
            text="Wrong source",
            gold_hash=raw_hash,
            source=wrong_source,
        ),
        # Lexical question sharing the same gold_hash with echo is allowed
        LiveQuestion(
            qid="LE001",
            type="lexical",
            text="Lexical baseline",
            gold_hash=raw_hash,
            source=real_source,
        ),
    ]
    frozen.write_text(
        "\n".join(json.dumps(asdict(r)) for r in rows) + "\n",
        encoding="utf-8",
    )
    loaded, missing = load_questions(store, frozen)
    assert [q.qid for q in loaded] == ["EC001", "LE001"]
    assert missing == 3
