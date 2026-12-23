"""Shared construction of one evidence-backed T0 statement.

Sensitivity handling: ``text`` and evidence quotes are user content. They are stored on the
returned record and are not logged.
"""

from __future__ import annotations

from datetime import UTC, datetime

from koku.mining.errors import MiningError
from koku.model.enums import (
    AssetFormat,
    AssetKind,
    Certainty,
    EvidenceRole,
    Sensitivity,
    StatementType,
)
from koku.model.hashing import memo_key, normalize_text, sha256_hex
from koku.model.ids import asset_id, new_statement_id
from koku.model.records import Asset, EvidenceSpan, Provenance, Resolver, Statement
from koku.security.trust import AuthorKind, compute_trust

MODEL_DIGEST = "t0"
PROMPT_VERSION = "none"
MAX_BYTES = 5 * 1024 * 1024


def mined_statement(
    *,
    asset: Asset,
    type_: StatementType,
    text: str,
    evidence: tuple[EvidenceSpan, ...],
    rule_version: str,
    when: datetime,
    source_tier: float = 1.0,
    asserted_by: str | None = None,
    certainty: Certainty = Certainty.ASSERTED,
    asserter_tier: float | None = None,
) -> Statement:
    """One active statement with ADR-008 trust for a human T0 source.

    ``verified_level`` 2: the evidence hash was checked against the span we just read.
    ``asserted_by`` names another origin than the document, with its ``certainty`` and
    ``asserter_tier`` (ADR-030).
    """
    span_hash = evidence[0].hash
    trust = compute_trust(
        source_tier=source_tier,
        asserter_tier=asserter_tier,
        author_kind=AuthorKind.HUMAN,
        verification=1.0,
    )
    return Statement(
        id=new_statement_id(),
        type=type_,
        text=normalize_text(text),
        asserted_by=asserted_by or f"E:{asset.id}",
        certainty=certainty,
        evidence=evidence,
        domain=asset.domain,
        sensitivity=asset.sensitivity,
        provenance=Provenance(
            rule_version=rule_version,
            model_digest=MODEL_DIGEST,
            prompt_version=PROMPT_VERSION,
            extracted_at=when,
            memo_key=memo_key(
                span_hash=span_hash,
                rule_version=rule_version,
                model_digest=MODEL_DIGEST,
                prompt_version=PROMPT_VERSION,
            ),
        ),
        trust=trust,
        verified_at=when,
        verified_level=2,
    )


def prepare_asset(
    text: str,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str,
    kind: AssetKind,
    method: str,
    rule_version: str,
    extracted_at: datetime | None,
    params: dict[str, object] | None = None,
) -> tuple[Asset, datetime]:
    """Build the asset row for a T0 parse. ``text`` is hashed and not logged."""
    if not uri.strip() or not domain.strip():
        raise MiningError("CTX-MIN-041", "uri and domain are required")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise MiningError("CTX-MIN-042", f"asset exceeds {MAX_BYTES} bytes")
    when = extracted_at if extracted_at is not None else datetime.now(tz=UTC)
    if when.tzinfo is None:
        raise MiningError("CTX-MIN-041", "extracted_at must be timezone-aware")
    stored = dict(params or {})
    stored.setdefault("parser", rule_version)
    asset = Asset(
        id=asset_id(uri),
        uri=uri,
        kind=kind,
        format=AssetFormat.STRUCTURED if kind is not AssetKind.DOC else AssetFormat.SEMI,
        locale=locale,
        resolver=Resolver(method=method, params=stored),
        asset_hash=sha256_hex(text),
        domain=domain,
        sensitivity=sensitivity,
        last_seen_at=when,
    )
    return asset, when


def value_span(
    *,
    asset: Asset,
    role: EvidenceRole,
    text: str,
    locator: dict[str, object],
) -> EvidenceSpan:
    """A located quote. ``text`` is user content and is not logged."""
    return EvidenceSpan(
        role=role,
        asset_id=asset.id,
        locator=locator,
        hash=sha256_hex(text),
        text=text,
    )
