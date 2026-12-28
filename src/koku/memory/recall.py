"""Model-free recall over memory nodes.

See ADR-058, docs/v2/04-architecture.md §7 and docs/v2/05-contracts.md §1.1.

Candidates come from two rankings over the same nodes — cosine similarity of int8 vectors and a
keyword score (IDF-weighted term hits) — fused by reciprocal rank (k = 60), then weighted by trust
and pointer strength. Age is not a penalty: a memory layer must find a decision from last year
as readily as one from last week (removing the 30-day recency weight raised recall@1 on the live
eval from 0.28 to 0.46, docs/v2/00-status-review.md §9b); superseded and decayed pointers are
filtered by status instead. No generative model runs; the query is encoded by the same local
encoder that embedded the nodes, or recall is keyword-only.

Sensitivity handling: the query and the returned node text are user content (redacted at
ingest). Neither is logged. ``personal`` nodes are returned because the caller is the user's own
agent (ADR-057); they are never pushed elsewhere.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from koku.memory.federated import CrossRefEdge, FederatedCandidate, Scope
from koku.memory.store import CONTENT_POLICY, MemoryStore, aware, now_utc
from koku.memory.text import clip, content_words, estimate_tokens
from koku.security import policy
from koku.vector import index as vindex
from koku.vector.embed import Embedder

#: RRF damping. 120 rather than the usual 60: a flatter fusion lets a node that only one ranking
#: finds keep its place.
RRF_K = 120
#: Weights of the two rankings in the fusion (weighted RRF; legacy-item tuning).
VECTOR_WEIGHT = 1.0
KEYWORD_WEIGHT = 1.0
CANDIDATES = 60
RERANK_TOP = 20
#: A pointer is the distilled form of its evidence (measured with ``koku eval --live``;
#: 1.15 → 1.4 in legacy-item, ADR-072 D7).
POINTER_BOOST = 1.4
AGREE_TOP = 10
#: Minimum query content-word coverage across the top delivered nodes (when query has >= 3 terms)
#: to avoid false LIKELY_SUFFICIENT verdicts on unanswerable queries (issue #14).
MIN_TERM_COVERAGE_FTS = 0.35
MIN_TERM_COVERAGE_HYBRID = 0.20
_HISTORY = re.compile(r"\b(why|before|previously|used to|changed|history|antes|por qu[eé])\b", re.I)
_RELATIVE = re.compile(r"^(\d{1,4})([dwmy])$")
KINDS = ("pointer", "preference", "episode", "turn")

#: Every rankable node with what the filters need. Tool calls and forgotten text are excluded.
_NODES = """
    SELECT t.id AS id, 'turn' AS kind, t.text AS text, coalesce(t.occurred_at, s.started_at) AS ts,
           'active' AS status, s.source AS source, t.session_id AS session, t.role AS role,
           CASE WHEN t.role = 'user' THEN 0.8 ELSE 0.5 END AS trust, 1.0 AS strength,
           NULL::TIMESTAMP AS valid_to, t.raw_hash AS raw_hash, t.episode_id AS episode,
           t.sensitivity AS sensitivity
      FROM mem_turns t JOIN mem_sessions s ON s.id = t.session_id
     WHERE t.kind <> 'tool_call' AND t.text <> ''
    UNION ALL
    SELECT e.id, 'episode', e.title || ' — ' || e.summary, e.started_at, e.status, s.source,
           e.session_id, '', 0.8, 1.0, e.ended_at, '', e.id, e.sensitivity
      FROM mem_episodes e JOIN mem_sessions s ON s.id = e.session_id
     WHERE e.title <> '' OR e.summary <> ''
    UNION ALL
    SELECT p.id, CASE WHEN p.kind = 'preference' THEN 'preference' ELSE 'pointer' END, p.text,
           p.valid_from, p.status,
           -- a pointer's sources are those of the sessions its evidence comes from
           coalesce((SELECT string_agg(DISTINCT ps.source, ',' ORDER BY ps.source)
                       FROM mem_sessions ps
                      WHERE list_contains(
                            json_extract_string(p.evidence, '$[*].session'), ps.id)), ''),
           '', p.kind, p.trust, p.strength, p.valid_to, '', '', p.sensitivity
      FROM mem_pointers p WHERE p.status NOT IN ('forgotten', 'closure')
