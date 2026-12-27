"""``koku eval --live``: recall on the user's own sessions, local-only (ADR-062, amended).

What it does:
1. Builds a **throwaway** encrypted environment file in a private temporary directory with a
   random in-memory key. No registry, no keychain entry, no marker in any user folder.
2. Ingests the user's Claude Code, Cursor, Gemini CLI, and Antigravity sessions for **one
   project root** (the product's own
   boundary, ADR-057) through the product pipeline — or, with ``all_projects``, every project
   below the home folder. A deterministic share of sessions (``holdout``) is read and then
   removed before consolidation: their questions have no answer in memory.
3. Writes questions of five types, none of which copies its words from the gold answer:

   - ``echo``: the gold is a user turn that states a decision, preference, correction or plan;
     the question is the first sentence of the **assistant's reply** to it (how the decision was
     restated), and that reply is excluded from the ranking.
   - ``current``: a decision or preference later superseded; the question is the shared topic,
     and the answer must rank the **newer** pointer (or its evidence) above the older one.
   - ``cross_app``: an episode linked to an episode of the **other** application by shared files;
     the question is one side's title, the gold is the other side.
   - ``unanswerable``: cue sentences of held-out sessions; nothing in memory answers them, so the
     verdict must not be ``SUFFICIENT``.
   - ``lexical``: the v1 harness's rarest-words questions, kept as a labelled baseline only.

4. Scores each question through ``brain.recall_memory`` (the IPC handler's code path) at the
   default budget, per encoder and keyword-only. A strict hit is the gold turn, a pointer citing
   it, or (``cross_app``) the gold episode; the gold's own episode counts only in the lenient
   figure. Every recall@k carries a bootstrap 95 % interval; encoders are compared with an exact
   McNemar test on paired hits; results are broken down by source and by how many content words
   the question shares with its gold (``overlap`` 0, 1-2, 3+).
5. Optionally freezes the question set (keyed by the gold's raw hash, so it survives a rebuild
   and can be hand-edited into paraphrases) and scores pointer labels the user filled in.

Inputs and outputs never leave the machine and are never committed: they are written under
``<out>/.koku/heldout/private/live/<run>/`` (gitignored), files 0600, folders 0700, and only
aggregate numbers are printed. The temporary environment is deleted at the end.

Sensitivity handling: question files hold redacted turn text. They are created with mode 0600
before anything is written to them.
"""

from __future__ import annotations

import json
import math
import os
import random
import shutil
import statistics
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO, TypeVar

from tqdm import tqdm

from koku.engine import brain
from koku.engine.errors import EngineError
from koku.memory.consolidate import consolidate
from koku.memory.ingest import ingest
from koku.memory.link import link
from koku.memory.recall import Reranker
from koku.memory.store import MemoryStore, now_utc
from koku.memory.text import clip, content_words, sentences
from koku.pointers.generator import SYSTEM_PROMPT, Budget, template_texts
from koku.pointers.generator import run as run_pointers
from koku.pointers.rules import CUES, usable_open_thread
from koku.redact.redactor import for_home
from koku.security.keys import generate_data_key
from koku.sources.antigravity import AntigravityAdapter
from koku.sources.base import SOURCES, Adapter
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.sources.copilot_cli import CopilotCliAdapter
from koku.sources.cursor import CursorAdapter
from koku.sources.gemini_cli import GeminiCliAdapter
from koku.storage.environment import EnvironmentFile
from koku.vector.embed import Embedder, HashingEmbedder
from koku.vector.index import embed_missing

PRIVATE = Path(".koku") / "heldout" / "private" / "live"
FROZEN = "frozen.jsonl"
#: Share of the question budget per type; what a type cannot fill goes to ``echo``.
_QUOTA = {"echo": 0.45, "current": 0.15, "cross_app": 0.15, "unanswerable": 0.15, "lexical": 0.10}
DEFAULT_BUDGET = 1200  # the ctx_recall default (05-contracts §1.1)
BOOTSTRAP = 2000
_T = TypeVar("_T")


@dataclass(slots=True)
class LiveQuestion:
    """One question and what answers it.

    ``gold`` are the node ids that answer it; ``gold_turns`` the turns a pointer must cite to
    count; ``exclude`` are nodes that are the question itself; ``stale`` (type ``current``) are
    the superseded side.
    """

    qid: str
    type: str
    text: str
    gold: list[str] = field(default_factory=list)
    gold_turns: list[str] = field(default_factory=list)
    lenient: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)
    gold_hash: str = ""
    source: str = ""
    overlap: int = 0
    origin: str = "generated"
    answer: str = ""


