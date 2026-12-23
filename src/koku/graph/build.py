"""Layer-2 and layer-3 edge builders (docs/v1/03 §6 and §9, docs/v1/39).

Layer 1 ``contains`` edges are emitted by the parser that ingested the asset. This module
builds what a parser cannot see on its own:

* ``about`` — a statement mentions a non-root concept's name or alias as a whole term.
* ``asserted_by`` — from the statement to the asset its ``E:<asset id>`` ref names, when that
  asset is stored.
* ``implemented_in`` — a rule, constraint or decision that cites a code file by path points at
  that asset (:mod:`koku.graph.code_refs`, ADR-039).
* ``duplicate_of`` — same normalized text and same asserter (same ``statement_hash`` identity).
* ``corroborates`` — same normalized text, different asserter.
* ``conflicts_with`` — two table cells in different assets with the same row label and column
  header (in either orientation) and different values. Different text alone is never a
  conflict: unrelated statements of one file share a concept without disagreeing.
* ``supersedes`` — same asserter and concept, once both sides carry ``valid_from``; the earlier
  statement is marked ``superseded``.

Core-only mode has no ``key_hash`` (extension group 1), so field matching compares normalized
text and ``asserted_by`` only (docs/v1/03 §9). Root concepts are never linked (the generic-hub
trap). Terms shorter than three folded characters are ignored.

:func:`link_statements` is the write path for mining and ``ctx_record``: it builds hub edges for
the given statements only and field edges for the groups they belong to, so the cost of a write
does not grow with the number of edges already in the environment. :func:`link_new_terms` runs
after a write that adds concept names or aliases, so a statement stored before its glossary
still gets its ``about`` edge. :func:`link_environment` rebuilds everything.

Sensitivity handling: builders read statement text in memory and do not log it. Returned edges
carry ids, types and provenance, never text.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from koku.graph.code_refs import code_ref_edges
from koku.mining.extensions import enrich_cells
from koku.mining.values import Value, values_agree, values_equal
from koku.model.enums import EdgeType, EvidenceRole, StatementStatus
from koku.model.hashing import normalize_text
from koku.model.records import Concept, Edge, Statement
from koku.security.trust import refresh_trust
from koku.storage.environment import CellFact, EnvironmentFile, StatementKey
from koku.storage.repos import AssetRepo, ConceptRepo, EdgeRepo, SearchRepo, StatementRepo

LAYER2_ALIAS = "layer2-alias@1"
LAYER2_ASSERTER = "layer2-asserter@1"
LAYER2_SENSE = "layer2-sense@1"
LAYER3 = "layer3-text@1"
_MIN_TERM = 3
_PAIR_CAP = 25


@dataclass(frozen=True, slots=True)
class BuiltEdges:
    """Edges to insert, and statement statuses the field match changed."""

    edges: tuple[Edge, ...]
    status_updates: tuple[tuple[str, StatementStatus], ...]


class _Keyed(Protocol):
    """What field matching reads from a statement: a ``Statement`` or a ``StatementKey``."""

    @property
    def id(self) -> str: ...

    @property
    def text(self) -> str: ...

    @property
    def asserted_by(self) -> str: ...

    @property
    def valid_from(self) -> datetime | None: ...


def hub_edges(
    statements: Sequence[Statement],
    concepts: Sequence[Concept],
    *,
    known_ids: set[str],
    created_at: datetime,
) -> tuple[Edge, ...]:
    """``about`` and ``asserted_by`` edges for ``statements``."""
    usable = [
        (concept, [_fold(term) for term in _terms(concept) if len(_fold(term)) >= _MIN_TERM])
        for concept in concepts
        if not concept.is_root and concept.sense_of is None
    ]
    senses = {concept.id for concept in concepts if concept.sense_of is not None}
    edges: list[Edge] = []
    for statement in statements:
        if statement.status is not StatementStatus.ACTIVE:
            continue
        for sense in _defined_senses(statement, senses):
            edges.append(
                Edge(
                    statement.id,
                    sense,
                    EdgeType.ABOUT,
                    provenance=LAYER2_SENSE,
                    locator={"sense": sense},
                    created_at=created_at,
                )
            )
        folded = _fold(normalize_text(statement.text))
        for concept, terms in usable:
            if any(_contains_term(folded, term) for term in terms):
                edges.append(
                    Edge(
                        statement.id,
                        concept.id,
                        EdgeType.ABOUT,
                        provenance=LAYER2_ALIAS,
                        created_at=created_at,
                    )
                )
        target = _asserter_node(statement.asserted_by, known_ids)
        if target is not None and target != statement.id:
            edges.append(
                Edge(
                    statement.id,
                    target,
                    EdgeType.ASSERTED_BY,
                    provenance=LAYER2_ASSERTER,
                    created_at=created_at,
                )
            )
    return tuple(edges)


def _defined_senses(statement: Statement, known: set[str]) -> list[str]:
    """Sense concepts a definition names in its evidence locator (ADR-049), if stored."""
    found = {span.locator.get("sense") for span in statement.evidence}
    return sorted(item for item in found if isinstance(item, str) and item in known)


def field_edges(
    statements: Sequence[Statement],
    about: Sequence[Edge],
    *,
    created_at: datetime,
) -> BuiltEdges:
    """Core-only corroboration, duplication, conflict and supersession."""
    active = [statement for statement in statements if statement.status is StatementStatus.ACTIVE]
    edges: list[Edge] = []
    updates: dict[str, StatementStatus] = {}
    edges.extend(_text_edges(active, created_at))
    edges.extend(_subject_edges(active, about, created_at, updates))
    edges.extend(cell_conflict_edges(_cells_of(active), created_at))
    return BuiltEdges(tuple(edges), tuple(sorted(updates.items())))


def link_environment(env: EnvironmentFile, *, created_at: datetime | None = None) -> BuiltEdges:
    """Rebuild layer-2 and layer-3 edges for every active statement and write them.

    Idempotent: edges are inserted with ``INSERT OR REPLACE``, and a statement already
    superseded is not active, so a second call does not resurrect it.
    """
    when = created_at if created_at is not None else datetime.now(tz=UTC)
    return _link(env, None, when)


def link_statements(
    env: EnvironmentFile, statement_ids: Collection[str], *, created_at: datetime | None = None
) -> BuiltEdges:
    """Layer-2 and layer-3 edges for statements just stored or re-mined, written in one batch.

    Hub edges are built for these statements only. Field edges are rebuilt for the text groups
    and the (concept, asserter) groups these statements belong to, compared with every active
    statement, so for everything these statements touch the result is what a full relink
    would write. Inactive or unknown ids are ignored.
    """
    when = created_at if created_at is not None else datetime.now(tz=UTC)
    touched = set(statement_ids)
    if not touched:
        return BuiltEdges((), ())
    return _link(env, touched, when)


def concept_terms(env: EnvironmentFile) -> dict[str, frozenset[str]]:
    """Each non-root concept's folded name and aliases, to compare before and after a write."""
    return {
        concept.id: frozenset(_fold(term) for term in _terms(concept))
        for concept in ConceptRepo(env).list_concepts()
        if not concept.is_root and concept.sense_of is None
    }


