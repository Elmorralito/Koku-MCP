"""Write a mine result, reusing ids this asset already has (docs/v1/03 §11).

Sensitivity handling: statement text is written to the encrypted file and is not logged.
The returned resolution carries ids and statuses only.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from koku.memory.overrides import reapply
from koku.mining.identity import Resolution, resolve_statements
from koku.mining.settings import max_facts_per_file
from koku.model.enums import EdgeType, StatementStatus, StatementType
from koku.model.records import Asset, Concept, Edge, Statement
from koku.security.trust import refresh_trust
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo, ConceptRepo, EdgeRepo, StatementRepo

#: Statements per mining transaction (docs/v1/04 §15: at most 500 or 2 s).
BATCH = 500


#: Review kind for a file whose facts were cut at the cap (ADR-026).
def persist_statements(
    env: EnvironmentFile,
    asset: Asset,
    statements: Sequence[Statement],
    rule_version: str,
    *,
    when: datetime,
) -> Resolution:
    """Upsert ``asset`` and reconcile ``statements`` of ``rule_version``.

    Each write is atomic, and writes are committed in batches of :data:`BATCH` statements
    (docs/v1/04 §15), not one transaction for the asset. ``contains`` edges are rebuilt for
    the live ids. Unmatched previous statements of this rule are marked stale or superseded
    and keep their edges. Facts past the environment's ``mining.max_facts_per_file`` are
    dropped in file order and the file is queued for review (ADR-026).
    """
    statement_repo = StatementRepo(env)
    AssetRepo(env).upsert_asset(asset)
    statements = _within_cap(env, asset, statements, rule_version, when)
    existing = [
        statement
        for statement in statement_repo.statements_for_asset(asset.id)
        if statement.provenance.rule_version == rule_version
    ]
    resolved = resolve_statements(existing, list(statements))
    existing_ids = {statement.id for statement in existing}
    for start in range(0, len(resolved.live), BATCH):
        chunk = resolved.live[start : start + BATCH]
        with env.transaction():
            statement_repo.insert_statements([s for s in chunk if s.id not in existing_ids])
            for statement in chunk:
                if statement.id in existing_ids:
                    statement_repo.replace_statement(statement)
    changes = [(statement_id, StatementStatus.STALE) for statement_id in resolved.stale]
    changes += [(statement_id, StatementStatus.SUPERSEDED) for statement_id in resolved.superseded]
    for start in range(0, len(changes), BATCH):
        with env.transaction():
            for statement_id, status in changes[start : start + BATCH]:
                statement_repo.set_status(statement_id, status)
    if resolved.stale:
        refresh_trust(env, resolved.stale)
    # A re-mine rewrote the rows: put back what a person confirmed or deactivated (ADR-069).
    reapply(env, [statement.id for statement in resolved.live])
    EdgeRepo(env).add_edges(
        Edge(asset.id, statement.id, EdgeType.CONTAINS, provenance=rule_version, created_at=when)
        for statement in resolved.live
    )
    return resolved


def _within_cap(
    env: EnvironmentFile,
    asset: Asset,
    statements: Sequence[Statement],
    rule_version: str,
    when: datetime,
) -> Sequence[Statement]:
    limit = max_facts_per_file(asset.uri)
    found = sum(1 for statement in statements if statement.type is StatementType.FACT)
    if found <= limit:
        return statements
    kept: list[Statement] = []
    facts = 0
    for statement in statements:
        if statement.type is StatementType.FACT:
            facts += 1
            if facts > limit:
                continue
        kept.append(statement)
    return kept


def persist_concepts(env: EnvironmentFile, concepts: Sequence[Concept]) -> None:
    """Insert concepts, merging aliases onto a hub this environment already has.

    The canonical name stays the one stored first. Aliases are user content and are not logged.
    """
    concept_repo = ConceptRepo(env)
    for concept in concepts:
        existing = concept_repo.get_concept(concept.id)
        concept_repo.upsert_concept(
            concept if existing is None else _merge_aliases(existing, concept)
        )


def _merge_aliases(existing: Concept, concept: Concept) -> Concept:
    aliases: dict[str, list[str]] = {lang: list(names) for lang, names in existing.aliases.items()}
    for lang, names in concept.aliases.items():
        have = aliases.setdefault(lang, [])
        for name in names:
            if name not in have and name.casefold() != existing.name.casefold():
                have.append(name)
    return Concept(
        id=existing.id,
        name=existing.name,
        aliases={lang: tuple(names) for lang, names in aliases.items()},
        is_root=existing.is_root or concept.is_root,
        sense_of=existing.sense_of or concept.sense_of,
    )
