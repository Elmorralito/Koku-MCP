"""Pack a plan result for the caller.

The rendered text is the payload. It is not logged. ``ctx://map`` and pack metadata carry
no timestamps (docs/v1/10). Token estimates use ``len(text) / 3.5`` (docs/v1/04 §15).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from koku.model.records import EvidenceSpan, Statement
from koku.retrieval.sufficiency import Intent, Sufficiency

#: docs/v1/04 §15: stay at least 10 % under the budget so the token estimate can be wrong.
_MARGIN = 0.1
#: Ends the text of a statement cut to fit a budget; the pack warns about it (ADR-028).
TRUNCATED = " […]"
#: Smallest text worth delivering when a statement is cut to fit.
_MIN_CUT = 80


def estimate_tokens(text: str) -> int:
    """Character-based token estimate. Empty text is zero."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 3.5))


@dataclass(frozen=True, slots=True)
class PackNode:
    """One delivered statement. ``text`` is user content and is omitted from ``repr``."""

    id: str
    type: str
    text: str
    trust: float
    status: str
    evidence: tuple[str, ...]
    evidence_uri: str = ""
    #: The ``assess`` section a node belongs to (ADR-050); empty for other plans.
    facet: str = ""

    def to_dict(self) -> dict[str, object]:
        """JSON-ready view. Callers receive the text; they must not log it."""
        body: dict[str, object] = {
            "id": self.id,
            "type": self.type,
            "text": self.text,
            "trust": self.trust,
            "status": self.status,
            "evidence": list(self.evidence),
        }
        if self.evidence_uri:
            body["evidence_uri"] = self.evidence_uri
        if self.facet:
            body["facet"] = self.facet
        return body

    def __repr__(self) -> str:
        return f"PackNode(id={self.id!r}, type={self.type!r}, trust={self.trust:.2f})"


@dataclass(frozen=True, slots=True)
class Withheld:
    """Silences that did not fit, as counts (docs/v1/10 §1.3). Names are not listed."""

    other_domains: int = 0
    sealed_not_searched: tuple[str, ...] = ()
    uncompared: int = 0

    def to_dict(self) -> dict[str, object]:
        """JSON-ready view. ``sealed_not_searched`` is a list of domain names."""
        return {
            "other_domains": self.other_domains,
            "sealed_not_searched": list(self.sealed_not_searched),
            "uncompared": self.uncompared,
        }


@dataclass(frozen=True, slots=True)
class Pack:
    """A plan response: verdict, reasons, delivered nodes and what was held back."""

    plan: str
    plan_version: int
    result_type: str
    sufficiency: Sufficiency
    coverage: float
    mining_completeness: float
    nodes: tuple[PackNode, ...]
    warnings: tuple[str, ...] = ()
    absence: tuple[str, ...] = ()
    withheld: Withheld = field(default_factory=Withheld)
    unmined: tuple[str, ...] = ()
    next_steps: tuple[tuple[str, int], ...] = ()
    form: Mapping[str, object] | None = None
    #: ``compare`` only (ADR-050): one row per delivered statement, aligned on the metric.
    table: tuple[Mapping[str, object], ...] = ()

    @property
    def tokens(self) -> int:
        """Estimated tokens of the rendered pack."""
        return estimate_tokens(self.render())

    def to_dict(self) -> dict[str, object]:
        """JSON-ready view for IPC and MCP. Includes statement text; do not log it."""
        body: dict[str, object] = {
            "plan": self.plan,
            "plan_version": self.plan_version,
            "result_type": self.result_type,
            "verdict": self.sufficiency.verdict.value,
            "reasons": list(self.sufficiency.reasons),
            "coverage": self.coverage,
            "mining_completeness": self.mining_completeness,
            "nodes": [node.to_dict() for node in self.nodes],
            "warnings": list(self.warnings),
            "absence": list(self.absence),
            "withheld": self.withheld.to_dict(),
            "unmined": list(self.unmined),
            "next_steps": [{"step": step, "tokens": tokens} for step, tokens in self.next_steps],
            "tokens": self.tokens,
        }
        if self.form is not None:
            body["form"] = dict(self.form)
        if self.table:
            body["table"] = [dict(row) for row in self.table]
        return body

    def render(self) -> str:
        """Text rendering for the CLI. This string is user content."""
        lines = [
            f"plan: {self.plan} v{self.plan_version}",
            f"result: {self.result_type}",
            f"verdict: {self.sufficiency.verdict.value}",
            f"coverage: {self.coverage:.2f}",
            f"mining_completeness: {self.mining_completeness:.2f}",
            "reasons:",
        ]
        lines.extend(f"- {reason}" for reason in self.sufficiency.reasons)
        if self.warnings:
            lines.append("warnings:")
            lines.extend(f"- {item}" for item in self.warnings)
        if self.absence:
            lines.append("absence:")
            lines.extend(f"- {item}" for item in self.absence)
        if (
            self.withheld.uncompared
            or self.withheld.other_domains
            or self.withheld.sealed_not_searched
        ):
            sealed = ",".join(self.withheld.sealed_not_searched) or "none"
            lines.append(
                "withheld: "
                f"other_domains={self.withheld.other_domains} "
                f"uncompared={self.withheld.uncompared} "
                f"sealed={sealed}"
            )
        if self.unmined:
            lines.append("unmined:")
            lines.extend(f"- {item}" for item in self.unmined)
        if self.next_steps:
            lines.append("next:")
            lines.extend(f"- {step} (~{tokens} tokens)" for step, tokens in self.next_steps)
        for node in self.nodes:
            lines.append("")
            facet = f" facet={node.facet}" if node.facet else ""
            lines.append(
                f"[{node.id}] {node.type} trust={node.trust:.2f} status={node.status}{facet}"
            )
            lines.append(node.text)
            for quote in node.evidence:
                lines.append(f"evidence: {quote}")
        return "\n".join(lines) + "\n"

    def __repr__(self) -> str:
        return (
            f"Pack(plan={self.plan!r}, result_type={self.result_type!r}, "
            f"verdict={self.sufficiency.verdict.value!r}, nodes={len(self.nodes)})"
        )