def link_new_terms(
    env: EnvironmentFile,
    before: Mapping[str, frozenset[str]],
    *,
    skip: Collection[str] = (),
    created_at: datetime | None = None,
) -> BuiltEdges:
    """Relink the stored statements that name a concept term added since ``before``.

    ``before`` is :func:`concept_terms` taken before the write. Without this, a statement stored
    before the glossary that defines its concept never gets the ``about`` edge, and the order
    files were mined in decides the graph. Every active statement is read once, and only those
    whose text holds a new term are relinked; ``skip`` names statements the caller already
    linked after the write.
    """
    added = sorted(
        {
            term
            for concept_id, terms in concept_terms(env).items()
            for term in terms - before.get(concept_id, frozenset())
            if len(term) >= _MIN_TERM
        }
    )
    if not added:
        return BuiltEdges((), ())
    named = re.compile("|".join(rf"(?<!\w){re.escape(term)}(?!\w)" for term in added))
    excluded = set(skip)
    ids = [
        key.id
        for key in StatementRepo(env).statement_keys()
        if key.id not in excluded and named.search(_fold(normalize_text(key.text)))
    ]
    return link_statements(env, ids, created_at=created_at)


def _link(env: EnvironmentFile, touched: set[str] | None, when: datetime) -> BuiltEdges:
    statement_repo = StatementRepo(env)
    concepts = ConceptRepo(env).list_concepts()
    known = set(AssetRepo(env).list_asset_ids()) | {concept.id for concept in concepts}
    if touched is None:
        sources = statement_repo.list_statements(status=StatementStatus.ACTIVE)
        keys: Sequence[StatementKey] = statement_repo.statement_keys()
        members = list(keys)
    else:
        sources = list(statement_repo.get_statements(sorted(touched)).values())
        members = _text_members(env, sources)
    enrich_cells(env, [statement.id for statement in sources])
    hubs = hub_edges(sources, concepts, known_ids=known, created_at=when)
    about = _subject_about(env, hubs, touched)
    in_subjects = {edge.src_id for edge in about}
    if touched is None:
        subjects = [key for key in keys if key.id in in_subjects]
    else:
        subjects = statement_repo.statement_keys_for(in_subjects)
    updates: dict[str, StatementStatus] = {}
    edges = [
        *hubs,
        *code_ref_edges(env, sources, created_at=when),
        *_text_edges(members, when, touched),
        *_subject_edges(subjects, about, when, updates),
        *cell_conflict_edges(_cells_for(env, touched), when),
        *key_edges(env, touched, when),
    ]
    EdgeRepo(env).add_edges(edges)
    for statement_id, status in sorted(updates.items()):
        statement_repo.set_status(statement_id, status)
    refresh_trust(env, _corroborated(members, touched))
    return BuiltEdges(tuple(edges), tuple(sorted(updates.items())))