"""


@dataclass(frozen=True, slots=True)
class Query:
    """A recall request (05-contracts §1.1)."""

    text: str
    budget: int = 1200
    since: datetime | None = None
    until: datetime | None = None
    kinds: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    include_history: bool = False


def parse_when(value: str, *, now: datetime | None = None, end: bool = False) -> datetime | None:
    """``2026-10-01``, an ISO time, or ``30d``/``4w``/``6m``/``1y`` before now."""
    text = value.strip()
    if not text:
        return None
    now = now or now_utc()
    match = _RELATIVE.match(text)
    if match:
        n, unit = int(match.group(1)), match.group(2)
        days = {"d": 1, "w": 7, "m": 30, "y": 365}[unit] * n
        return now - timedelta(days=days)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    if end and len(text) == 10:
        parsed += timedelta(days=1)
    return parsed


_SLASH_ONLY = re.compile(r"^/[a-z][a-z0-9_-]*$", re.IGNORECASE)


class Reranker(Protocol):
    """Optional cross-encoder reranker (e.g. ``FlashRankReranker``)."""

    def rerank(self, query: str, passages: Sequence[tuple[str, str]]) -> dict[str, float]:
        """Return ``{node_id: relevance_probability}`` in ``[0, 1]``."""


def _apply_rerank(
    query_text: str,
    scored: list[tuple[float, str]],
    nodes: dict[str, dict[str, object]],
    reranker: Reranker,
) -> list[tuple[float, str]]:
    """Rerank the top ``RERANK_TOP`` candidates; fall back to ``scored`` on any error."""
    head = scored[:RERANK_TOP]
    tail = scored[RERANK_TOP:]
    passages = [
        (node_id, str(nodes[node_id].get("text", ""))[:1500])
        for _, node_id in head
        if node_id in nodes
    ]
    if not passages:
        return scored
    try:
        ce_scores = reranker.rerank(query_text, passages)
    except Exception:
        return scored
    if not ce_scores:
        return scored
    top_rrf = head[0][0] if head and head[0][0] > 0 else 1.0
    floor = tail[0][0] if tail else 0.0
    reranked: list[tuple[float, str]] = []
    for base, node_id in head:
        ce = min(1.0, max(0.0, float(ce_scores.get(node_id, 0.0))))
        norm_rrf = base / top_rrf
        # Keep reranked scores strictly above tail's floor while preserving relative drop-off.
        blended = floor + (0.65 * ce + 0.35 * norm_rrf) * max(top_rrf, 1e-6)
        reranked.append((blended, node_id))
    reranked.sort(key=lambda item: (-item[0], item[1]))
    return reranked + tail


def recall(
    store: MemoryStore,
    query: Query,
    embedder: Embedder | None,
    *,
    explain: bool = False,
    reranker: Reranker | None = None,
) -> dict[str, object]:
    """Rank memory nodes for ``query`` and pack them within the token budget.

    With ``explain`` the result also carries ``explain``: every candidate with its vector and
    keyword ranks, the fused RRF score, the trust, strength and pointer factors, its final score
    and what happened to it. The ranking is the same either way.
    """
    started = time.perf_counter()
    history = query.include_history or bool(_HISTORY.search(query.text))
    where, params = _filters(query, history)
    keyword_scored = _keyword_rank(store, query.text, where, params)
    keyword = [node_id for node_id, _ in keyword_scored]
    vector_scored: list[tuple[str, float]] = []
    encoder = "fts-only"
    if embedder is not None:
        try:
            qvec = embedder.encode([query.text])[0]
        except Exception:  # an encoder failure degrades to keywords, it never fails the query
            qvec = []
        if qvec:
            encoder = embedder.model_id
            vector_scored = _vector_rank(store, qvec, embedder.model_id, where, params)
    vector = [node_id for node_id, _ in vector_scored]
    fused: dict[str, float] = {}
    for ranking, weight in ((vector, VECTOR_WEIGHT), (keyword, KEYWORD_WEIGHT)):
        for rank, node_id in enumerate(ranking):
            fused[node_id] = fused.get(node_id, 0.0) + weight / (RRF_K + rank + 1)
    nodes = _details(store, list(fused), where, params)
    scored: list[tuple[float, str]] = []
    for node_id, base in fused.items():
        node = nodes.get(node_id)
        if node is None:
            continue
        if node.get("kind") == "turn" and _SLASH_ONLY.match(str(node.get("text", "")).strip()):
            continue
        scored.append((base * _weight(node), node_id))
    scored.sort(key=lambda item: (-item[0], item[1]))
    if reranker is not None and scored:
        scored = _apply_rerank(query.text, scored, nodes, reranker)
    pack = _pack(store, scored, nodes, query.budget)
    pack["coverage"] = {
        **(vindex.coverage(store, embedder.model_id) if embedder is not None else {}),
        "encoder": encoder,
    }
    pack["withheld"] = _withheld(store, history)
    pack["content_policy"] = CONTENT_POLICY
    # Vector and keyword search agreeing on a top result is the signal that the answer is in
    # memory at all; top-10 agreement + query term coverage calibrates abstention (issue #14).
    agree = None if not vector else bool(set(vector[:AGREE_TOP]) & set(keyword[:AGREE_TOP]))
    semantic = bool(vector) and not encoder.startswith("hash")
    coverage = _top_term_coverage(query.text, pack)
    pack["sufficiency"] = _sufficiency(
        scored, pack, agree=agree, term_coverage=coverage, semantic=semantic
    )
    if explain:
        pack["explain"] = _explanation(
            query,
            history=history,
            encoder=encoder,
            vector=vector_scored,
            keyword=keyword_scored,
            fused=fused,
            nodes=nodes,
            scored=scored,
            pack=pack,
            agree=agree,
        )
    pack["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return pack


def _expand_aliases(store: MemoryStore, text: str) -> str:
    """Deterministically append canonical concept names matching aliases found in ``text``."""
    terms = set(content_words(text))
    if not terms:
        return text
    try:
        rows = store.env.execute("SELECT name, aliases::JSON FROM concepts").fetchall()
    except Exception:
        return text
    extra: list[str] = []
    for name, raw_aliases in rows:
        cname = str(name).strip()
        if not cname:
            continue
        aliases: list[str] = []
        if isinstance(raw_aliases, str):
            try:
                import json  # noqa: PLC0415

                parsed = json.loads(raw_aliases)
                if isinstance(parsed, list):
                    aliases = [str(item) for item in parsed]
            except ValueError:
                aliases = []
        alias_words = {w for a in aliases for w in content_words(a)}
        if alias_words & terms and cname.lower() not in text.lower():
            extra.append(cname)
            if len(extra) >= 3:
                break
    return f"{text} {' '.join(extra)}" if extra else text


def candidates_for_federation(
    store: MemoryStore,
    query: Query,
    embedder: Embedder | None,
    *,
    scope: Scope,
    vault_prefix: str = "",
) -> tuple[list[FederatedCandidate], list[CrossRefEdge], list[dict[str, object]], str]:
    """Fetch ranked candidates, cross-vault edges, and context cards from one vault.

    Intended for Python-side multi-vault fusion (M1 / D3) so each vault is queried under its own
    lock without cross-connection DuckDB ``ATTACH``.
    """
    prefix = vault_prefix or ("brain" if scope == "global" else scope)
    history = query.include_history or bool(_HISTORY.search(query.text))
    where, params = _filters(query, history)
    expanded_text = _expand_aliases(store, query.text)
    keyword_scored = _keyword_rank(store, expanded_text, where, params)
    kw_rank = {node_id: idx + 1 for idx, (node_id, _) in enumerate(keyword_scored)}

    vec_rank: dict[str, int] = {}
    encoder = "fts-only"
    if embedder is not None:
        try:
            qvec = embedder.encode([expanded_text])[0]
        except Exception:
            qvec = []
        if qvec:
            encoder = embedder.model_id
            vector_scored = _vector_rank(store, qvec, embedder.model_id, where, params)
            vec_rank = {node_id: idx + 1 for idx, (node_id, _) in enumerate(vector_scored)}

    node_ids = list(dict.fromkeys([*kw_rank, *vec_rank]))
    details = _details(store, node_ids, where, params) if node_ids else {}

    # Canonical URN lookup for promoted pointer stubs (zero duplication across vaults).
    canonical_map: dict[str, str] = {}
    if node_ids:
        try:
            c_rows = store.env.execute(
                "SELECT id, canonical_urn FROM mem_pointers "
                "WHERE canonical_urn IS NOT NULL AND list_contains(?, id)",
                [node_ids],
            ).fetchall()
            canonical_map = {str(r[0]): str(r[1]) for r in c_rows if r[1]}
        except Exception:
            canonical_map = {}

    candidates: list[FederatedCandidate] = []
    for node_id in node_ids:
        node = details.get(node_id)
        if node is None:
            continue
        urn = f"{prefix}:{node_id}"
        candidates.append(
            FederatedCandidate(
                urn=urn,
                node_id=node_id,
                scope=scope,
                text=str(node["text"]),
                kind=str(node["kind"]),
                trust=float(node["trust"]),
                strength=float(node["strength"]),
                keyword_rank=kw_rank.get(node_id),
                vector_rank=vec_rank.get(node_id),
                canonical_urn=canonical_map.get(node_id),
            )
        )

    edges: list[CrossRefEdge] = []
    for local_id, target_urn, relation in store.cross_refs():
        if relation in ("applies", "governed_by", "overrides", "promoted_to"):
            edges.append(
                CrossRefEdge(
                    local_urn=f"{prefix}:{local_id}",
                    target_urn=target_urn,
                    relation=relation,  # type: ignore[arg-type]
                    scope=scope,
                )
            )

    cards = store.context_cards()
    return candidates, edges, cards, encoder


def _weight(node: dict[str, Any]) -> float:
    """Trust * strength * the pointer boost: what turns an RRF score into the final one."""
    weight = _trust_factor(node) * _strength_factor(node)
    if node["kind"] in ("pointer", "preference"):
        weight *= POINTER_BOOST
    return weight


def _trust_factor(node: dict[str, Any]) -> float:
    return 0.5 + 0.5 * float(node["trust"])


def _strength_factor(node: dict[str, Any]) -> float:
    return max(0.3, float(node["strength"]))


def _explanation(
    query: Query,
    *,
    history: bool,
    encoder: str,
    vector: Sequence[tuple[str, float]],
    keyword: Sequence[tuple[str, float]],
    fused: dict[str, float],
    nodes: dict[str, dict[str, Any]],
    scored: Sequence[tuple[float, str]],
    pack: dict[str, object],
    agree: bool | None,
) -> dict[str, object]:
    """Why each candidate ranked where it did, and what the pack did with it. User content."""
    v_rank = {node_id: (i + 1, s) for i, (node_id, s) in enumerate(vector)}
    k_rank = {node_id: (i + 1, s) for i, (node_id, s) in enumerate(keyword)}
    delivered = pack.get("nodes")
    lines = delivered if isinstance(delivered, list) else []
    ranked = {str(n["id"]) for n in lines if isinstance(n, dict) and "evidence_of" not in n}
    added = {
        str(n["id"]): str(n["evidence_of"])
        for n in lines
        if isinstance(n, dict) and "evidence_of" in n
    }
    last = max((i for i, (_, nid) in enumerate(scored) if nid in ranked), default=-1)
    candidates: list[dict[str, object]] = []
    for position, (score, node_id) in enumerate(scored):
        node = nodes[node_id]
        vr, vs = v_rank.get(node_id, (None, None))
        kr, ks = k_rank.get(node_id, (None, None))
        if node_id in ranked:
            outcome = "delivered"
        elif node_id in added:
            outcome = "delivered_as_evidence"  # already in the pack beside its pointer
        elif position < last:
            outcome = "skipped"
        else:
            outcome = "cut_by_budget"
        candidates.append(
            {
                "position": position + 1,
                "id": node_id,
                "kind": node["kind"] if node["kind"] != "pointer" else str(node["role"]),
                "text": clip(str(node["text"]), 160),
                "status": node["status"],
                "vector_rank": vr,
                "vector_cosine": round(vs, 4) if vs is not None else None,
                "keyword_rank": kr,
                "keyword_score": round(ks, 4) if ks is not None else None,
                "rrf": round(fused[node_id], 6),
                "trust": round(float(node["trust"]), 3),
                "trust_factor": round(_trust_factor(node), 3),
                "strength": round(float(node["strength"]), 3),
                "strength_factor": round(_strength_factor(node), 3),
                "pointer_boost": POINTER_BOOST
                if node["kind"] in ("pointer", "preference")
                else 1.0,
                "score": round(score, 6),
                "outcome": outcome,
            }
        )
    return {
        "query_terms": list(dict.fromkeys(content_words(query.text)))[:12],
        "encoder": encoder,
        "history_mode": history,
        "statuses": ["active", "superseded", "decayed"] if history else ["active"],
        "formula": (
            "score = RRF * trust_factor * strength_factor * pointer_boost; "
            f"RRF = Σ weight/({RRF_K} + rank) over the vector (weight {VECTOR_WEIGHT}) and "
            f"keyword (weight {KEYWORD_WEIGHT}) rankings; "
            "trust_factor = 0.5 + 0.5 * trust; strength_factor = max(0.3, strength); "
            f"pointer_boost = {POINTER_BOOST} for pointers and preferences"
        ),
        "rankings": {"vector": len(vector), "keyword": len(keyword), "fused": len(fused)},
        "agreement": {
            "top": AGREE_TOP,
            "agree": agree,
            "shared": sorted(
                {n for n, _ in vector[:AGREE_TOP]} & {n for n, _ in keyword[:AGREE_TOP]}
            ),
        },
        "candidates": candidates,
        "expansion": [{"id": turn, "evidence_of": of} for turn, of in added.items()],
    }


def _filters(query: Query, history: bool) -> tuple[str, list[object]]:
    where = " WHERE list_contains(?, n.status)"
    params: list[object] = [["active", "superseded", "decayed"] if history else ["active"]]
    kinds = [k for k in query.kinds if k in KINDS]
    if kinds:
        where += " AND list_contains(?, n.kind)"
        params.append(kinds)
    if query.sources:
        # Every node must come from a listed source; a pointer counts when any of its
        # evidence sessions does (its ``source`` lists them, comma separated).
        where += " AND list_has_any(?, string_split(n.source, ','))"
        params.append(list(query.sources))
    if query.since is not None:
        where += " AND n.ts >= ?"
        params.append(query.since.astimezone(UTC).replace(tzinfo=None))
    if query.until is not None:
        where += " AND n.ts < ?"
        params.append(query.until.astimezone(UTC).replace(tzinfo=None))
    return where, params


def _keyword_rank(
    store: MemoryStore, text: str, where: str, params: list[object]
) -> list[tuple[str, float]]:
    """IDF-weighted term hits over the filtered nodes, computed in DuckDB, best first."""
    terms = list(dict.fromkeys(content_words(text)))[:12]
    if not terms:
        return []
    base = f"SELECT n.id, lower(n.text) AS body FROM ({_NODES}) n{where}"  # noqa: S608
    counts = ", ".join("count(*) FILTER (WHERE contains(body, ?))" for _ in terms)
    row = store.env.execute(
        f"SELECT count(*), {counts} FROM ({base}) b",  # noqa: S608
        [*terms, *params],
    ).fetchone()
    if row is None or not row[0]:
        return []
    total = int(row[0])
    weights = [
        (term, math.log(1 + total / (1 + int(df))))
        for term, df in zip(terms, row[1:], strict=True)
        if df
    ]
    if not weights:
        return []
    score = " + ".join("CASE WHEN contains(body, ?) THEN ? ELSE 0 END" for _ in weights)
    bound: list[object] = []
    for term, weight in weights:
        bound.extend([term, weight])
    rows = store.env.execute(
        f"SELECT id, s FROM (SELECT id, ({score}) / (1 + 0.15 * ln(greatest(1, "  # noqa: S608
        f"length(body) // 400))) AS s FROM ({base}) b) WHERE s > 0 ORDER BY s DESC, id LIMIT ?",
        [*bound, *params, CANDIDATES],
    ).fetchall()
    return [(str(r[0]), float(r[1])) for r in rows]


def _vector_rank(
    store: MemoryStore, qvec: Sequence[float], model_id: str, where: str, params: list[object]
) -> list[tuple[str, float]]:
    rows = store.env.execute(
        "SELECT n.id, list_cosine_similarity(CAST(v.vec AS FLOAT[]), CAST(? AS FLOAT[])) AS s "  # noqa: S608
        f"FROM ({_NODES}) n JOIN mem_vectors v ON v.node_id = n.id AND v.model = ?{where} "
        "ORDER BY s DESC NULLS LAST, n.id LIMIT ?",
        [vindex.quantize_query(qvec), model_id, *params, CANDIDATES],
    ).fetchall()
    return [(str(r[0]), float(r[1])) for r in rows if r[1] is not None and float(r[1]) > 0.05]


def _details(
    store: MemoryStore, node_ids: list[str], where: str, params: list[object]
) -> dict[str, dict[str, Any]]:
    if not node_ids:
        return {}
    cursor = store.env.execute(
        f"SELECT * FROM ({_NODES}) n{where} AND list_contains(?, n.id)",  # noqa: S608
        [*params, node_ids],
    )
    names = [d[0] for d in cursor.description]
    out: dict[str, dict[str, Any]] = {}
    for row in cursor.fetchall():
        item = dict(zip(names, row, strict=True))
        if not policy.recallable(str(item.pop("sensitivity"))):  # NOT NULL in every table
            continue  # a sealed node is searched only in its own scope (ADR-072 D1)
        item["at"] = aware(item.pop("ts"))
        item["valid_to"] = aware(item["valid_to"])
        out[str(item["id"])] = item
    return out


def _pack(
    store: MemoryStore,
    scored: Sequence[tuple[float, str]],
    nodes: dict[str, dict[str, Any]],
    budget: int,
) -> dict[str, object]:
    limit = int(budget * 0.9)
    used = 0
    lines: list[dict[str, object]] = []
    seen: set[str] = set()
    meta = store.session_meta({str(n["session"]) for n in nodes.values() if n["session"]})
    pointer_rows = {
        p.id: p
        for p in store.pointers(
            ids=[
                node_id for _, node_id in scored[:CANDIDATES] if node_id.startswith(("PT-", "PF-"))
            ]
        )
    }
    for score, node_id in scored:
        if node_id in seen:
            continue
        node = nodes[node_id]
        item = _view(node, score, meta, pointer_rows.get(node_id))
        cost = estimate_tokens(str(item["text"])) + 18
        if used + cost > limit:
            break
        lines.append(item)
        seen.add(node_id)
        used += cost
        evidence = item.get("evidence")
        if isinstance(evidence, list) and evidence:
            first = str(evidence[0])
            turn = store.turns([first]).get(first)
            shown = turn is not None and policy.recallable(turn.sensitivity)
            if turn is not None and shown and first not in seen and turn.text:
                extra = {
                    "id": turn.id,
                    "kind": "turn",
                    "text": clip(turn.text, 300),
                    "at": turn.at.date().isoformat() if turn.at else None,
                    "source": meta.get(turn.session_id, {}).get("source", ""),
                    "session": turn.session_id,
                    "role": turn.role,
                    "score": round(score, 5),
                    "evidence_of": node_id,
                }
                extra_cost = estimate_tokens(str(extra["text"])) + 18
                if used + extra_cost <= limit:
                    lines.append(extra)
                    seen.add(first)
                    used += extra_cost
    return {"resultType": "complete", "nodes": lines, "tokens": used, "next": _next(lines)}


def _view(
    node: dict[str, Any],
    score: float,
    meta: dict[str, dict[str, Any]],
    pointer: Any,  # noqa: ANN401
) -> dict[str, object]:
    at = node["at"]
    session = str(node["session"] or "")
    item: dict[str, object] = {
        "id": node["id"],
        "kind": node["kind"] if node["kind"] not in ("pointer",) else str(node["role"]),
        "text": clip(str(node["text"]), 400),
        "at": at.date().isoformat() if isinstance(at, datetime) else None,
        "source": node["source"] or (meta.get(session, {}).get("source", "") if session else ""),
        "trust": round(float(node["trust"]), 3),
        "score": round(score, 5),
        "status": node["status"],
    }
    if session:
        item["session"] = session
    if node["kind"] == "turn":
        item["role"] = node["role"]
    if node["valid_to"] is not None:
        item["valid_to"] = node["valid_to"].date().isoformat()
    if pointer is not None:
        item["evidence"] = [e["node_id"] for e in pointer.evidence]
        item["origin"] = "quotes_assistant" if pointer.quotes_assistant else "user_words"
        if not item["source"]:
            sessions = {e.get("session", "") for e in pointer.evidence}
            sources = {meta.get(s, {}).get("source", "") for s in sessions} - {""}
            item["source"] = ",".join(sorted(sources))
    return item


def _next(lines: Sequence[dict[str, object]]) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for line in lines[:5]:
        if line.get("kind") == "episode":
            out.append(
                {"action": "ctx_get", "ref": line["id"], "level": "context", "est_tokens": 400}
            )
    return out[:3]


def _withheld(store: MemoryStore, history: bool) -> dict[str, object]:
    row = store.env.execute(
        "SELECT count(*) FILTER (WHERE status = 'decayed'), "
        "count(*) FILTER (WHERE status = 'superseded') FROM mem_pointers"
    ).fetchone()
    decayed, superseded = (int(row[0]), int(row[1])) if row else (0, 0)
    out: dict[str, object] = {"sealed_not_searched": ["me"]}
    if not history:
        out["decayed"] = decayed
        out["superseded"] = superseded
    return out


def _top_term_coverage(query_text: str, pack: dict[str, object]) -> float | None:
    """Fraction of query content words covered across the top 5 delivered nodes."""
    q_terms = set(content_words(query_text))
    if len(q_terms) < 3:
        return None
    nodes = pack.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return 0.0
    covered: set[str] = set()
    for node in nodes[:5]:
        if not isinstance(node, dict):
            continue
        text = str(node.get("text", ""))
        if text:
            covered.update(content_words(text))
    return len(q_terms & covered) / len(q_terms)


def _sufficiency(
    scored: Sequence[tuple[float, str]],
    pack: dict[str, object],
    *,
    agree: bool | None = None,
    term_coverage: float | None = None,
    semantic: bool = False,
) -> dict[str, object]:
    # A best-cosine threshold was measured and rejected: neither encoder
    # separates answerable from unanswerable questions by similarity; agreement + query term
    # coverage does better (issue #14). Dense semantic encoders skip the lexical coverage gate
    # when rankings already agree so zero-overlap paraphrases are not falsely abstained.
    nodes = pack.get("nodes")
    delivered = nodes if isinstance(nodes, list) else []
    if not delivered:
        return {"verdict": "INSUFFICIENT", "reasons": ["no memory matched the query"]}
    if agree is False:
        return {
            "verdict": "INSUFFICIENT",
            "reasons": [
                "vector and keyword search share none of their top results — "
                "this is probably not in memory; the nodes are the closest matches"
            ],
        }
    min_cov = MIN_TERM_COVERAGE_FTS if agree is None else MIN_TERM_COVERAGE_HYBRID
    if term_coverage is not None and term_coverage < min_cov and not (semantic and agree is True):
        return {
            "verdict": "INSUFFICIENT",
            "reasons": [
                "top matches cover too few query terms — "
                "this is probably not in memory; the nodes are the closest matches"
            ],
        }
    pointer_with_evidence = any(
        isinstance(n, dict) and str(n.get("evidence_of", "")).startswith(("PT-", "PF-"))
        for n in delivered
    )
    # The drop-off compares the last *ranked* node delivered with the first one left out;
    # evidence turns added beside a pointer are not ranked and do not count.
    ranked = sum(1 for n in delivered if isinstance(n, dict) and "evidence_of" not in n)
    reasons: list[str] = []
    if ranked >= len(scored):
        # Every candidate fit: nothing separates the relevant from the merely matching.
        reasons.append("every candidate was delivered — relevance is not separable")
        if not pointer_with_evidence:
            reasons.append("no pointer with its evidence in the pack")
        return {"verdict": "LIKELY_SUFFICIENT", "reasons": reasons}
    nxt = scored[ranked][0]
    dropoff = scored[ranked - 1][0] / nxt if ranked and nxt > 0 else math.inf
    if pointer_with_evidence and dropoff > 2.0:
        return {
            "verdict": "SUFFICIENT",
            "reasons": ["a pointer and its evidence turn were delivered", "clear drop-off"],
        }
    if not pointer_with_evidence:
        reasons.append("no pointer with its evidence in the pack")
    if dropoff <= 2.0:
        reasons.append("flat relevance — more may exist (raise budget or narrow the time window)")
    return {"verdict": "LIKELY_SUFFICIENT", "reasons": reasons}
