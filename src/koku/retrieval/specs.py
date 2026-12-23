"""Declarative plan parameters from ``plans/<name>.yaml`` (docs/v1/04 §12, docs/v1/18).

The YAML files decide versions, edge and type sets, depth, status filter, trust floor, budget
and node cap. The plan steps themselves are Python in :mod:`koku.retrieval.plans`
(ADR-013). Sufficiency thresholds stay owned by ADR-009: a file whose numbers disagree with
:mod:`koku.retrieval.sufficiency` is rejected at load time.

Files are read from the repository's ``plans/`` directory in a checkout and from the copy
packaged inside the wheel (``koku/plans``) otherwise. Plan files carry no user content.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

import yaml

from koku.model.enums import EdgeType, StatementStatus, StatementType
from koku.retrieval.sufficiency import Intent, thresholds

PLANS = ("define", "why", "modify", "compare", "assess")


class PlanSpecError(Exception):
    """A plan file is missing or malformed. ``code`` is the only message."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class PlanSpec:
    """One plan's parameters."""

    name: str
    version: int
    edges: tuple[EdgeType, ...]
    types: tuple[StatementType, ...]
    depth: int
    statuses: frozenset[StatementStatus]
    min_trust: float
    cited_min_trust: float
    budget: int
    max_nodes: int
    dedup: bool
    #: ``assess`` only (ADR-050): facet name, then the statement types that belong to it.
    facets: tuple[tuple[str, tuple[StatementType, ...]], ...] = ()


@functools.cache
def load_spec(name: str) -> PlanSpec:
    """Parse and validate ``plans/<name>.yaml``. Cached for the life of the process."""
    if name not in PLANS:
        raise PlanSpecError("CTX-QRY-002")
    source = _source(name)
    if source is None:
        raise PlanSpecError("CTX-PLN-001")
    try:
        raw: object = yaml.safe_load(source.read_text(encoding="utf-8"))
        return _parse(name, raw)
    except (yaml.YAMLError, KeyError, TypeError, ValueError):
        raise PlanSpecError("CTX-PLN-001") from None


def _parse(name: str, raw: object) -> PlanSpec:
    if not isinstance(raw, dict) or raw.get("plan") != name:
        raise ValueError(name)
    expand = raw["expand"]
    filters = raw.get("filter", {})
    pack = raw.get("pack", {})
    sufficiency = raw["sufficiency"]
    coverage, mining = thresholds(Intent(name))
    if (
        float(sufficiency["coverage"]) != coverage
        or float(sufficiency["mining_completeness"]) != mining
    ):
        raise ValueError(name)
    return PlanSpec(
        name=name,
        version=int(raw["version"]),
        edges=tuple(EdgeType(item) for item in expand["edges"]),
        types=tuple(StatementType(item) for item in expand["types"]),
        depth=int(expand["depth"]),
        statuses=frozenset(StatementStatus(item) for item in filters.get("status", ["active"])),
        min_trust=float(filters.get("min_trust", 0.0)),
        cited_min_trust=float(filters.get("cited_min_trust", filters.get("min_trust", 0.0))),
        budget=int(raw["budget"]),
        max_nodes=int(pack["max_nodes"]),
        dedup=bool(pack.get("dedup", True)),
        facets=tuple(
            (str(facet), tuple(StatementType(item) for item in types))
            for facet, types in dict(raw.get("facets", {})).items()
        ),
    )


def _source(name: str) -> Path | Traversable | None:
    packaged = resources.files("koku") / "plans" / f"{name}.yaml"
    if packaged.is_file():
        return packaged
    checkout = Path(__file__).resolve().parents[3] / "plans" / f"{name}.yaml"
    return checkout if checkout.is_file() else None