#: Distinct origins past which ADR-008's corroboration factor stops growing (0.8, 0.9, 1.0).
_SATURATED_ORIGINS = 3


def _corroborated(keys: Sequence[StatementKey], touched: set[str] | None = None) -> list[str]:
    """Ids of statements that share normalized text with a different asserter.

    With ``touched``, a group that already had three origins before the touched statements
    joined keeps the trust it has: the factor is 1.0 from three origins on, so only the touched
    statements and groups of up to three origins are returned. Without it every member is.
    """
    grouped: dict[str, set[str]] = {}
    ids: dict[str, list[str]] = {}
    for key in keys:
        text = normalize_text(key.text)
        grouped.setdefault(text, set()).add(key.asserted_by)
        ids.setdefault(text, []).append(key.id)
    found: list[str] = []
    for text, asserters in grouped.items():
        if len(asserters) < 2:
            continue
        if touched is None or len(asserters) <= _SATURATED_ORIGINS:
            found.extend(ids[text])
        else:
            found.extend(item for item in ids[text] if item in touched)
    return found


def _text_members(env: EnvironmentFile, sources: Sequence[Statement]) -> list[StatementKey]:
    """Active statements sharing normalized text with an active source, in groups of two or more.

    Read through the handle's text index, so the cost follows the groups touched, not the
    number of statements in the environment.
    """
    texts = [normalize_text(s.text) for s in sources if s.status is StatementStatus.ACTIVE]
    groups = SearchRepo(env).text_groups(texts)
    return [member for group in groups.values() if len(group) > 1 for member in group]


