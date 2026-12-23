"""Model: core dataclasses for Asset, Statement, Concept, Edge and their enumerations.

Scope is the minimum core of ADR-010 and ``docs/v1/03-data-model.md`` §2-§3, §6, §9. Extension
groups 1-5 are not represented here yet; adding a core field requires an ADR and a failing
stress case (docs/v1/25).
"""

from koku.model.enums import (
    PHASE1_EDGE_TYPES,
    PHASE1_STATEMENT_TYPES,
    AssetFormat,
    AssetKind,
    Certainty,
    EdgeLayer,
    EdgeType,
    EvidenceRole,
    Sensitivity,
    StatementStatus,
    StatementType,
)
from koku.model.hashing import (
    memo_key,
    normalize_text,
    sha256_hex,
    statement_hash,
)
from koku.model.ids import asset_id, concept_id, looks_like_hash, new_statement_id
from koku.model.records import (
    Asset,
    Concept,
    Edge,
    EvidenceSpan,
    ModelInvariantError,
    Provenance,
    Resolver,
    Statement,
)

__all__ = [
    "PHASE1_EDGE_TYPES",
    "PHASE1_STATEMENT_TYPES",
    "Asset",
    "AssetFormat",
    "AssetKind",
    "Certainty",
    "Concept",
    "Edge",
    "EdgeLayer",
    "EdgeType",
    "EvidenceRole",
    "EvidenceSpan",
    "ModelInvariantError",
    "Provenance",
    "Resolver",
    "Sensitivity",
    "Statement",
    "StatementStatus",
    "StatementType",
    "asset_id",
    "concept_id",
    "looks_like_hash",
    "memo_key",
    "new_statement_id",
    "normalize_text",
    "sha256_hex",
    "statement_hash",
]
