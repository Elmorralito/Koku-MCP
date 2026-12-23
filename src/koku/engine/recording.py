"""``ctx_record``: the checks and statements an agent's record becomes (ADR-008).

The text and quote an agent sends are user content. They are checked in memory and stored in
the encrypted file; rejection reasons name checks, never content.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from koku.mining.documents import DOCUMENT_SUFFIXES, convert_document
from koku.mining.errors import MiningError
from koku.mining.facts import MAX_BYTES
from koku.model.enums import Certainty, EvidenceRole, Sensitivity, StatementType
from koku.model.hashing import memo_key, sha256_hex
from koku.model.ids import new_statement_id
from koku.model.records import Asset, EvidenceSpan, Provenance, Statement
from koku.security.trust import AuthorKind, compute_trust
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import StatementRepo

RECORD_RULE = "record@2"
#: ADR-008: what an agent records is AI output, asserted by the agent, not by the asset.
RECORD_ASSERTER = "E:agent"
#: Formats whose bytes are not the text a quote is copied from; their mined spans are used.
BINARY_ASSETS = frozenset({".xlsx"})


def rejected(reason: str) -> dict[str, object]:
    """docs/v1/23 ``CTX-REC-030``: nothing is stored. ``reason`` names the check, not content."""
    return {"result_type": "rejected", "code": "CTX-REC-030", "reason": reason}


def quotable_text(env: EnvironmentFile, asset: Asset) -> str | None:
    """The text a recorded quote must occur in, or ``None`` when there is none to check.

    A local text file is read as it is now, since that is what the agent saw. A binary asset,
    or a file that can no longer be read, falls back to the text of its mined evidence spans.
    The result is user content and is not logged.
    """
    path = Path(asset.uri)
    if path.is_absolute() and path.suffix.casefold() not in BINARY_ASSETS:
        text = file_text(path)
        if text is not None:
            return text
    spans = [
        span.text
        for statement in StatementRepo(env).statements_for_asset(asset.id)
        for span in statement.evidence
        if span.asset_id == asset.id and span.text
    ]
    return "\n".join(spans) if spans else None


def file_text(path: Path) -> str | None:
    """A readable UTF-8 file within the size cap, else ``None``."""
    if path.suffix.casefold() in DOCUMENT_SUFFIXES:
        try:
            return convert_document(path)
        except MiningError:
            return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if len(raw) > MAX_BYTES:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeError:
        return None


def recorded(
    asset_id: str,
    domain: str,
    sensitivity: Sensitivity,
    text: str,
    quote: str,
    *,
    kind: StatementType = StatementType.FACT,
) -> Statement:
    """The ``fact`` or ``insight`` an agent's record becomes: asserted by the agent, one span."""
    when = datetime.now(tz=UTC)
    span_hash = sha256_hex(quote)
    return Statement(
        id=new_statement_id(),
        type=kind,
        text=text,
        asserted_by=RECORD_ASSERTER,
        certainty=Certainty.ASSERTED,
        evidence=(
            EvidenceSpan(
                role=EvidenceRole.VALUE,
                asset_id=asset_id,
                locator={"source": "record"},
                hash=span_hash,
                text=quote,
            ),
        ),
        domain=domain,
        sensitivity=sensitivity,
        provenance=Provenance(
            rule_version=RECORD_RULE,
            model_digest="t0",
            prompt_version="none",
            extracted_at=when,
            memo_key=memo_key(
                span_hash=span_hash,
                rule_version=RECORD_RULE,
                model_digest="t0",
                prompt_version="none",
            ),
        ),
        trust=compute_trust(source_tier=1.0, author_kind=AuthorKind.AI_DRAFT, verification=1.0),
        verified_at=when,
        verified_level=2,
    )