@dataclass(slots=True)
class LiveReport:
    """Aggregate numbers only."""

    boundary: str = ""
    stages_s: dict[str, float] = field(default_factory=dict)
    ingest: dict[str, int] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    pointers: dict[str, object] = field(default_factory=dict)
    questions: dict[str, int] = field(default_factory=dict)
    per_encoder: dict[str, dict[str, object]] = field(default_factory=dict)
    comparisons: dict[str, dict[str, object]] = field(default_factory=dict)
    pointer_precision: dict[str, object] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def run_live(  # noqa: PLR0912, PLR0915
    *,
    root: Path | None = None,
    all_projects: bool = False,
    sessions: int = 40,
    questions: int = 60,
    holdout: float = 0.15,
    ks: Sequence[int] = (1, 5, 10),
    encoders: Sequence[str] = ("hash",),
    out_root: Path | None = None,
    seed: int = 7,
    budget: int = DEFAULT_BUDGET,
    questions_file: Path | None = None,
    freeze: bool = False,
    labels_file: Path | None = None,
    label_sample: int = 60,
    claude_base: Path | None = None,
    cursor_user: Path | None = None,
    cursor_home: Path | None = None,
    gemini_base: Path | None = None,
    copilot_base: Path | None = None,
    antigravity_base: Path | None = None,
    home: Path | None = None,
    progress: TextIO | None = None,
    rerank: bool = False,
) -> tuple[LiveReport, Path]:
    """Run the live eval and write its private outputs. Returns the report and the output dir."""
    home = home or Path.home()
    boundary = home if all_projects else (root or Path.cwd()).expanduser().resolve()
    base = out_root or Path.cwd()
    out_dir = base / PRIVATE / datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")
    _private_dir(out_dir)
    scratch = Path(tempfile.mkdtemp(prefix="koku-live-"))
    report = LiveReport(boundary="all projects below home" if all_projects else "one project")
    rng = random.Random(seed)  # noqa: S311
    ui = _EvalProgress(progress)
    try:
        env = EnvironmentFile.create(scratch / "live.duckdb", generate_data_key())
        try:
            store = MemoryStore(env)
            with env.transaction():
                for source in SOURCES:
                    store.set_source(source, enabled=True, root=str(boundary), when=now_utc())
            adapters: list[Adapter] = [
                ClaudeCodeAdapter(claude_base, newest=sessions),
                CursorAdapter(
                    cursor_user,
                    cursor_home,
                    newest=max(1, sessions // 2),
                    transcripts_below_root=all_projects,
                ),
                GeminiCliAdapter(gemini_base, newest=sessions),
                CopilotCliAdapter(copilot_base),
                AntigravityAdapter(antigravity_base, newest=sessions),
            ]
            redactor = for_home(home)
            ui.note("ingesting sessions...")
            t0 = time.perf_counter()
            report.ingest = ingest(env, boundary, adapters, redactor=redactor)
            report.stages_s["ingest"] = _since(t0)
            ui.note(
                f"ingested {report.ingest.get('sessions', 0)} sessions, "
                f"{report.ingest.get('turns_stored', 0)} turns ({report.stages_s['ingest']}s)"
            )
            if questions_file is None:
                held = _hold_out(store, holdout, rng)
            else:
                # A frozen set's unanswerable questions came from held-out sessions: keep
                # those sessions out of memory again, or the questions become answerable.
                held = []
                removed = _remove_sessions_of(store, _unanswerable_hashes(questions_file))
                report.notes.append(f"{removed} held-out sessions of the frozen set removed")
            ui.note("consolidating & linking...")
            t0 = time.perf_counter()
            consolidate(store)
            link(store, boundary)
            report.stages_s["consolidate_link"] = _since(t0)
            ui.note(f"consolidated & linked ({report.stages_s['consolidate_link']}s)")
            ui.note("generating T0 pointers...")
            t0 = time.perf_counter()
            pointer_report = run_pointers(store, redactor=redactor, budget=Budget())
            report.stages_s["pointers_t0"] = _since(t0)
            report.pointers = {
                **pointer_report.as_dict(),
                "model_estimated_tokens_per_run": _model_estimate(store),
            }
            report.counts = store.counts()
            ui.note(
                f"pointers ready: {report.counts.get('pointers_active', 0)} active "
                f"({report.stages_s['pointers_t0']}s)"
            )
            if questions_file is not None:
                qs, missing = load_questions(store, questions_file)
                if missing:
                    report.notes.append(f"{missing} frozen questions have no gold in this build")
            else:
                qs = make_questions(store, questions, held=held, rng=rng)
            report.questions = dict(Counter(q.type for q in qs))
            hits: dict[str, list[int | None]] = {}
            reranker: Reranker | None = None
            if rerank:
                ui.note("loading FlashRank reranker...")
                reranker = _reranker()
            for name in encoders:
                ui.note(f"loading encoder {name}...")
                embedder = _encoder(name)
                t0 = time.perf_counter()
                on_embed, close_embed = ui.bar(f"embed {name}", "node")
                try:
                    embed_missing(store, embedder, limit=1_000_000, on_progress=on_embed)
                finally:
                    close_embed()
                report.stages_s[f"embed_{name}"] = _since(t0)
                on_score, close_score = ui.bar(f"score {name}", "q")
                try:
                    metrics, ranks = score(
                        env,
                        qs,
                        embedder,
                        ks,
                        budget=budget,
                        seed=seed,
                        on_progress=on_score,
                        reranker=reranker,
                    )
                finally:
                    close_score()
                report.per_encoder[embedder.model_id] = metrics
                hits[embedder.model_id] = ranks
            on_fts, close_fts = ui.bar("score fts-only", "q")
            try:
                metrics, ranks = score(
                    env,
                    qs,
                    None,
                    ks,
                    budget=budget,
                    seed=seed,
                    on_progress=on_fts,
                    reranker=reranker,
                )
            finally:
                close_fts()
            report.per_encoder["fts-only"] = metrics
            hits["fts-only"] = ranks
            report.comparisons = compare(hits, qs, k=5 if 5 in ks else max(ks))
            report.counts = store.counts()  # after embedding, so vectors are counted
            sample = label_sample_rows(store, label_sample, rng)
            if labels_file is not None:
                report.pointer_precision = score_labels(labels_file)
            _write_private(out_dir, qs, report, sample, freeze=freeze, base=base)
        finally:
            env.close()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return report, out_dir


class _EvalProgress:
    """Counts-only progress notes and ``tqdm`` bars for ``koku eval --live``."""

    def __init__(self, out: TextIO | None) -> None:
        self._out = out

    def note(self, text: str) -> None:
        if self._out is not None:
            self._out.write(f"[eval] {text}\n")
            self._out.flush()

    def bar(
        self, desc: str, unit: str
    ) -> tuple[Callable[[int, int], None] | None, Callable[[], None]]:
        if self._out is None:
            return None, _noop
        out = self._out
        holder: list[tqdm[object]] = []

        def _update(done: int, total: int) -> None:
            if total <= 0:
                return
            if not holder:
                holder.append(
                    tqdm(
                        total=total,
                        initial=min(done, total),
                        desc=desc,
                        unit=unit,
                        file=out,
                        ascii=True,
                        leave=True,
                        dynamic_ncols=False,
                        mininterval=0.25,
                    )
                )
                return
            bar = holder[0]
            delta = min(done, total) - bar.n
            if delta > 0:
                bar.update(delta)

        def _close() -> None:
            if holder:
                holder[0].close()
                holder.clear()

        return _update, _close


def _noop() -> None:
    return None


def _noop_progress(_done: int, _total: int) -> None:
    return None


def _since(t0: float) -> float:
    return round(time.perf_counter() - t0, 2)


def _reranker() -> Reranker:
    from koku.vector.onnx import FlashRankReranker  # noqa: PLC0415

    if not FlashRankReranker.is_available():
        raise RuntimeError("flashrank is not installed; run `pip install flashrank`")
    return FlashRankReranker()


def _encoder(name: str) -> Embedder:
    if name == "hash":
        return HashingEmbedder()
    if name == "onnx":
        from koku.vector.onnx import FastEmbedOnnxEmbedder  # noqa: PLC0415

        if not FastEmbedOnnxEmbedder.is_available():
            raise RuntimeError("fastembed is not installed; run `pip install fastembed`")
        emb = FastEmbedOnnxEmbedder()
        try:
            emb.load()
        except (RuntimeError, OSError, ValueError) as exc:
            raise RuntimeError("onnx fastembed model weights are not cached locally") from exc
        return emb
    from koku.mining.embedder_bge import load_encoder  # noqa: PLC0415

    encoder = load_encoder("bge-m3")
    if encoder.model_id.startswith("hash"):
        raise RuntimeError("bge-m3 is not installed or its weights are not cached")
    return encoder


# -- hold-out -------------------------------------------------------------------------------


@dataclass(slots=True)
class _Held:
    """A cue sentence of a session removed from memory, with where it came from."""

    text: str
    source: str
    raw_hash: str


def _hold_out(store: MemoryStore, share: float, rng: random.Random) -> list[_Held]:
    """Remove a deterministic share of sessions from memory; return their cue sentences."""
    rows = store.env.execute(
        "SELECT s.id, s.source FROM mem_sessions s WHERE EXISTS "
        "(SELECT 1 FROM mem_turns t WHERE t.session_id = s.id) ORDER BY s.id"
    ).fetchall()
    sessions = [(str(r[0]), str(r[1])) for r in rows]
    count = int(len(sessions) * share)
    if share <= 0 or len(sessions) < 5 or count < 1:
        return []
    chosen = rng.sample(sessions, count)
    ids = [sid for sid, _ in chosen]
    source_of = dict(chosen)
    cues: list[_Held] = []
    for sid, text, raw_hash in store.env.execute(
        "SELECT session_id, text, raw_hash FROM mem_turns WHERE list_contains(?, session_id) "
        "AND role = 'user' AND kind = 'text' AND text <> '' ORDER BY session_id, seq",
        [ids],
    ).fetchall():
        cue = _cue(str(text))
        if cue:
            cues.append(_Held(cue, source_of[str(sid)], str(raw_hash)))
    with store.env.transaction():
        store.env.execute("DELETE FROM mem_turns WHERE list_contains(?, session_id)", [ids])
        store.env.execute("DELETE FROM mem_sessions WHERE list_contains(?, id)", [ids])
    # A cue that also appears (or strongly overlaps) in a kept session is answerable: drop it.
    kept = {
        str(r[0])
        for r in store.env.execute(
            "SELECT DISTINCT text FROM mem_turns WHERE role = 'user' AND kind = 'text'"
        ).fetchall()
    }
    kept_words = [set(content_words(t)) for t in kept]
    out: list[_Held] = []
    for c in cues:
        if any(c.text in text for text in kept):
            continue
        cw = set(content_words(c.text))
        if len(cw) >= 3 and any(len(cw & kw) / len(cw | kw) >= 0.75 for kw in kept_words if kw):
            continue
        out.append(c)
    return out


def _unanswerable_hashes(path: Path) -> set[str]:
    out: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            if row.get("type") == "unanswerable" and row.get("gold_hash"):
                out.add(str(row["gold_hash"]))
    return out


def _remove_sessions_of(store: MemoryStore, raw_hashes: set[str]) -> int:
    """Delete every session holding a turn with one of ``raw_hashes``. Returns how many."""
    if not raw_hashes:
        return 0
    ids = [
        str(r[0])
        for r in store.env.execute(
            "SELECT DISTINCT session_id FROM mem_turns WHERE list_contains(?, raw_hash)",
            [sorted(raw_hashes)],
        ).fetchall()
    ]
    if ids:
        with store.env.transaction():
            store.env.execute("DELETE FROM mem_turns WHERE list_contains(?, session_id)", [ids])
            store.env.execute("DELETE FROM mem_sessions WHERE list_contains(?, id)", [ids])
    return len(ids)


def _cue(text: str) -> str:
    """The first sentence of ``text`` that states a decision, preference, correction or plan."""
    for sentence in sentences(text):
        words = sentence.split()
        if not (5 <= len(words) <= 40 and "[REDACTED" not in sentence):
            continue
        matched = [c for c in CUES if c.search(sentence)]
        if not matched:
            continue
        # If the sentence only matched _OPEN (last entry in CUES), require concrete subject matter.
        if len(matched) == 1 and matched[0] is CUES[-1] and not usable_open_thread(sentence):
            continue
        return sentence
    return ""


# -- questions --------------------------------------------------------------------------------


def make_questions(
    store: MemoryStore,
    n: int,
    *,
    held: Sequence[_Held] = (),
    rng: random.Random | None = None,
    seed: int = 7,
) -> list[LiveQuestion]:
    """Deterministic questions of every type, ``n`` in all (fewer when the data runs out)."""
    rng = rng or random.Random(seed)  # noqa: S311
    quota = {t: int(n * share) for t, share in _QUOTA.items()}
    out: list[LiveQuestion] = []
    out += _current(store, quota["current"], rng)
    out += _cross_app(store, quota["cross_app"], rng)
    out += _unanswerable(held, quota["unanswerable"], rng)
    out += _lexical(store, quota["lexical"], rng)
    out += _echo(store, n - len(out), rng)
    for index, q in enumerate(out):
        q.qid = f"{q.type[:2].upper()}{index:03d}"
    return out


@dataclass(slots=True)
class _Turn:
    id: str
    session: str
    seq: int
    role: str
    text: str
    raw_hash: str
    episode: str
    source: str


def _user_and_reply(store: MemoryStore) -> list[tuple[_Turn, _Turn | None]]:
    rows = store.env.execute(
        "SELECT t.id, t.session_id, t.seq, t.role, t.text, t.raw_hash, coalesce(t.episode_id, ''), "
        "s.source FROM mem_turns t JOIN mem_sessions s ON s.id = t.session_id "
        "WHERE t.kind = 'text' AND t.text <> '' ORDER BY t.session_id, t.seq"
    ).fetchall()
    turns = [
        _Turn(
            str(r[0]), str(r[1]), int(r[2]), str(r[3]), str(r[4]), str(r[5]), str(r[6]), str(r[7])
        )
        for r in rows
    ]
    templates = template_texts(store)
    out: list[tuple[_Turn, _Turn | None]] = []
    for index, turn in enumerate(turns):
        if turn.role != "user" or turn.text in templates or not 40 <= len(turn.text) <= 1200:
            continue
        reply = None
        if index + 1 < len(turns):
            nxt = turns[index + 1]
            if nxt.session == turn.session and nxt.role == "assistant":
                reply = nxt
        out.append((turn, reply))
    return out


def _overlap(question: str, gold: str) -> int:
    return len(set(content_words(question)) & set(content_words(gold)))


def _echo(store: MemoryStore, n: int, rng: random.Random) -> list[LiveQuestion]:
    """Gold: a user cue turn. Question: the assistant's first sentence about the same thing.

    "About the same thing" means sharing at least one content word with the gold turn: a
    reply's first sentence is often progress chatter ("Time to start implementing.") that no
    memory could connect to the decision, which would understate recall as badly as copying the
    gold's words overstated it. The overlap buckets show how much each question leans on words.
    """
    candidates: list[tuple[_Turn, _Turn, str]] = []
    for turn, reply in _user_and_reply(store):
        if reply is None or not _cue(turn.text):
            continue
        gold_words = set(content_words(turn.text))
        first = next(
            (
                s
                for s in sentences(reply.text)
                if 4 <= len(s.split()) <= 30
                and "[REDACTED" not in s
                and set(content_words(s)) & gold_words
            ),
            "",
        )
        if first:
            candidates.append((turn, reply, first))
    rng.shuffle(candidates)
    return [
        LiveQuestion(
            qid="",
            type="echo",
            text=question,
            gold=[turn.id],
            gold_turns=[turn.id],
            lenient=[turn.episode] if turn.episode else [],
            exclude=[reply.id],
            gold_hash=turn.raw_hash,
            source=turn.source,
            overlap=_overlap(question, turn.text),
            answer=clip(turn.text, 600),
        )
        for turn, reply, question in _per_session(candidates, n, key=lambda c: c[0].session)
    ]


def _lexical(store: MemoryStore, n: int, rng: random.Random) -> list[LiveQuestion]:
    """The v1 harness's questions (rarest words of the gold), kept as a baseline only."""
    pairs = [(t, _cue(t.text)) for t, _ in _user_and_reply(store)]
    pairs = [(t, c) for t, c in pairs if c]
    df: Counter[str] = Counter()
    for turn, _ in pairs:
        df.update(set(content_words(turn.text)))
    rng.shuffle(pairs)
    out: list[LiveQuestion] = []
    for turn, cue in _per_session(pairs, n * 3, key=lambda p: p[0].session):
        if len(out) >= n:
            break
        ranked = sorted(
            (w for w in dict.fromkeys(content_words(cue)) if len(w) >= 4 and df[w] >= 2),
            key=lambda w: (df[w], w),
        )
        if len(ranked) < 2:
            continue
        question = f"what did I decide about {' '.join(ranked[:3])} and why?"
        out.append(
            LiveQuestion(
                qid="",
                type="lexical",
                text=question,
                gold=[turn.id],
                gold_turns=[turn.id],
                lenient=[turn.episode] if turn.episode else [],
                gold_hash=turn.raw_hash,
                source=turn.source,
                overlap=_overlap(question, turn.text),
                answer=clip(turn.text, 600),
            )
        )
    return out


def _current(store: MemoryStore, n: int, rng: random.Random) -> list[LiveQuestion]:
    """Superseded decisions/preferences: the newer side must come first."""
    every = {p.id: p for p in store.pointers(statuses=("active", "superseded", "decayed"))}
    pairs = [
        (old, every[old.superseded_by])
        for old in every.values()
        if old.status == "superseded"
        and old.superseded_by in every
        and old.kind in ("decision", "preference", "who_decided")
    ]
    rng.shuffle(pairs)
    out: list[LiveQuestion] = []
    for old, new in pairs[:n]:
        topic = " ".join(sorted(set(old.subject.split()) & set(new.subject.split())))
        if not topic:
            continue
        new_turns = [e["node_id"] for e in new.evidence]
        old_turns = [e["node_id"] for e in old.evidence]
        out.append(
            LiveQuestion(
                qid="",
                type="current",
                text=f"what is the current {old.kind} about {topic}?",
                gold=[new.id, *new_turns],
                gold_turns=new_turns,
                stale=[old.id, *[t for t in old_turns if t not in new_turns]],
                gold_hash=new.evidence[0]["raw_hash"] if new.evidence else "",
                source=_source_of(store, new_turns),
                overlap=_overlap(topic, new.text),
                answer=clip(new.text, 600),
            )
        )
    return out


def _cross_app(store: MemoryStore, n: int, rng: random.Random) -> list[LiveQuestion]:
    """An episode of one app; the gold is the linked episode of the other app."""
    rows = store.env.execute(
        "SELECT l.src_id, l.dst_id, sa.source, sb.source, ea.title, eb.title "
        "FROM mem_links l "
        "JOIN mem_episodes ea ON ea.id = l.src_id JOIN mem_sessions sa ON sa.id = ea.session_id "
        "JOIN mem_episodes eb ON eb.id = l.dst_id JOIN mem_sessions sb ON sb.id = eb.session_id "
        "WHERE l.link_type = 'same_thread' AND sa.source <> sb.source "
        "AND ea.title <> '' AND eb.title <> '' ORDER BY 1, 2"
    ).fetchall()
    pairs = [tuple(str(v) for v in r) for r in rows]
    rng.shuffle(pairs)
    out: list[LiveQuestion] = []
    for a, b, _source_a, source_b, title_a, title_b in pairs[:n]:
        a_turns = _turns_of_episode(store, a)
        b_turns = _turns_of_episode(store, b)
        out.append(
            LiveQuestion(
                qid="",
                type="cross_app",
                text=clip(title_a, 200),
                gold=[b, *b_turns],
                gold_turns=b_turns,
                exclude=[a, *a_turns],
                gold_hash=b,
                source=source_b,
                overlap=_overlap(title_a, title_b),
                answer=clip(title_b, 600),
            )
        )
    return out


def _unanswerable(held: Sequence[_Held], n: int, rng: random.Random) -> list[LiveQuestion]:
    picked = list(held)
    rng.shuffle(picked)
    return [
        LiveQuestion(
            qid="",
            type="unanswerable",
            text=h.text,
            gold_hash=h.raw_hash,
            source=h.source,
        )
        for h in picked[:n]
    ]


def _turns_of_episode(store: MemoryStore, episode_id: str) -> list[str]:
    return [
        str(r[0])
        for r in store.env.execute(
            "SELECT id FROM mem_turns WHERE episode_id = ? ORDER BY seq", [episode_id]
        ).fetchall()
    ]


def _source_of(store: MemoryStore, turn_ids: Sequence[str]) -> str:
    row = store.env.execute(
        "SELECT min(s.source) FROM mem_turns t JOIN mem_sessions s ON s.id = t.session_id "
        "WHERE list_contains(?, t.id)",
        [list(turn_ids)],
    ).fetchone()
    return str(row[0]) if row and row[0] else ""


def _per_session(items: Sequence[_T], n: int, *, key: Callable[[_T], str]) -> list[_T]:
    """At most 3 items per session, so one long session cannot dominate the set."""
    seen: Counter[str] = Counter()
    out: list[_T] = []
    for item in items:
        if len(out) >= n:
            break
        if seen[key(item)] >= 3:
            continue
        seen[key(item)] += 1
        out.append(item)
    return out


# -- frozen sets ------------------------------------------------------------------------------


def load_questions(store: MemoryStore, path: Path) -> tuple[list[LiveQuestion], int]:
    """A frozen set, with golds re-resolved by raw hash. Returns questions and how many were lost.

    Edit ``text`` (and set ``origin`` to ``human``) to turn a generated question into your own
    paraphrase; the gold stays the same turn.
    """
    out: list[LiveQuestion] = []
    missing = 0
    seen_qids: set[str] = set()
    seen_typed_hashes: set[tuple[str, str]] = set()
    by_hash = {
        str(r[0]): (str(r[1]), str(r[2] or ""), str(r[3] or ""))
        for r in store.env.execute(
            "SELECT t.raw_hash, t.id, t.episode_id, s.source "
            "FROM mem_turns t JOIN mem_sessions s ON s.id = t.session_id "
            "WHERE t.text <> ''"
        ).fetchall()
    }
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        q = LiveQuestion(**json.loads(line))
        if q.qid and q.qid in seen_qids:
            missing += 1
            continue
        if q.type in ("echo", "lexical"):
            key = (q.type, q.gold_hash)
            if key in seen_typed_hashes:
                missing += 1
                continue
            found = by_hash.get(q.gold_hash)
            if found is None or (q.source and found[2] and q.source != found[2]):
                missing += 1
                continue
            seen_typed_hashes.add(key)
            q.gold, q.gold_turns = [found[0]], [found[0]]
            q.lenient = [found[1]] if found[1] else []
        if q.qid:
            seen_qids.add(q.qid)
        out.append(q)
    return out, missing


# -- scoring ----------------------------------------------------------------------------------


def score(  # noqa: PLR0915
    env: EnvironmentFile,
    qs: Sequence[LiveQuestion],
    embedder: Embedder | None,
    ks: Sequence[int],
    *,
    budget: int = DEFAULT_BUDGET,
    seed: int = 7,
    on_progress: Callable[[int, int], None] | None = None,
    reranker: Reranker | None = None,
) -> tuple[dict[str, object], list[int | None]]:
    """Metrics for one encoder (``None`` = keyword only), and the strict rank per question."""
    store = MemoryStore(env)
    evidence_of = _pointer_evidence(store)
    latencies: list[float] = []
    strict: list[int | None] = []
    lenient: list[int | None] = []
    verdicts: list[str] = []
    stale_served: list[bool] = []
    tokens: list[int] = []  # what the pack cost, per question
    total_qs = len(qs)
    tick = on_progress or _noop_progress
    tick(0, total_qs)
    for idx, q in enumerate(qs, start=1):
        t0 = time.perf_counter()
        try:
            body = brain.recall_memory(
                env, embedder, query=q.text, budget=budget, reranker=reranker
            )
        except EngineError:
            body = {"nodes": [], "sufficiency": {"verdict": "INSUFFICIENT"}}
        json.dumps(body, default=str)  # what the IPC handler pays to answer
        latencies.append((time.perf_counter() - t0) * 1000)
        spent = body.get("tokens")
        tokens.append(spent if isinstance(spent, int) else 0)
        nodes = body.get("nodes")
        ranked = [
            str(n.get("id"))
            for n in (nodes if isinstance(nodes, list) else [])
            if isinstance(n, dict)
            and not n.get("evidence_of")
            and str(n.get("id")) not in q.exclude
        ]
        sufficiency = body.get("sufficiency")
        verdicts.append(str(sufficiency.get("verdict")) if isinstance(sufficiency, dict) else "")
        rank = _first(ranked, set(q.gold), set(q.gold_turns), evidence_of)
        if q.type == "current":
            stale_rank = _first(ranked, set(q.stale))
            stale_served.append(stale_rank is not None)
            if rank is not None and stale_rank is not None and stale_rank < rank:
                rank = None  # the old answer came first: wrong for "what is current"
        strict.append(rank)
        lenient.append(rank if rank is not None else _first(ranked, set(q.lenient)))
        tick(idx, total_qs)
    metrics: dict[str, object] = {
        "latency_ms_p50": round(statistics.median(latencies), 1) if latencies else None,
        "latency_ms_p95": round(_p95(latencies), 1) if latencies else None,
        "budget": budget,
    }
    rng = random.Random(seed)  # noqa: S311
    groups: dict[str, list[int]] = defaultdict(list)
    for index, q in enumerate(qs):
        groups[f"type:{q.type}"].append(index)
        if q.type in ("echo", "lexical", "cross_app", "current"):
            groups["answerable"].append(index)
            groups[f"source:{q.source or 'unknown'}"].append(index)
            groups[f"overlap:{_bucket(q.overlap)}"].append(index)
            if q.origin == "human":
                groups["origin:human"].append(index)
    for name, members in sorted(groups.items()):
        if name == "type:unanswerable":
            sufficient = sum(1 for i in members if verdicts[i] == "SUFFICIENT")
            abstained = sum(1 for i in members if verdicts[i] == "INSUFFICIENT")
            metrics[name] = {
                "n": len(members),
                "false_sufficient": round(sufficient / len(members), 3) if members else None,
                "abstained": round(abstained / len(members), 3) if members else None,
                "verdicts": dict(Counter(verdicts[i] for i in members)),
            }
            continue
        ranks = [strict[i] for i in members]
        entry: dict[str, object] = {"n": len(members), "mrr": round(_mrr(ranks), 3)}
        for k in ks:
            entry[f"recall@{k}"] = _with_ci(ranks, k, rng)
        entry[f"lenient_recall@{max(ks)}"] = round(
            _recall_at([lenient[i] for i in members], max(ks)), 3
        )
        if name == "type:current" and stale_served:
            entry["stale_served"] = round(sum(stale_served) / len(stale_served), 3)
        if name == "answerable":
            entry["verdicts"] = dict(Counter(verdicts[i] for i in members))
            answered = [tokens[i] for i in members if strict[i] is not None]
            # Tokens of the pack per question it answered (rank within the pack), and overall.
            entry["tokens_per_answered"] = (
                round(sum(tokens[i] for i in members) / len(answered)) if answered else None
            )
            entry["tokens_per_question"] = (
                round(statistics.mean(tokens[i] for i in members)) if members else None
            )
        metrics[name] = entry
    return metrics, strict


def _first(
    ranked: Sequence[str],
    nodes: set[str],
    turns: set[str] = frozenset(),  # type: ignore[assignment]
    evidence_of: dict[str, set[str]] | None = None,
) -> int | None:
    """1-based rank of the first node in ``nodes``, or of a pointer citing one of ``turns``."""
    for index, node in enumerate(ranked, start=1):
        if node in nodes or (turns and evidence_of and turns & evidence_of.get(node, set())):
            return index
    return None


def _bucket(overlap: int) -> str:
    return "0" if overlap == 0 else "1-2" if overlap <= 2 else "3+"


def _pointer_evidence(store: MemoryStore) -> dict[str, set[str]]:
    return {
        p.id: {e["node_id"] for e in p.evidence}
        for p in store.pointers(statuses=("active", "superseded", "decayed"))
    }


def _with_ci(ranks: Sequence[int | None], k: int, rng: random.Random) -> dict[str, object]:
    """recall@k with a percentile bootstrap 95 % interval."""
    hits = [1 if r is not None and r <= k else 0 for r in ranks]
    if not hits:
        return {"value": None, "ci95": None}
    value = sum(hits) / len(hits)
    samples = sorted(
        sum(hits[rng.randrange(len(hits))] for _ in hits) / len(hits) for _ in range(BOOTSTRAP)
    )
    low, high = samples[int(0.025 * BOOTSTRAP)], samples[int(0.975 * BOOTSTRAP) - 1]
    return {"value": round(value, 3), "ci95": [round(low, 3), round(high, 3)]}


def compare(
    hits: dict[str, list[int | None]], qs: Sequence[LiveQuestion], *, k: int = 5
) -> dict[str, dict[str, object]]:
    """Exact McNemar test on paired hit@k over the answerable questions, per pair of encoders."""
    answerable = [i for i, q in enumerate(qs) if q.type != "unanswerable"]
    names = sorted(hits)
    out: dict[str, dict[str, object]] = {}
    for a_index, a in enumerate(names):
        for b in names[a_index + 1 :]:
            only_a = sum(1 for i in answerable if _hit(hits[a][i], k) and not _hit(hits[b][i], k))
            only_b = sum(1 for i in answerable if _hit(hits[b][i], k) and not _hit(hits[a][i], k))
            out[f"{a} vs {b}"] = {
                "k": k,
                "n": len(answerable),
                f"only_{a}": only_a,
                f"only_{b}": only_b,
                "p_mcnemar_exact": round(mcnemar_exact(only_a, only_b), 4),
            }
    return out


def _hit(rank: int | None, k: int) -> bool:
    return rank is not None and rank <= k


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value: a binomial test of ``b`` against ``b + c`` at 1/2."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(b, c) + 1)) / float(2**n)
    return float(min(1.0, 2 * tail))


# -- pointer precision ------------------------------------------------------------------------


def label_sample_rows(store: MemoryStore, n: int, rng: random.Random) -> list[dict[str, object]]:
    """Up to ``n`` active pointers with their evidence text, for the user to label."""
    pointers = store.pointers()
    rng.shuffle(pointers)
    rows: list[dict[str, object]] = []
    for p in pointers[:n]:
        turns = store.turns(e["node_id"] for e in p.evidence)
        rows.append(
            {
                "id": p.id,
                "kind": p.kind,
                "origin": "quotes_assistant" if p.quotes_assistant else "user_words",
                "text": p.text,
                "evidence": [
                    {"role": t.role, "text": clip(t.text, 500)}
                    for t in (turns.get(e["node_id"]) for e in p.evidence)
                    if t is not None
                ],
                "label": "",
                "_how": "set label to correct, incorrect or unsure",
            }
        )
    return rows


def score_labels(path: Path) -> dict[str, object]:
    """Precision of labelled pointers, overall and per kind, with Wilson 95 % intervals."""
    per_kind: dict[str, Counter[str]] = defaultdict(Counter)
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        label = str(row.get("label", "")).strip().lower()
        if label in ("correct", "incorrect", "unsure"):
            per_kind[str(row.get("kind", ""))][label] += 1
    total: Counter[str] = Counter()
    out: dict[str, object] = {}
    for kind, counts in sorted(per_kind.items()):
        total.update(counts)
        out[kind] = _precision(counts)
    out["all"] = _precision(total)
    return out


def _precision(counts: Counter[str]) -> dict[str, object]:
    good, bad = counts["correct"], counts["incorrect"]
    n = good + bad
    if not n:
        return {"n": 0, "precision": None, "unsure": counts["unsure"]}
    p, z = good / n, 1.96
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return {
        "n": n,
        "precision": round(p, 3),
        "ci95": [round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3)],
        "unsure": counts["unsure"],
    }


