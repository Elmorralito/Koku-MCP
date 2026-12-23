"""The one trust calculation (ADR-008).

Inputs are tiers and factors, never statement text. The result is a float in ``[0, 1]``.
Nothing is logged.
"""

from __future__ import annotations

import math
from collections.abc import Collection
from enum import StrEnum
from typing import TYPE_CHECKING

from koku.model.enums import Certainty, StatementStatus
from koku.model.hashing import normalize_text
from koku.storage.repos import AssetRepo, EdgeRepo, SearchRepo, StatementRepo

if TYPE_CHECKING:  # storage imports security.keys; a runtime import here would be circular
    from koku.storage.environment import EnvironmentFile

_TIERS: tuple[float, ...] = (1.0, 0.6, 0.2)
_VERIFICATION: tuple[float, ...] = (1.0, 0.7, 0.5, 0.0)
_ZERO_STATUSES: frozenset[StatementStatus] = frozenset(
    {
        StatementStatus.QUARANTINED,
        StatementStatus.CONTRADICTED,
        StatementStatus.INCONSISTENT,
    }
)


class AuthorKind(StrEnum):
    """ADR-008 author-kind factor. ``ai_draft`` is extension-group 5 metadata, not a core field."""

    HUMAN = "human"
    AI_REVIEWED = "ai_reviewed"
    AI_DRAFT = "ai_draft"


_AUTHOR_FACTOR: dict[AuthorKind, float] = {
    AuthorKind.HUMAN: 1.0,
    AuthorKind.AI_REVIEWED: 0.9,
    AuthorKind.AI_DRAFT: 0.5,
}


class TrustInputError(ValueError):
    """A trust input is outside the set ADR-008 defines."""


def _one_of(name: str, value: float, allowed: tuple[float, ...]) -> float:
    for candidate in allowed:
        if math.isclose(value, candidate):
            return candidate
    allowed_text = ", ".join(str(item) for item in allowed)
    raise TrustInputError(f"{name} must be one of {allowed_text}")


def compute_trust(
    *,
    source_tier: float,
    asserter_tier: float | None = None,
    chain_min: float | None = None,
    author_kind: AuthorKind = AuthorKind.HUMAN,
    independent_origins: int = 1,
    verification: float = 1.0,
    user_confirmed: bool = False,
    status: StatementStatus = StatementStatus.ACTIVE,
) -> float:
    """ADR-008, in the order written there.

    ``asserter_tier`` and ``chain_min`` default to ``source_tier`` (the document is its own
    asserter and there is no citation chain). ``independent_origins`` counts distinct origins;
    one origin yields a 0.8 corroboration factor. A quarantined, contradicted or inconsistent
    status zeros the result after the confirmation floor.
    """
    source = _one_of("source_tier", source_tier, _TIERS)
    asserter = source if asserter_tier is None else _one_of("asserter_tier", asserter_tier, _TIERS)
    chain = source if chain_min is None else _one_of("chain_min", chain_min, _TIERS)
    verified = _one_of("verification", verification, _VERIFICATION)
    if independent_origins < 1:
        raise TrustInputError("independent_origins must be >= 1")
    base = min(source, asserter, chain) * _AUTHOR_FACTOR[author_kind]
    corroboration = min(1.0, 0.8 + 0.1 * (independent_origins - 1))
    trust = base * corroboration * verified
    if user_confirmed:
        trust = max(trust, 0.9)
    if status in _ZERO_STATUSES:
        trust = 0.0
    return round(trust, 4)


def verification_for(status: StatementStatus) -> float:
    """ADR-008 verification factor for a statement status."""
    if status is StatementStatus.STALE:
        return 0.5
    if status is StatementStatus.UNREACHABLE:
        return 0.7
    if status in _ZERO_STATUSES:
        return 0.0
    return 1.0


def author_for(asserted_by: str, *, model_extracted: bool = False) -> AuthorKind:
    """Agent records and model-extracted statements are ``ai_draft`` (ADR-032).

    Statements from T0 parsers are human until a reviewing tier says otherwise.
    """
    if asserted_by == "E:agent" or model_extracted:
        return AuthorKind.AI_DRAFT
    return AuthorKind.HUMAN


#: Joins an extractor's identity to an evaluator's in ``Provenance.model_digest`` (ADR-042): a
#: statement whose digest holds it was found supported by a model of another family.
EVALUATED_MARK = "|eval:"

#: ADR-008 tier of a claim the document reports from someone else (ADR-030).
REPORTED_TIER = 0.6


def refresh_trust(
    env: EnvironmentFile, statement_ids: Collection[str], *, restore: bool = False
) -> None:
    """Recompute trust after a status change or a new corroboration (ADR-008).

    Active statements with a single origin keep the trust mining stored. Stale,
    unreachable, quarantined, contradicted and inconsistent statements are recomputed,
    as are active statements that now share their text with another asserter. With
    ``restore`` an active statement is recomputed too: it is back from stale or unreachable.
    """
    statement_repo = StatementRepo(env)
    from koku.mining.tiers import source_tier_for  # noqa: PLC0415

    ids = list(dict.fromkeys(statement_ids))
    found = statement_repo.get_statements(ids)
    if not found:
        return
    texts = {statement.id: normalize_text(statement.text) for statement in found.values()}
    groups = SearchRepo(env).text_groups(texts.values())
    copies = EdgeRepo(env).origin_map(
        {key.asserted_by for group in groups.values() for key in group}
    )
    origins = {
        text: {copies.get(key.asserted_by, key.asserted_by) for key in group}
        for text, group in groups.items()
    }
    tiers: dict[str, float] = {}
    for statement in found.values():
        count = max(1, len(origins.get(texts[statement.id], ())))
        if statement.status is StatementStatus.ACTIVE and count < 2 and not restore:
            continue
        author = author_for(
            statement.asserted_by,
            model_extracted=statement.provenance.prompt_version != "none",
        )
        if author is AuthorKind.AI_DRAFT and EVALUATED_MARK in (
            statement.provenance.model_digest or ""
        ):
            author = AuthorKind.AI_REVIEWED
        if statement.status not in _ZERO_STATUSES | {
            StatementStatus.STALE,
            StatementStatus.UNREACHABLE,
            StatementStatus.ACTIVE,
        }:
            continue
        asset_id = statement.evidence[0].asset_id if statement.evidence else None
        if asset_id is None:
            tier = 1.0
        elif asset_id in tiers:
            tier = tiers[asset_id]
        else:
            asset = AssetRepo(env).get_asset(asset_id)
            tier = tiers[asset_id] = source_tier_for(asset.uri) if asset is not None else 1.0
        # Hearsay is stored unverified and credited to another origin (ADR-030, ADR-032).
        reported = (
            asset_id is not None
            and statement.certainty is Certainty.UNVERIFIED
            and statement.asserted_by not in {"E:agent", f"E:{asset_id}"}
        )
        trust = compute_trust(
            source_tier=tier,
            asserter_tier=REPORTED_TIER if reported else None,
            author_kind=author,
            independent_origins=count,
            verification=verification_for(statement.status),
            status=statement.status,
        )
        if not math.isclose(trust, statement.trust):
            statement_repo.set_trust(statement.id, trust)
    # A person's confirm or deactivate outlives the recomputation (ADR-069 "Statements").
    from koku.memory.overrides import reapply  # noqa: PLC0415 (storage imports this module)

    reapply(env, ids)
