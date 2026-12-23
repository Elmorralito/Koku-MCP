"""Enumerations from ``docs/v1/03-data-model.md``.

Values are the exact strings stored in DuckDB and exchanged over MCP; never rename without a
migration and an ADR.
"""

from __future__ import annotations

from enum import IntEnum, StrEnum


class AssetKind(StrEnum):
    """§2: chooses the parser."""

    CODE = "code"
    DOC = "doc"
    CONFIG = "config"
    SCHEMA = "schema"
    TRANSCRIPT = "transcript"
    TICKET = "ticket"
    THREAD = "thread"
    MESSAGE = "message"
    MEDIA = "media"
    LOG = "log"


class AssetFormat(StrEnum):
    """§2: chooses the resolver and the evidence form."""

    STRUCTURED = "structured"
    SEMI = "semi"
    UNSTRUCTURED = "unstructured"
    BINARY = "binary"


class Sensitivity(StrEnum):
    """§2: hard filter and tier routing. Ordered from least to most sensitive."""

    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    PERSONAL = "personal"
    SEALED = "sealed"

    @property
    def rank(self) -> int:
        """Position in the ordering, for "store on the more sensitive side" rules (§6)."""
        return _SENSITIVITY_ORDER.index(self)


_SENSITIVITY_ORDER: tuple[Sensitivity, ...] = (
    Sensitivity.PUBLIC,
    Sensitivity.INTERNAL,
    Sensitivity.CONFIDENTIAL,
    Sensitivity.PERSONAL,
    Sensitivity.SEALED,
)


class StatementType(StrEnum):
    """§5: authority, plan selection and thresholds depend on it."""

    # Core
    RULE = "rule"
    DECISION = "decision"
    DEFINITION = "definition"
    CONSTRAINT = "constraint"
    FACT = "fact"
    # Recorded knowledge: why a thing is the way it is, distilled from a conversation or a
    # design note and stored by `ctx_record(kind="insight")` (ADR-027). Informational only.
    INSIGHT = "insight"
    # Added for non-code environments
    CLAIM = "claim"
    ESTIMATE = "estimate"
    ASSESSMENT = "assessment"
    RECOMMENDATION = "recommendation"
    REQUIREMENT = "requirement"
    FINDING = "finding"
    OPEN_QUESTION = "open_question"
    EVENT = "event"
    TRANSACTION = "transaction"


#: §9: statement types available with no extension groups enabled (the Phase 1 gate config).
PHASE1_STATEMENT_TYPES: frozenset[StatementType] = frozenset(
    {
        StatementType.RULE,
        StatementType.DECISION,
        StatementType.DEFINITION,
        StatementType.CONSTRAINT,
        StatementType.FACT,
        StatementType.INSIGHT,
        StatementType.EVENT,
    }
)


class Certainty(StrEnum):
    """§3: stops hedges and examples from becoming rules."""

    ASSERTED = "asserted"
    HEDGED = "hedged"
    UNVERIFIED = "unverified"
    EXAMPLE = "example"
    SCENARIO = "scenario"


class StatementStatus(StrEnum):
    """§5.1: filtering and silence accounting."""

    ACTIVE = "active"
    STALE = "stale"
    CONTRADICTED = "contradicted"
    INCONSISTENT = "inconsistent"
    DISPUTED = "disputed"
    HISTORICAL = "historical"
    QUARANTINED = "quarantined"
    SUPERSEDED = "superseded"
    UNREACHABLE = "unreachable"


class EvidenceRole(StrEnum):
    """Glossary (docs/v1/00 §4): role of a located, hashed fragment of an asset."""

    VALUE = "value"
    COLUMN_HEADER = "column_header"
    ROW_LABEL = "row_label"
    DEFINITION = "definition"
    SCOPE = "scope"


class EdgeLayer(IntEnum):
    """§6: construction layer; layers 1-3 are free and the only ones built in Phase 1."""

    STRUCTURE = 1
    HUBS = 2
    FIELD_MATCHING = 3
    DERIVATION = 4
    CONTEXT = 5