def _subject_about(
    env: EnvironmentFile, hubs: Sequence[Edge], touched: set[str] | None
) -> list[Edge]:
    """``about`` edges of every statement that shares a concept with a touched statement.

    New hub edges come first; the stored ones fill in the statements that were not rebuilt.
    """
    fresh = [edge for edge in hubs if edge.edge_type is EdgeType.ABOUT]
    if touched is None:
        return fresh
    concept_ids = sorted({edge.dst_id for edge in fresh})
    stored = EdgeRepo(env).edges_to_many(concept_ids, [EdgeType.ABOUT])
    seen = {(edge.src_id, edge.dst_id) for edge in fresh}
    merged = list(fresh)
    for concept_id in concept_ids:
        for edge in stored.get(concept_id, []):
            if (edge.src_id, edge.dst_id) not in seen:
                seen.add((edge.src_id, edge.dst_id))
                merged.append(edge)
    return merged


def _text_edges(
    statements: Sequence[_Keyed], created_at: datetime, touched: set[str] | None = None
) -> list[Edge]:
    """Duplicate and corroboration edges of each text group.

    With ``touched``, only the edges that end at a touched statement are written: a group's
    other edges are already stored, and adding a member only moves pairs apart.
    """
    grouped: dict[str, list[_Keyed]] = {}
    for statement in statements:
        grouped.setdefault(normalize_text(statement.text), []).append(statement)
    edges: list[Edge] = []
    for group in grouped.values():
        if len(group) < 2:
            continue
        by_asserter: dict[str, list[_Keyed]] = {}
        for statement in group:
            by_asserter.setdefault(statement.asserted_by, []).append(statement)
        edges.extend(_duplicate_edges(by_asserter, created_at, touched))
        if len(by_asserter) > 1:
            edges.extend(_corroboration_edges(by_asserter, created_at, touched))
    return edges


def _duplicate_edges(
    by_asserter: Mapping[str, Sequence[_Keyed]], created_at: datetime, touched: set[str] | None
) -> list[Edge]:
    """``duplicate_of`` from each repeat to the lowest id of the same asserter."""
    edges: list[Edge] = []
    for same in by_asserter.values():
        if len(same) < 2:
            continue
        canonical = min(same, key=lambda item: item.id)
        for other in same:
            if other.id == canonical.id:
                continue
            if touched is not None and not {other.id, canonical.id} & touched:
                continue
            edges.append(
                Edge(
                    other.id,
                    canonical.id,
                    EdgeType.DUPLICATE_OF,
                    provenance=LAYER3,
                    created_at=created_at,
                )
            )
    return edges


def _corroboration_edges(
    by_asserter: Mapping[str, Sequence[_Keyed]], created_at: datetime, touched: set[str] | None
) -> list[Edge]:
    """``corroborates`` pairs between the lowest-id statements of different asserters."""
    edges: list[Edge] = []
    representatives = [min(group, key=lambda item: item.id) for group in by_asserter.values()]
    for src, dst in _capped_pairs([item.id for item in representatives]):
        if touched is not None and not {src, dst} & touched:
            continue
        edges.append(_pair(src, dst, EdgeType.CORROBORATES, created_at))
        edges.append(_pair(dst, src, EdgeType.CORROBORATES, created_at))
    return edges


def _subject_edges(
    statements: Sequence[_Keyed],
    about: Sequence[Edge],
    created_at: datetime,
    updates: dict[str, StatementStatus],
) -> list[Edge]:
    about_of: dict[str, set[str]] = {}
    for edge in about:
        if edge.edge_type is EdgeType.ABOUT:
            about_of.setdefault(edge.src_id, set()).add(edge.dst_id)
    grouped: dict[tuple[str, str], list[_Keyed]] = {}
    for statement in statements:
        for concept_id in about_of.get(statement.id, ()):
            grouped.setdefault((concept_id, statement.asserted_by), []).append(statement)
    edges: list[Edge] = []
    for group in grouped.values():
        by_text: dict[str, list[_Keyed]] = {}
        for statement in group:
            by_text.setdefault(normalize_text(statement.text), []).append(statement)
        if len(by_text) < 2:
            continue
        representatives = [min(items, key=lambda item: item.id) for items in by_text.values()]
        if all(item.valid_from is not None for item in representatives):
            ordered = sorted(representatives, key=lambda item: (item.valid_from, item.id))
            latest = ordered[-1]
            for earlier in ordered[:-1]:
                edges.append(_pair(latest.id, earlier.id, EdgeType.SUPERSEDES, created_at))
                updates[earlier.id] = StatementStatus.SUPERSEDED
    return edges


