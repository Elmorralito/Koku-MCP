"""Python-side 3-tier federated recall fusion, override resolution, and token-economy packing.

Design guarantees (M1 / D3 / D8):
- Zero same-process DuckDB cross-connection ``ATTACH``: callers fetch ranked candidates
  independently from each vault handle under its own ``vault_lock``, release the locks, and
  fuse them here in pure Python.
- Canonical specificity precedence: ``project > workspace > global`` via ``overrides`` edges.
- Adaptive cutoff stops packing once reranker probability drops below ``ADAPTIVE_MIN_PROB``
  or falls more than ``ADAPTIVE_DROP_RATIO`` below rank #1, preventing low-value tail padding.
- Universal session deduplication tracks delivered URNs per ``(agent_id, session_id)`` and
  returns already-sent URNs in compact ``already_in_context`` handles.
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

Scope = Literal["project", "workspace", "global"]

RRF_K = 60
L0_DEFAULT_BUDGET = 350
ADAPTIVE_MIN_PROB = 0.35
ADAPTIVE_DROP_RATIO = 0.50

SCOPE_BOOST: dict[Scope, float] = {
    "project": 1.15,
    "workspace": 1.05,
    "global": 1.00,
}

SCOPE_RANK: dict[Scope, int] = {
    "project": 3,
    "workspace": 2,
    "global": 1,
}


def estimate_tokens(text: str) -> int:
    """Fast conservative token estimate (~4 chars/token, minimum 1 for non-empty text)."""
    stripped = text.strip()
    if not stripped:
        return 0
    return max(1, math.ceil(len(stripped) / 4))


@dataclass(frozen=True, slots=True)
class FederatedCandidate:
    """One ranked candidate fetched from a single vault tier."""

    urn: str
    node_id: str
    scope: Scope
    text: str
    kind: str = "pointer"
    trust: float = 0.8
    strength: float = 1.0
    keyword_rank: int | None = None
    vector_rank: int | None = None
    ce_prob: float | None = None
    canonical_urn: str | None = None


@dataclass(frozen=True, slots=True)
class CrossRefEdge:
    """Directed cross-vault edge (``overrides`` or ``promoted_to``)."""

    local_urn: str
    target_urn: str
    relation: Literal["applies", "governed_by", "overrides", "promoted_to"]
    scope: Scope


@dataclass(frozen=True, slots=True)
class PackedResult:
    """Result of federated fusion + override filtering + adaptive L0 packing."""

    items: tuple[FederatedCandidate, ...]
    already_in_context: tuple[str, ...]
    overridden: tuple[str, ...]
    tokens_delivered: int
    dedup_saved: int
    cutoff_saved: int
    verdict: Literal["SUFFICIENT", "LIKELY_SUFFICIENT", "INSUFFICIENT"]


MAX_LEDGER_SESSIONS = 256


@dataclass
class SessionLedger:
    """Thread-safe bounded URN ledger per ``(agent_id, session_id)`` for delta dedup."""

    max_sessions: int = MAX_LEDGER_SESSIONS
    _seen: OrderedDict[tuple[str, str], set[str]] = field(default_factory=OrderedDict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def has(self, agent_id: str, session_id: str, urn: str) -> bool:
        """Whether ``urn`` was already delivered in this session."""
        key = (agent_id, session_id)
        with self._lock:
            bucket = self._seen.get(key)
            if bucket is None:
                return False
            self._seen.move_to_end(key)
            return urn in bucket

    def mark(self, agent_id: str, session_id: str, urns: Iterable[str]) -> None:
        """Record ``urns`` as delivered for ``(agent_id, session_id)``."""
        key = (agent_id, session_id)
        with self._lock:
            bucket = self._seen.get(key)
            if bucket is None:
                bucket = set()
                self._seen[key] = bucket
            else:
                self._seen.move_to_end(key)
            bucket.update(urns)
            while len(self._seen) > self.max_sessions:
                self._seen.popitem(last=False)

    def reset(self, agent_id: str, session_id: str) -> None:
        """Clear delivered state (e.g. on ``SessionStart(source=compact)``)."""
        with self._lock:
            self._seen.pop((agent_id, session_id), None)


def fuse_rrf(
    candidates: Sequence[FederatedCandidate],
    *,
    k: int = RRF_K,
) -> list[tuple[FederatedCandidate, float]]:
    """Fuse keyword and vector ranks across vaults via Reciprocal Rank Fusion."""
    best_by_urn: dict[str, FederatedCandidate] = {}
    scores: dict[str, float] = defaultdict(float)

    for cand in candidates:
        key = cand.canonical_urn or cand.urn
        prev = best_by_urn.get(key)
        if prev is None or SCOPE_RANK[cand.scope] > SCOPE_RANK[prev.scope]:
            best_by_urn[key] = cand
        if cand.keyword_rank is not None and cand.keyword_rank >= 1:
            scores[key] += 1.0 / (k + cand.keyword_rank)
        if cand.vector_rank is not None and cand.vector_rank >= 1:
            scores[key] += 1.0 / (k + cand.vector_rank)

    ranked: list[tuple[FederatedCandidate, float]] = []
    for key, cand in best_by_urn.items():
        base = scores[key]
        ce = cand.ce_prob if cand.ce_prob is not None else min(1.0, base * 30.0)
        final = (
            ce
            * (0.5 + 0.5 * max(0.0, min(1.0, cand.trust)))
            * max(0.3, min(1.0, cand.strength))
            * SCOPE_BOOST[cand.scope]
        )
        ranked.append((cand, final))

    ranked.sort(key=lambda pair: (-pair[1], -SCOPE_RANK[pair[0].scope], pair[0].urn))
    return ranked


def suppressed_by_overrides(
    edges: Sequence[CrossRefEdge],
) -> set[str]:
    """Compute target URNs suppressed by higher-specificity ``overrides`` edges."""
    return {edge.target_urn for edge in edges if edge.relation == "overrides"}


def calibrate_verdict(
    top_scores: Sequence[float],
    *,
    tau_low: float = 0.25,
    tau_high: float = 0.65,
    delta_margin: float = 0.10,
) -> Literal["SUFFICIENT", "LIKELY_SUFFICIENT", "INSUFFICIENT"]:
    """Calibrated abstention verdict based on top reranked probabilities."""
    if not top_scores or top_scores[0] < tau_low:
        return "INSUFFICIENT"
    top1 = top_scores[0]
    top5 = top_scores[4] if len(top_scores) >= 5 else 0.0
    if top1 >= tau_high and (top1 - top5 >= delta_margin or len(top_scores) == 1):
        return "SUFFICIENT"
    return "LIKELY_SUFFICIENT"


def pack_federated(
    candidates: Sequence[FederatedCandidate],
    *,
    edges: Sequence[CrossRefEdge] = (),
    budget: int = L0_DEFAULT_BUDGET,
    ledger: SessionLedger | None = None,
    agent_id: str = "default",
    session_id: str = "",
    ce_scores: Mapping[str, float] | None = None,
    min_prob: float = ADAPTIVE_MIN_PROB,
    drop_ratio: float = ADAPTIVE_DROP_RATIO,
) -> PackedResult:
    """Fuse, apply overrides, deduplicate per session, and adaptively pack up to ``budget``."""
    enriched = [
        FederatedCandidate(
            urn=c.urn,
            node_id=c.node_id,
            scope=c.scope,
            text=c.text,
            kind=c.kind,
            trust=c.trust,
            strength=c.strength,
            keyword_rank=c.keyword_rank,
            vector_rank=c.vector_rank,
            ce_prob=(
                ce_scores[c.urn] if ce_scores is not None and c.urn in ce_scores else c.ce_prob
            ),
            canonical_urn=c.canonical_urn,
        )
        for c in candidates
    ]

    ranked = fuse_rrf(enriched)
    suppressed = suppressed_by_overrides(edges)

    overridden: list[str] = []
    already_in_context: list[str] = []
    packed: list[FederatedCandidate] = []
    kept_probs: list[float] = []
    tokens_delivered = 0
    dedup_saved = 0
    cutoff_saved = 0
    top_prob: float | None = None

    for cand, score in ranked:
        effective_urn = cand.canonical_urn or cand.urn
        if cand.urn in suppressed or effective_urn in suppressed:
            overridden.append(effective_urn)
            continue

        prob = cand.ce_prob if cand.ce_prob is not None else score
        if top_prob is None:
            top_prob = prob

        # Adaptive reranker cutoff: never pad with low-relevance tail noise.
        if packed and (prob < min_prob or (top_prob > 0 and prob < top_prob * (1.0 - drop_ratio))):
            cutoff_saved += estimate_tokens(cand.text)
            continue

        cost = estimate_tokens(cand.text)
        if ledger is not None and session_id and ledger.has(agent_id, session_id, effective_urn):
            already_in_context.append(effective_urn)
            dedup_saved += cost
            kept_probs.append(prob)
            continue

        if tokens_delivered + cost > budget and packed:
            cutoff_saved += cost
            continue

        packed.append(cand)
        tokens_delivered += cost
        kept_probs.append(prob)

    if ledger is not None and session_id and packed:
        ledger.mark(agent_id, session_id, [c.canonical_urn or c.urn for c in packed])

    return PackedResult(
        items=tuple(packed),
        already_in_context=tuple(already_in_context),
        overridden=tuple(overridden),
        tokens_delivered=tokens_delivered,
        dedup_saved=dedup_saved,
        cutoff_saved=cutoff_saved,
        verdict=calibrate_verdict(kept_probs),
    )