def budget_limit(budget: int) -> int:
    """Largest estimate that still leaves a 10 % margin. Zero when ``budget`` is not positive."""
    if budget <= 0:
        return 0
    return max(0, math.floor(budget * (1 - _MARGIN)))


def node_block(statement: Statement) -> str:
    """The lines one node adds to :meth:`Pack.render`, including evidence quotes."""
    lines = [
        f"[{statement.id}] {statement.type.value} "
        f"trust={statement.trust:.2f} status={statement.status.value}",
        statement.text,
    ]
    lines.extend(f"evidence: {span.text}" for span in statement.evidence if span.text)
    lines.append(f"statement {statement.id}: source changed since mining")
    return "\n".join(lines)


def fit_statements(
    statements: Sequence[Statement],
    *,
    budget: int,
    max_nodes: int,
) -> tuple[tuple[Statement, ...], tuple[Statement, ...]]:
    """Take a prefix whose rendered nodes stay inside the margin and ``max_nodes``.

    Cost includes the statement text, its evidence quotes and one warning line. The first
    statement is included only when it fits. A zero budget delivers nothing.
    """
    limit = budget_limit(budget)
    included: list[Statement] = []
    used = 96
    for statement in statements:
        cost = estimate_tokens(node_block(statement)) + 2
        if len(included) >= max_nodes or used + cost > limit:
            break
        included.append(statement)
        used += cost
    rest = tuple(statements[len(included) :])
    return tuple(included), rest


def select_for_budget(
    statements: Sequence[Statement],
    *,
    budget: int,
    max_nodes: int,
    build: Callable[[Sequence[Statement], Sequence[Statement]], Pack],
) -> Pack:
    """Fit ``statements``, then drop tail nodes until the rendered pack is inside the margin.

    The header is always returned. A budget smaller than the header yields no nodes.
    """
    included, excluded = fit_statements(statements, budget=budget, max_nodes=max_nodes)
    pack = build(included, excluded)
    limit = budget_limit(budget)
    while included and pack.tokens > limit:
        excluded = (included[-1], *excluded)
        included = included[:-1]
        pack = build(included, excluded)
    if not included and statements and max_nodes > 0:
        cut = _cut_to_fit(statements, limit, build)
        if cut is not None:
            return cut
    return pack


def cut_statement(statement: Statement, chars: int) -> Statement:
    """``statement`` with its text and evidence quotes cut to ``chars`` characters each.

    The copy is for delivery only: it is never stored, and ``statement_hash`` stays that of the
    full text. The cut text ends with :data:`TRUNCATED`.
    """

    def short(text: str) -> str:
        return text if len(text) <= chars else text[:chars].rstrip() + TRUNCATED

    spans: tuple[EvidenceSpan, ...] = tuple(
        replace(span, text=short(span.text)) if span.text else span for span in statement.evidence
    )
    return replace(statement, text=short(statement.text), evidence=spans)


def _cut_to_fit(
    statements: Sequence[Statement],
    limit: int,
    build: Callable[[Sequence[Statement], Sequence[Statement]], Pack],
) -> Pack | None:
    """The pack with the first statement cut to fit, or ``None`` when no cut fits (ADR-028).

    A statement longer than the whole budget used to leave an empty pack, however well it
    matched. A cut one costs a warning, and the caller can fetch the full text with ``ctx_get``.
    """
    first, rest = statements[0], tuple(statements[1:])
    chars = max(len(first.text), *(len(s.text or "") for s in first.evidence), _MIN_CUT)
    while chars > _MIN_CUT:
        chars = max(_MIN_CUT, int(chars * 0.75))
        pack = build((cut_statement(first, chars),), rest)
        if pack.tokens <= limit:
            return pack
        if chars == _MIN_CUT:
            break
    return None


def score_dropoff(included: Sequence[Statement], excluded: Sequence[Statement]) -> float:
    """Relevance of the last included node divided by the first excluded node."""
    if not included or not excluded:
        return 0.0
    nxt = excluded[0].trust
    if nxt == 0:
        return 99.0 if included[-1].trust > 0 else 0.0
    return included[-1].trust / nxt


def next_steps(intent: Intent, sufficiency: Sufficiency) -> tuple[tuple[str, int], ...]:
    """One suggested action with a token estimate when the verdict is not sufficient."""
    if sufficiency.verdict.value == "SUFFICIENT":
        return ()
    text = " ".join(sufficiency.reasons)
    if intent is Intent.MODIFY and "conflict" in text:
        return (("resolve open conflicts before editing", 200),)
    if "stale" in text:
        return (("recheck stale rules", 200),)
    if "coverage" in text or "no concept" in text or "nothing" in text:
        return (("mine or confirm the missing statements", 400),)
    return (("narrow the query or raise the token budget", 100),)