def cell_conflict_edges(cells: Sequence[CellFact], created_at: datetime) -> list[Edge]:
    """``conflicts_with`` pairs between cells of different assets that disagree on one key.

    The key is the folded row label and column header as a set, so a table and its transpose
    meet. Cells of one asset are never compared: a repeated label inside a file is another
    table, not a second opinion. Core-only mode compares normalized text, so ``20,000`` and
    ``20000`` count as different until extension 1 compares values (docs/v1/03 §9).
    """
    groups: dict[frozenset[str], list[CellFact]] = {}
    for cell in cells:
        key = frozenset(
            {_fold(normalize_text(cell.row_label)), _fold(normalize_text(cell.column_header))}
        )
        if "" in key:
            continue
        groups.setdefault(key, []).append(cell)
    edges: list[Edge] = []
    for group in groups.values():
        assets = {cell.asset_id for cell in group}
        # A key shared by many assets is a layout (one report a month), not two sources
        # disagreeing; pairing it would write an edge per file per row.
        if len(assets) < 2 or len(assets) > _PAIR_CAP:
            continue
        ordered = sorted(group, key=lambda cell: cell.id)
        for index, first in enumerate(ordered):
            for second in ordered[index + 1 : index + 1 + _PAIR_CAP]:
                if first.asset_id == second.asset_id:
                    continue
                if _same_figure(first.value, second.value):
                    continue
                edges.append(_pair(first.id, second.id, EdgeType.CONFLICTS_WITH, created_at))
                edges.append(_pair(second.id, first.id, EdgeType.CONFLICTS_WITH, created_at))
    return edges


def _same_figure(first: str, second: str) -> bool:
    """Two cell values state the same figure: equal text, or equal once numbers are read."""
    if _fold(normalize_text(first)) == _fold(normalize_text(second)):
        return True
    return values_agree(first, second) is True


def key_edges(env: EnvironmentFile, touched: set[str] | None, created_at: datetime) -> list[Edge]:
    """``corroborates`` and ``conflicts_with`` between statements that share a key (ext. 1).

    Statements with one ``key_hash`` are about one thing; two of them from different origins
    that state an equal value corroborate, and two that state different values conflict. An
    origin is the asset, except that a translation or a rendering is its source and not a second
    origin, so a pair inside one origin is not compared (ADR-043). A key shared by more than
    :data:`_PAIR_CAP` origins is a layout and is skipped, like cell keys.
    """
    statement_repo = StatementRepo(env)
    hashes = statement_repo.key_hashes_of(touched)
    rows = statement_repo.keyed_statements(hashes)
    if not rows:
        return []
    roots = EdgeRepo(env).origin_map({f"E:{row[3]}" for row in rows})
    grouped: dict[str, dict[str, tuple[str, Value]]] = {}
    for statement_id, key_hash, value, asset in rows:
        origin = roots.get(f"E:{asset}", f"E:{asset}")
        found = _value_of(value)
        if found is None:
            continue
        grouped.setdefault(key_hash, {}).setdefault(origin, (statement_id, found))
    edges: list[Edge] = []
    for group in grouped.values():
        if len(group) < 2 or len(group) > _PAIR_CAP:
            continue
        members = sorted(group.values(), key=lambda item: item[0])
        for index, (first_id, first) in enumerate(members):
            for second_id, second in members[index + 1 :]:
                if touched is not None and not {first_id, second_id} & touched:
                    continue
                kind = (
                    EdgeType.CORROBORATES
                    if values_equal(first, second)
                    else EdgeType.CONFLICTS_WITH
                )
                edges.append(_pair(first_id, second_id, kind, created_at))
                edges.append(_pair(second_id, first_id, kind, created_at))
    return edges