# -- helpers ----------------------------------------------------------------------------------


def _model_estimate(store: MemoryStore) -> int:
    """Tokens one model run (claude or cursor tier) would spend at the default budget.

    A prompt-size estimate; no call is made.
    """
    from koku.memory.text import estimate_tokens  # noqa: PLC0415

    budget = Budget().run
    spent = 0
    for ep in store.episodes_pending_pointers("never-run", 10_000):
        turns = [
            t
            for t in store.turns_of(ep.session_id)
            if ep.first_seq <= t.seq <= ep.last_seq and t.kind != "tool_call"
        ]
        size = min(6000, sum(min(len(t.text), 900) + 12 for t in turns))
        cost = estimate_tokens(SYSTEM_PROMPT) + int(size / 3.5) + 600
        if spent + cost > budget:
            break
        spent += cost
    return spent


def _recall_at(ranks: Sequence[int | None], k: int) -> float:
    return sum(1 for r in ranks if _hit(r, k)) / len(ranks) if ranks else 0.0


def _mrr(ranks: Sequence[int | None]) -> float:
    return sum(1.0 / r for r in ranks if r) / len(ranks) if ranks else 0.0


def _p95(values: Sequence[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1)]


def _private_dir(path: Path) -> None:
    """Create ``path`` and its parents below the private root with mode 0700.

    The private root gets its own ``.gitignore`` (``*``), so its files stay out of git in any
    repository the eval is run from, not only in this one.
    """
    old = os.umask(0o077)
    try:
        path.mkdir(parents=True, exist_ok=True)
    finally:
        os.umask(old)
    os.chmod(path, 0o700)
    for parent in path.parents:
        if parent.name == "private" and parent.parent.name == "heldout":
            ignore = parent / ".gitignore"
            if not ignore.exists():
                ignore.write_text("*\n", encoding="utf-8")
            break


