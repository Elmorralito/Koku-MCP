"""Teaching Loop v2: Token-ROI VoI scoring, behavioral triggers, and active ``learn`` builder."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

TriggerKind = Literal[
    "recurring_shorthand",
    "repeated_doc_reread",
    "cross_agent_correction",
]

RecommendedAction = Literal[
    "define_shorthand",
    "create_card",
    "promote_global",
    "confirm_project",
]

_SHORTHAND_RE = re.compile(r"\b[A-Z][A-Z0-9_-]{2,11}\b")
_IGNORE_TOKENS = frozenset(
    {"HTTP", "JSON", "YAML", "HTML", "UUID", "TODO", "NOTE", "TRUE", "FALSE"}
)


@dataclass(frozen=True, slots=True)
class TeachingCandidateV2:
    """Ranked teaching candidate surfaced in ``/inbox`` and ``koku learn``."""

    candidate_id: str
    trigger: TriggerKind
    action: RecommendedAction
    label: str
    rationale: str
    voi_score: float
    est_tokens_saved_per_session: int


@dataclass(frozen=True, slots=True)
class QuickLearnEntry:
    """Validated entry produced by ``koku learn`` or the UI Quick-Teach composer."""

    summary: str
    detail: str
    kind: str
    scope: Literal["project", "workspace", "global"]
    trust: float = 0.95


def compute_voi(
    *,
    p_wrong: float,
    impact: float,
    reach_factor: float,
    in_active_stage: bool = False,
    est_tokens_saved: int = 0,
) -> float:
    """Compute upgraded Value-of-Information score.

    ``VoI = p_wrong * impact * reach_factor * project_boost * token_roi_boost``.
    """
    project_boost = 1.6 if in_active_stage else 1.0
    token_roi_boost = 1.0 + min(1.0, max(0, est_tokens_saved) / 1000.0)
    return round(
        max(0.0, p_wrong)
        * max(0.0, impact)
        * max(0.1, reach_factor)
        * project_boost
        * token_roi_boost,
        4,
    )


def detect_recurring_shorthand(
    session_texts: Sequence[tuple[str, str]],
    *,
    known_aliases: frozenset[str] = frozenset(),
    min_sessions: int = 2,
    in_active_stage: bool = False,
) -> list[TeachingCandidateV2]:
    """Detect uppercase shorthand/codenames recurring across ``>= min_sessions`` sessions."""
    sessions_by_term: dict[str, set[str]] = defaultdict(set)
    for session_id, text in session_texts:
        for token in _SHORTHAND_RE.findall(text):
            if token in _IGNORE_TOKENS or token in known_aliases:
                continue
            sessions_by_term[token].add(session_id)

    candidates: list[TeachingCandidateV2] = []
    for term, sids in sorted(sessions_by_term.items()):
        if len(sids) < min_sessions:
            continue
        voi = compute_voi(
            p_wrong=0.75,
            impact=0.8,
            reach_factor=min(2.0, len(sids) / 2.0),
            in_active_stage=in_active_stage,
            est_tokens_saved=180,
        )
        candidates.append(
            TeachingCandidateV2(
                candidate_id=f"CAND-SH-{term}",
                trigger="recurring_shorthand",
                action="define_shorthand",
                label=term,
                rationale=f"Seen across {len(sids)} sessions without a shorthand definition.",
                voi_score=voi,
                est_tokens_saved_per_session=180,
            )
        )
    return candidates


def detect_repeated_doc_reread(
    doc_reads: Sequence[tuple[str, str, int]],
    *,
    card_uris: frozenset[str] = frozenset(),
    min_sessions: int = 3,
    min_tokens: int = 2000,
) -> list[TeachingCandidateV2]:
    """Detect large docs read across ``>= min_sessions`` without a Context Card."""
    sessions_by_uri: dict[str, set[str]] = defaultdict(set)
    max_tok_by_uri: dict[str, int] = {}
    for session_id, uri, tokens in doc_reads:
        if uri in card_uris or tokens < min_tokens:
            continue
        sessions_by_uri[uri].add(session_id)
        max_tok_by_uri[uri] = max(max_tok_by_uri.get(uri, 0), tokens)

    candidates: list[TeachingCandidateV2] = []
    for uri, sids in sorted(sessions_by_uri.items()):
        if len(sids) < min_sessions:
            continue
        saved = max(200, max_tok_by_uri[uri] - 200)
        voi = compute_voi(
            p_wrong=0.6,
            impact=0.9,
            reach_factor=min(2.5, len(sids) / 2.0),
            in_active_stage=True,
            est_tokens_saved=saved,
        )
        candidates.append(
            TeachingCandidateV2(
                candidate_id=f"CAND-CARD-{len(candidates) + 1}",
                trigger="repeated_doc_reread",
                action="create_card",
                label=uri,
                rationale=(
                    f"Read {len(sids)} times (~{max_tok_by_uri[uri]} tok) without a Context Card."
                ),
                voi_score=voi,
                est_tokens_saved_per_session=saved,
            )
        )
    return candidates


def detect_cross_agent_correction(
    corrections: Sequence[tuple[str, str, bool]],
) -> list[TeachingCandidateV2]:
    """Surface corrections given to one agent (e.g. Cursor) so all agents learn them."""
    candidates: list[TeachingCandidateV2] = []
    for idx, (agent_id, text, is_global_rule) in enumerate(corrections, start=1):
        action: RecommendedAction = "promote_global" if is_global_rule else "confirm_project"
        voi = compute_voi(
            p_wrong=0.85,
            impact=0.9,
            reach_factor=1.5 if is_global_rule else 1.1,
            in_active_stage=not is_global_rule,
            est_tokens_saved=250,
        )
        candidates.append(
            TeachingCandidateV2(
                candidate_id=f"CAND-XAG-{idx}",
                trigger="cross_agent_correction",
                action=action,
                label=text.strip()[:120],
                rationale=f"Correction taught via {agent_id}; share across all local agents.",
                voi_score=voi,
                est_tokens_saved_per_session=250,
            )
        )
    return candidates


def build_quick_learn_entry(
    summary: str,
    *,
    detail: str = "",
    kind: str = "preference",
    scope: Literal["project", "workspace", "global"] = "project",
) -> QuickLearnEntry:
    """Validate and construct a ``QuickLearnEntry`` (``summary <= 280``, ``detail <= 2000``)."""
    clean_summary = summary.strip()
    if not clean_summary:
        raise ValueError("summary must not be empty")
    if len(clean_summary) > 280:
        raise ValueError("summary exceeds 280 characters; put longer context in detail")
    clean_detail = detail.strip()
    if len(clean_detail) > 2000:
        raise ValueError("detail exceeds 2000 characters")
    return QuickLearnEntry(
        summary=clean_summary,
        detail=clean_detail,
        kind=kind,
        scope=scope,
        trust=0.95,
    )