def _value_of(stored: Mapping[str, object]) -> Value | None:
    try:
        return Value(**stored)  # type: ignore[arg-type]
    except TypeError:
        return None


def _cell_names(cells: Sequence[CellFact]) -> set[str]:
    names: set[str] = set()
    for cell in cells:
        names.add(_fold(cell.row_label))
        names.add(_fold(cell.column_header))
    return names


def _cells_for(env: EnvironmentFile, touched: set[str] | None) -> list[CellFact]:
    """Every cell that shares a key with a touched cell, or every cell for a full relink."""
    statement_repo = StatementRepo(env)
    if touched is None:
        return statement_repo.cell_facts()
    own = statement_repo.cell_facts(ids=touched)
    if not own:
        return []
    found = {cell.id: cell for cell in statement_repo.cell_facts(names=_cell_names(own))}
    found.update((cell.id, cell) for cell in own)
    return list(found.values())


def _cells_of(statements: Sequence[Statement]) -> list[CellFact]:
    """Cell facts read from statements held in memory, for :func:`field_edges`."""
    cells: list[CellFact] = []
    for statement in statements:
        spans = {span.role: span for span in statement.evidence}
        label = spans.get(EvidenceRole.ROW_LABEL)
        header = spans.get(EvidenceRole.COLUMN_HEADER)
        value = spans.get(EvidenceRole.VALUE)
        if label is None or header is None or value is None:
            continue
        if label.text is None or header.text is None or value.text is None:
            continue
        cells.append(CellFact(statement.id, value.asset_id, label.text, header.text, value.text))
    return cells


def _pair(src: str, dst: str, edge_type: EdgeType, created_at: datetime) -> Edge:
    return Edge(src, dst, edge_type, provenance=LAYER3, created_at=created_at)


def _capped_pairs(ids: Sequence[str]) -> list[tuple[str, str]]:
    ordered = sorted(set(ids))
    pairs: list[tuple[str, str]] = []
    for index, src in enumerate(ordered):
        for dst in ordered[index + 1 : index + 1 + _PAIR_CAP]:
            pairs.append((src, dst))
    return pairs


def _terms(concept: Concept) -> list[str]:
    names = [concept.name]
    for aliases in concept.aliases.values():
        names.extend(aliases)
    return names


def _asserter_node(asserted_by: str, known_ids: set[str]) -> str | None:
    if asserted_by.startswith("E:") and asserted_by[2:] in known_ids:
        return asserted_by[2:]
    if asserted_by in known_ids:
        return asserted_by
    return None


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    without_marks = "".join(char for char in decomposed if not unicodedata.combining(char))
    return without_marks.casefold()


def _contains_term(folded_text: str, folded_term: str) -> bool:
    pattern = rf"(?<!\w){re.escape(folded_term)}(?!\w)"
    return re.search(pattern, folded_text) is not None


def concepts_named(concepts: Sequence[Concept], term: str) -> list[Concept]:
    """Concepts whose folded name or alias equals ``term``.

    Root concepts are excluded and never returned. Terms shorter than three folded
    characters do not match. ``term`` is user content and is not logged.
    """
    needle = _fold(term.strip())
    if len(needle) < _MIN_TERM:
        return []
    return [
        concept
        for concept in concepts
        if not concept.is_root
        and concept.sense_of is None
        and any(_fold(alias) == needle for alias in _terms(concept))
    ]


def senses_of(concepts: Sequence[Concept], parent: str) -> list[Concept]:
    """The meanings of the concept ``parent``, in id order (ADR-049)."""
    return sorted((item for item in concepts if item.sense_of == parent), key=lambda c: c.id)