class EdgeType(StrEnum):
    """§6 edge types. ``similar_to`` is deliberately absent and must never be added."""

    # Layer 1: structure
    CONTAINS = "contains"
    NEXT = "next"
    LINKS_TO = "links_to"
    IMPORTS = "imports"
    DUPLICATE_OF = "duplicate_of"
    RENDERED_FROM = "rendered_from"
    TRANSLATION_OF = "translation_of"
    COPIES_FROM = "copies_from"
    # Layer 2: hubs
    ABOUT = "about"
    MENTIONS = "mentions"
    ASSERTED_BY = "asserted_by"
    # Layer 3: field matching
    CORROBORATES = "corroborates"
    CONFLICTS_WITH = "conflicts_with"
    SUPERSEDES = "supersedes"
    DISPUTED_BY = "disputed_by"
    # Layer 4: derivation
    DERIVED_FROM = "derived_from"
    CONDITIONED_ON = "conditioned_on"
    ASSUMES = "assumes"
    CITES = "cites"
    # Layer 5: context
    IMPLEMENTED_IN = "implemented_in"
    REQUIREMENT_OF = "requirement_of"
    ADDRESSED_TO = "addressed_to"
    OWNS = "owns"

    @property
    def layer(self) -> EdgeLayer:
        """Construction layer of this edge type (§6)."""
        return _EDGE_LAYERS[self]


_EDGE_LAYERS: dict[EdgeType, EdgeLayer] = {
    EdgeType.CONTAINS: EdgeLayer.STRUCTURE,
    EdgeType.NEXT: EdgeLayer.STRUCTURE,
    EdgeType.LINKS_TO: EdgeLayer.STRUCTURE,
    EdgeType.IMPORTS: EdgeLayer.STRUCTURE,
    EdgeType.DUPLICATE_OF: EdgeLayer.STRUCTURE,
    EdgeType.RENDERED_FROM: EdgeLayer.STRUCTURE,
    EdgeType.TRANSLATION_OF: EdgeLayer.STRUCTURE,
    EdgeType.COPIES_FROM: EdgeLayer.STRUCTURE,
    EdgeType.ABOUT: EdgeLayer.HUBS,
    EdgeType.MENTIONS: EdgeLayer.HUBS,
    EdgeType.ASSERTED_BY: EdgeLayer.HUBS,
    EdgeType.CORROBORATES: EdgeLayer.FIELD_MATCHING,
    EdgeType.CONFLICTS_WITH: EdgeLayer.FIELD_MATCHING,
    EdgeType.SUPERSEDES: EdgeLayer.FIELD_MATCHING,
    EdgeType.DISPUTED_BY: EdgeLayer.FIELD_MATCHING,
    EdgeType.DERIVED_FROM: EdgeLayer.DERIVATION,
    EdgeType.CONDITIONED_ON: EdgeLayer.DERIVATION,
    EdgeType.ASSUMES: EdgeLayer.DERIVATION,
    EdgeType.CITES: EdgeLayer.DERIVATION,
    EdgeType.IMPLEMENTED_IN: EdgeLayer.CONTEXT,
    EdgeType.REQUIREMENT_OF: EdgeLayer.CONTEXT,
    EdgeType.ADDRESSED_TO: EdgeLayer.CONTEXT,
    EdgeType.OWNS: EdgeLayer.CONTEXT,
}

#: §9: the core-only edge set an environment uses with no extension groups enabled.
PHASE1_EDGE_TYPES: frozenset[EdgeType] = frozenset(
    {
        EdgeType.CONTAINS,
        EdgeType.ABOUT,
        EdgeType.ASSERTED_BY,
        EdgeType.SUPERSEDES,
        EdgeType.CORROBORATES,
        EdgeType.CONFLICTS_WITH,
        EdgeType.LINKS_TO,
        EdgeType.DUPLICATE_OF,
        EdgeType.TRANSLATION_OF,
        EdgeType.RENDERED_FROM,
    }
)
