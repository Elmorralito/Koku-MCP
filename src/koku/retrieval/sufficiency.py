"""The one sufficiency calculation (ADR-009).

Inputs are ratios and counts. This module never sees statement text, and it logs nothing.
Mining completeness comes from the shallow file scan; ``stale_on_rules`` counts rules and
constraints that are stale or whose source changed since mining (freshness check).
Compare and assess (ADR-050) use the define bar: every entity or facet asked about must be
covered, and half of what the shallow scan found must be mined.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Intent(StrEnum):
    """Plans with a sufficiency verdict. ``check`` is a freshness action and has none."""

    DEFINE = "define"
    WHY = "why"
    MODIFY = "modify"
    COMPARE = "compare"
    ASSESS = "assess"


class Verdict(StrEnum):
    """ADR-009 verdict. Never returned as a bare number."""

    SUFFICIENT = "SUFFICIENT"
    LIKELY_SUFFICIENT = "LIKELY_SUFFICIENT"
    INSUFFICIENT = "INSUFFICIENT"


_THRESHOLDS: dict[Intent, tuple[float, float]] = {
    Intent.DEFINE: (1.0, 0.5),
    Intent.WHY: (0.8, 0.8),
    Intent.MODIFY: (1.0, 1.0),
    Intent.COMPARE: (1.0, 0.5),
    Intent.ASSESS: (1.0, 0.5),
}


def thresholds(intent: Intent) -> tuple[float, float]:
    """``(coverage, mining_completeness)`` required for ``intent`` (ADR-009)."""
    return _THRESHOLDS[intent]


@dataclass(frozen=True, slots=True)
class Sufficiency:
    """A verdict and the reasons that produced it."""

    verdict: Verdict
    reasons: tuple[str, ...]


def compute_sufficiency(
    *,
    intent: Intent,
    coverage: float,
    mining_completeness: float,
    open_conflicts: int = 0,
    stale_on_rules: int = 0,
    needs_evidence: bool = False,
    min_trust_delivered: float = 0.0,
    score_dropoff: float = 0.0,
) -> Sufficiency:
    """ADR-009, in the order written there.

    ``coverage`` is delivered ÷ active canonical statements of the plan's types.
    ``score_dropoff`` is the relevance of the last included node divided by the first
    excluded node; pass 0 when nothing was excluded.
    """
    coverage_req, mining_req = _THRESHOLDS[intent]
    reasons: list[str] = []
    insufficient = False
    if coverage < coverage_req:
        insufficient = True
        reasons.append(f"coverage {coverage:.2f} is below {coverage_req:.2f}")
    if mining_completeness < mining_req:
        insufficient = True
        reasons.append(f"mining completeness {mining_completeness:.2f} is below {mining_req:.2f}")
    if intent is Intent.MODIFY and open_conflicts > 0:
        insufficient = True
        reasons.append(f"open conflicts: {open_conflicts}")
    if intent is Intent.MODIFY and stale_on_rules > 0:
        insufficient = True
        reasons.append(f"stale rules or constraints: {stale_on_rules}")
    if intent is Intent.MODIFY and needs_evidence:
        insufficient = True
        reasons.append("a key statement needs evidence")
    if (
        not insufficient
        and coverage == 1.0
        and mining_completeness == 1.0
        and min_trust_delivered >= 0.7
    ):
        reasons.append("coverage, mining completeness and trust meet the sufficient bar")
        return Sufficiency(Verdict.SUFFICIENT, tuple(reasons))
    if not insufficient and score_dropoff > 2.0:
        reasons.append(f"relevance drops off by {score_dropoff:.2f}")
        return Sufficiency(Verdict.LIKELY_SUFFICIENT, tuple(reasons))
    if not insufficient:
        reasons.append("flat relevance: more may exist")
    return Sufficiency(Verdict.INSUFFICIENT, tuple(reasons))
