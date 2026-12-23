"""Core node and edge records (ADR-010; ``docs/v1/03-data-model.md`` §2, §3, §6).

These are plain frozen dataclasses: the storage layer serializes them, the retrieval layer
reads them, nothing else is attached. Invariants that the engine enforces (no foreign keys
in DuckDB, §7) are checked in ``__post_init__`` so that a bad record never reaches a file.

Sensitivity handling: records carry user content in ``text`` / ``evidence[].text``; they are
never logged by ``repr`` (see ``Statement.__repr__``) and never leave the process unencrypted.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

from koku.model.enums import (
    AssetFormat,
    AssetKind,
    Certainty,
    EdgeType,
    EvidenceRole,
    Sensitivity,
    StatementStatus,
    StatementType,
)
from koku.model.hashing import statement_hash as _statement_hash
from koku.model.ids import looks_like_hash

Locator = Mapping[str, object]


class ModelInvariantError(ValueError):
    """A record violates a core invariant (e.g. a statement without evidence)."""


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _require_aware(name: str, value: datetime | None) -> None:
    if value is not None and value.tzinfo is None:
        msg = f"{name} must be timezone-aware (stored in UTC, §12)"
        raise ModelInvariantError(msg)


@dataclass(frozen=True, slots=True)
class Resolver:
    """§2: a replayable, machine-executable way to re-locate an asset and its spans."""

    method: str
    params: Locator = field(default_factory=dict)
    change_signal: str | None = None
    replayable: bool = True
    volatility: str = "low"


@dataclass(frozen=True, slots=True)
class Asset:
    """§2 core asset fields. ``origin`` (ext. 5) is not part of the core record."""

    id: str
    uri: str
    kind: AssetKind
    format: AssetFormat
    locale: str
    resolver: Resolver
    asset_hash: str
    domain: str
    sensitivity: Sensitivity
    last_seen_at: datetime = field(default_factory=_utcnow)

    def __post_init__(self) -> None:
        if not self.id:
            raise ModelInvariantError("asset id is required")
        if not self.uri:
            raise ModelInvariantError("asset uri is required")
        if not self.domain:
            raise ModelInvariantError("asset domain is required")
        _require_aware("last_seen_at", self.last_seen_at)


@dataclass(frozen=True, slots=True)
class EvidenceSpan:
    """§3 ``evidence[]`` element: a located, hashed fragment of an asset with a role."""

    role: EvidenceRole
    asset_id: str
    locator: Locator
    hash: str
    text: str | None = None

    def __post_init__(self) -> None:
        if not self.asset_id:
            raise ModelInvariantError("evidence span needs an asset_id")
        if not self.hash:
            raise ModelInvariantError("evidence span needs a hash")
        if not self.locator:
            raise ModelInvariantError("evidence span needs a locator")


@dataclass(frozen=True, slots=True)
class Provenance:
    """§3 bookkeeping record: how the statement was produced (reproducibility, cache)."""

    rule_version: str
    model_digest: str
    prompt_version: str
    extracted_at: datetime
    memo_key: str

    def __post_init__(self) -> None:
        _require_aware("extracted_at", self.extracted_at)


@dataclass(frozen=True, slots=True)
class Statement:
    """§3 core statement (15 fields + provenance). No extension-group fields."""

    id: str
    type: StatementType
    text: str
    asserted_by: str
    certainty: Certainty
    evidence: tuple[EvidenceSpan, ...]
    domain: str
    sensitivity: Sensitivity
    provenance: Provenance
    status: StatementStatus = StatementStatus.ACTIVE
    trust: float = 0.0
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    verified_at: datetime | None = None
    verified_level: int = 0
    statement_hash: str = ""

    def __post_init__(self) -> None:
        self._check_required()
        self._check_ranges()
        if not self.statement_hash:
            object.__setattr__(self, "statement_hash", self.compute_hash())
        elif looks_like_hash(self.statement_hash) is False:
            raise ModelInvariantError("statement_hash must be a SHA-256 hex digest")

    def _check_required(self) -> None:
        if not self.id:
            raise ModelInvariantError("statement id is required")
        if looks_like_hash(self.id):
            raise ModelInvariantError("statement id must be stable and never a hash (§3)")
        if not self.evidence:
            # Core guarantee (docs/v1/00 §6): no statement without evidence.
            raise ModelInvariantError("no statement without evidence")
        if not self.text.strip():
            raise ModelInvariantError("statement text is required")
        if not self.asserted_by.strip():
            raise ModelInvariantError("asserted_by is required (trust input, §3)")
        if not self.domain:
            raise ModelInvariantError("statement domain is required")

    def _check_ranges(self) -> None:
        if not 0.0 <= self.trust <= 1.0:
            raise ModelInvariantError("trust must be within [0, 1] (ADR-008)")
        if not 0 <= self.verified_level <= 4:
            raise ModelInvariantError("verified_level must be within 0..4")
        for name in ("valid_from", "valid_to", "verified_at"):
            _require_aware(name, getattr(self, name))
        if self.valid_from and self.valid_to and self.valid_to < self.valid_from:
            raise ModelInvariantError("valid_to precedes valid_from")

    def compute_hash(self) -> str:
        """Recompute ``statement_hash`` from the identity fields (§3)."""
        return _statement_hash(
            type_=self.type.value,
            text=self.text,
            asserted_by=self.asserted_by,
            certainty=self.certainty.value,
        )

    def __repr__(self) -> str:
        # Never expose statement text in logs or tracebacks (docs/v1/04 §8).
        return (
            f"Statement(id={self.id!r}, type={self.type.value!r}, status={self.status.value!r}, "
            f"trust={self.trust:.2f}, evidence={len(self.evidence)}, domain={self.domain!r})"
        )


@dataclass(frozen=True, slots=True)
class Concept:
    """§1-§2 hub node for a business term with aliases per language."""

    id: str
    name: str
    aliases: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    is_root: bool = False
    #: Extension group 3 (ADR-049): the concept this one is one meaning of; ``None`` for a hub.
    sense_of: str | None = None

    def __post_init__(self) -> None:
        if not self.id or not self.name.strip():
            raise ModelInvariantError("concept id and name are required")
        if self.sense_of is not None and (self.sense_of == self.id or self.is_root):
            raise ModelInvariantError("a sense belongs to another concept and is never a root")


@dataclass(frozen=True, slots=True)
class Edge:
    """§6-§7 typed edge. Primary key is ``(src_id, dst_id, edge_type)``."""

    src_id: str
    dst_id: str
    edge_type: EdgeType
    weight: float = 1.0
    provenance: str = ""
    locator: Locator | None = None
    created_at: datetime = field(default_factory=_utcnow)

    def __post_init__(self) -> None:
        if not self.src_id or not self.dst_id:
            raise ModelInvariantError("edge endpoints are required")
        if self.src_id == self.dst_id:
            raise ModelInvariantError("self-loops are not allowed")
        if not 0.0 <= self.weight <= 1.0:
            raise ModelInvariantError("edge weight must be within [0, 1]")
        _require_aware("created_at", self.created_at)
