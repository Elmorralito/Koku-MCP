"""The Me node: what the user says about themselves, in a sealed environment of its own (ADR-048).

"My refund limit" cannot be answered from a repository: it depends on who "my" is. The Me node
holds short facts the user states about themselves ("my merchant tier is Premium") so an agent can
resolve such words. It is opt-in and never mined from files or by a model.

It is a separate environment, so its file, its key and its life are separate: ``sealed``
sensitivity, domain ``me``, rooted in a folder under the engine's data directory. Nothing searches
it unless the caller asks for it by name (``sealed=me``); a pack from any other query only says
it exists (``withheld.sealed_not_searched``). No hook, session card, promotion or remote model ever
reads it, and ``wipe`` deletes the environment and its key.

Sensitivity handling: facts are user content and personal data. They are stored encrypted, returned
only to the caller that asked, and never logged. A credential-shaped text is refused.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from koku.mining.secrets import looks_like_secret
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
from koku.model.hashing import memo_key, normalize_text, sha256_hex
from koku.model.ids import asset_id, new_statement_id
from koku.model.records import Asset, Edge, EvidenceSpan, Provenance, Resolver, Statement
from koku.security.trust import AuthorKind, compute_trust
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo, EdgeRepo, StatementRepo

NAME = "me"
DOMAIN = "me"
LEVEL = Sensitivity.SEALED
URI = "me://profile"
RULE_VERSION = "me-profile@1"
ASSERTER = "E:me"
MAX_FACTS = 50
MAX_TEXT = 400


def root_in(data_dir: Path) -> Path:
    """The folder the Me environment is rooted in, under the engine's data directory."""
    return data_dir / "me"


def add_fact(env: EnvironmentFile, text: str, when: datetime) -> Statement | None:
    """Store one fact about the user. ``None`` when it is empty, too long or credential-shaped.

    The same text twice is one fact. At most :data:`MAX_FACTS` are kept; ``None`` beyond that.
    """
    clean = normalize_text(" ".join(text.split()))
    if not clean or len(clean) > MAX_TEXT or looks_like_secret(clean):
        return None
    current = facts(env)
    for existing in current:
        if normalize_text(existing.text) == clean:
            return existing
    if len(current) >= MAX_FACTS:
        return None
    asset = _asset(env, when)
    quote_hash = sha256_hex(clean)
    statement = Statement(
        id=new_statement_id(),
        type=StatementType.FACT,
        text=" ".join(text.split()),
        asserted_by=ASSERTER,
        certainty=Certainty.ASSERTED,
        evidence=(
            EvidenceSpan(
                role=EvidenceRole.VALUE,
                asset_id=asset.id,
                locator={"source": "me"},
                hash=quote_hash,
                text=" ".join(text.split()),
            ),
        ),
        domain=DOMAIN,
        sensitivity=LEVEL,
        provenance=Provenance(
            rule_version=RULE_VERSION,
            model_digest="t0",
            prompt_version="none",
            extracted_at=when,
            memo_key=memo_key(
                span_hash=quote_hash,
                rule_version=RULE_VERSION,
                model_digest="t0",
                prompt_version="none",
            ),
        ),
        trust=compute_trust(source_tier=1.0, author_kind=AuthorKind.HUMAN, verification=1.0),
        verified_at=when,
        verified_level=2,
    )
    StatementRepo(env).insert_statement(statement)
    EdgeRepo(env).add_edge(
        Edge(asset.id, statement.id, EdgeType.CONTAINS, provenance=RULE_VERSION, created_at=when)
    )
    return statement


def facts(env: EnvironmentFile) -> list[Statement]:
    """The active facts, oldest first."""
    asset = AssetRepo(env).find_asset_by_uri(URI)
    if asset is None:
        return []
    return [
        item
        for item in StatementRepo(env).statements_for_asset(asset.id)
        if item.status is StatementStatus.ACTIVE
    ]


def forget(env: EnvironmentFile, statement_id: str) -> bool:
    """Stop serving one fact: it is quarantined at trust 0. ``wipe`` deletes the file itself."""
    statement_repo = StatementRepo(env)
    if statement_id not in {item.id for item in facts(env)}:
        return False
    statement_repo.set_status(statement_id, StatementStatus.QUARANTINED)
    statement_repo.set_trust(statement_id, 0.0)
    return True


def _asset(env: EnvironmentFile, when: datetime) -> Asset:
    asset_repo = AssetRepo(env)
    known = asset_repo.find_asset_by_uri(URI)
    if known is not None:
        return known
    asset = Asset(
        id=asset_id(URI),
        uri=URI,
        kind=AssetKind.TRANSCRIPT,
        format=AssetFormat.UNSTRUCTURED,
        locale="en-US",
        resolver=Resolver(method="me", params={}, replayable=False),
        asset_hash=sha256_hex("profile"),
        domain=DOMAIN,
        sensitivity=LEVEL,
        last_seen_at=when,
    )
    asset_repo.upsert_asset(asset)
    return asset