def _private_write(path: Path, rows: Iterable[object] | None = None, text: str = "") -> None:
    """Write a file that is 0600 from the moment it exists."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        if rows is not None:
            for row in rows:
                handle.write(json.dumps(row, sort_keys=True, default=str) + "\n")
        else:
            handle.write(text)
    os.chmod(path, 0o600)


def _write_private(
    out_dir: Path,
    qs: Sequence[LiveQuestion],
    report: LiveReport,
    sample: Sequence[dict[str, object]],
    *,
    freeze: bool,
    base: Path,
) -> None:
    _private_write(out_dir / "questions.jsonl", (asdict(q) for q in qs))
    _private_write(out_dir / "pointers_to_label.jsonl", sample)
    _private_write(
        out_dir / "results.json", text=json.dumps(asdict(report), indent=2, sort_keys=True)
    )
    if freeze:
        _private_write(base / PRIVATE / FROZEN, (asdict(q) for q in qs))


def render(report: LiveReport) -> str:
    """Aggregate metrics as text (no question or answer text)."""
    lines = [
        f"boundary: {report.boundary}",
        f"questions: {json.dumps(report.questions, sort_keys=True)}",
        f"stored: {json.dumps(report.counts, sort_keys=True)}",
        f"stages (s): {json.dumps(report.stages_s, sort_keys=True)}",
        f"pointer run: {json.dumps(report.pointers, sort_keys=True)}",
    ]
    for name, metrics in report.per_encoder.items():
        lines.append(
            f"\n[{name}] p50 {metrics.get('latency_ms_p50')} ms, "
            f"p95 {metrics.get('latency_ms_p95')} ms, budget {metrics.get('budget')}"
        )
        for group, values in metrics.items():
            if isinstance(values, dict):
                lines.append(f"  {group}: {json.dumps(values, sort_keys=True)}")
    for pair, values in report.comparisons.items():
        lines.append(f"\n{pair}: {json.dumps(values, sort_keys=True)}")
    if report.pointer_precision:
        lines.append(f"\npointer precision: {json.dumps(report.pointer_precision, sort_keys=True)}")
    lines.extend(f"note: {note}" for note in report.notes)
    return "\n".join(lines) + "\n"


__all__ = [
    "LiveQuestion",
    "LiveReport",
    "compare",
    "load_questions",
    "make_questions",
    "mcnemar_exact",
    "render",
    "run_live",
    "score",
    "score_labels",
]
