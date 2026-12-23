"""Phase 1 query plans: define, why and modify (docs/v1/18).

Check, compare and assess are not implemented. Each plan's parameters (version, edges, types,
depth, status filter, trust floor, budget, node cap) come from ``plans/<name>.yaml`` via
:mod:`koku.retrieval.specs`; the steps are written here (ADR-013).

Sensitivity handling: plan parameters and statement text are user content. They are returned
to the caller inside a :class:`Pack` and are not logged. Errors carry codes only.

``unmined`` paths come from the watcher's cached scan. A path counts toward mining
completeness when its name contains the define term. Glossaries produce concepts (ADR-017);
when no concept matches, ``define`` returns free-text matches with coverage 0.0 and an
INSUFFICIENT verdict (ADR-013). ``why`` measures coverage against the statements about
the seed's concepts (ADR-009); a seed about no concept has no basis, so its verdict stays
INSUFFICIENT however much of the walk fits the budget. Every pack ends with a
local freshness check: a node whose source file changed or disappeared since mining is
flagged, and for ``modify`` a changed rule or constraint makes the verdict INSUFFICIENT.
"""

from __future__ import annotations

import dataclasses
import secrets
import unicodedata
from collections.abc import Mapping, Sequence

from koku.graph.build import concepts_named, senses_of
from koku.model.enums import EdgeType, StatementStatus, StatementType
from koku.model.ids import sense_id, sense_label
from koku.model.records import Asset, Concept, Statement
from koku.retrieval.anchors import anchor_concepts
from koku.retrieval.freshness import stale_assets
from koku.retrieval.pack import (
    TRUNCATED,
    Pack,
    PackNode,
    Withheld,
    next_steps,
    score_dropoff,
    select_for_budget,
)
from koku.retrieval.search import search_statements
from koku.retrieval.specs import PlanSpec, PlanSpecError, load_spec
from koku.retrieval.sufficiency import Intent, Sufficiency, Verdict, compute_sufficiency
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo, ConceptRepo, EdgeRepo, StatementRepo

_RULE_TYPES = (StatementType.RULE, StatementType.CONSTRAINT)
#: How many search hits seed a free-text ``why`` (ADR-028).
_WHY_SEEDS = 3
#: Characters of a sense's definition shown in the form that asks which sense is meant.
_SENSE_SNIPPET = 160


class QueryError(Exception):
    """A plan cannot run. ``code`` is the only message."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def plan_version(name: str) -> int:
    """Version declared in ``plans/<name>.yaml``."""
    return _spec(name).version


def run_plan(
    env: EnvironmentFile,
    plan: str,
    params: Mapping[str, str],
    *,
    max_tokens: int | None = None,
    unmined: Sequence[str] = (),
) -> Pack:
    """Run one Phase 1 plan.

    ``params`` and ``unmined`` paths are user content and are not logged.
    """
    spec = _spec(plan)
    budget = max_tokens if max_tokens is not None else spec.budget
    if plan == "define":
        return _define(env, spec, params, budget, unmined)
    if plan == "why":
        return _why(env, spec, params, budget)
    return _modify(env, spec, params, budget)


def _spec(name: str) -> PlanSpec:
    try:
        return load_spec(name)
    except PlanSpecError as exc:
        raise QueryError(exc.code) from None


def _define(
    env: EnvironmentFile,
    spec: PlanSpec,
    params: Mapping[str, str],
    budget: int,
    unmined: Sequence[str],
) -> Pack:
    term = params.get("term", "").strip() or params.get("query", "").strip()
    if not term:
        raise QueryError("CTX-QRY-002")
    candidates = _name_hits(term, unmined)
    concepts = ConceptRepo(env).list_concepts()
    matches = concepts_named(concepts, term)
    if len(matches) > 1:
        ids = tuple(concept.id for concept in matches)
        sufficiency = Sufficiency(Verdict.INSUFFICIENT, ("term matches more than one concept",))
        return _empty(
            spec,
            sufficiency,
            mining=_mining(env, candidates),
            result_type="input_required",
            form={
                "kind": "choose_concept",
                "concept_ids": list(ids),
                "requestState": _review_id(),
            },
        )
    mining = _mining(env, candidates)
    if not matches:
        types = _types(params, spec.types)
        hits = search_statements(env, term, limit=spec.max_nodes)
        text_matches = _canonical(env, hits, types, statuses=spec.statuses)
        # Equal trust keeps the search order, not the id order (ADR-029), and a matched table
        # cell brings the other cells of its row.
        place = {item: index for index, item in enumerate(hits)}
        text_matches.sort(key=lambda item: (-item.trust, place.get(item.id, len(place))))
        text_matches = _with_row_siblings(env, text_matches, types, spec.statuses)
        if text_matches:
            pack = _pack(
                env,
                spec,
                Intent.DEFINE,
                text_matches,
                budget=budget,
                mining=mining,
                coverage_ids=(),
                unmined=candidates,
            )
            return dataclasses.replace(
                pack, absence=("no concept matches; nodes are text matches",)
            )
        sufficiency = compute_sufficiency(
            intent=Intent.DEFINE, coverage=0.0, mining_completeness=mining
        )
        return _empty(
            spec,
            sufficiency,
            mining=mining,
            absence=("no concept matches",),
            unmined=candidates,
        )
    concept = matches[0]
    types = _types(params, spec.types)
    senses = senses_of(concepts, concept.id)
    wanted = params.get("sense", "").strip()
    about = _about(env, concept.id)
    if senses and not wanted:
        return _ask_sense(env, spec, concept, senses, mining=mining, unmined=candidates)
    if senses:
        chosen = _pick_sense(concept.id, senses, wanted)
        if chosen is None:
            raise QueryError("CTX-QRY-002")
        about = _in_sense(env, about, chosen, senses)
    relevant = _canonical(env, about, types, statuses=spec.statuses)
    return _pack(
        env,
        spec,
        Intent.DEFINE,
        relevant,
        budget=budget,
        mining=mining,
        unmined=candidates,
    )


def _ask_sense(
    env: EnvironmentFile,
    spec: PlanSpec,
    concept: Concept,
    senses: Sequence[Concept],
    *,
    mining: float,
    unmined: Sequence[str],
) -> Pack:
    """The term has several meanings and none was chosen: a form to pick one (ADR-049)."""
    choices: list[dict[str, str]] = []
    for sense in senses:
        defined = StatementRepo(env).get_statements(_about(env, sense.id))
        first = min(
            (item for item in defined.values() if item.type is StatementType.DEFINITION),
            key=lambda item: item.id,
            default=None,
        )
        choices.append(
            {
                "id": sense.id,
                "label": sense_label(sense.id),
                "definition": "" if first is None else first.text[:_SENSE_SNIPPET],
            }
        )
    sufficiency = Sufficiency(Verdict.INSUFFICIENT, ("term has more than one sense",))
    return _empty(
        spec,
        sufficiency,
        mining=mining,
        result_type="input_required",
        unmined=unmined,
        form={
            "kind": "choose_sense",
            "term": concept.name,
            "senses": choices,
            "requestState": _review_id(),
        },
    )


def _pick_sense(parent: str, senses: Sequence[Concept], wanted: str) -> Concept | None:
    """The sense ``wanted`` names, by id or by label."""
    for sense in senses:
        if wanted in {sense.id, sense_label(sense.id)}:
            return sense
    try:
        slug = sense_id(parent, wanted)
    except ValueError:
        return None
    return next((sense for sense in senses if sense.id == slug), None)


def _in_sense(
    env: EnvironmentFile, about: Sequence[str], chosen: Concept, senses: Sequence[Concept]
) -> list[str]:
    """What is about the term, without the definitions of its other senses."""
    others = [sense.id for sense in senses if sense.id != chosen.id]
    away = {
        item
        for ids in EdgeRepo(env).neighbor_ids_to_many(others, [EdgeType.ABOUT]).values()
        for item in ids
    }
    own = _about(env, chosen.id)
    return [*dict.fromkeys(item for item in (*own, *about) if item in own or item not in away)]


def _why(env: EnvironmentFile, spec: PlanSpec, params: Mapping[str, str], budget: int) -> Pack:
    statement_repo = StatementRepo(env)
    statement_id = params.get("id", "").strip()
    query = params.get("query", "").strip()
    if not statement_id and not query:
        raise QueryError("CTX-QRY-002")
    seeds: list[str] = [statement_id] if statement_id else []
    if not statement_id:
        hits = search_statements(env, query, limit=_WHY_SEEDS)
        if not hits:
            sufficiency = compute_sufficiency(
                intent=Intent.WHY, coverage=0.0, mining_completeness=_mining(env)
            )
            return _empty(
                spec,
                sufficiency,
                mining=_mining(env),
                absence=("no statement matches the query",),
            )
        seeds = list(hits)
        statement_id = hits[0]
    seed = statement_repo.get_statement(statement_id)
    if seed is None:
        raise QueryError("CTX-QRY-001")
    depth = _depth(params, default=spec.depth)
    walked = _walk(env, seeds, spec.edges, depth)
    types = _types(params, spec.types)
    found = statement_repo.get_statements(walked)
    chosen: list[Statement] = []
    for statement in found.values():
        if statement.id not in seeds and statement.status not in spec.statuses:
            continue
        if statement.type not in types and statement.id not in seeds:
            continue
        chosen.append(statement)
    # What the query matched comes first, best match first (ADR-028): a neighbour with higher
    # trust must not push the statement the caller asked about out of a budget-limited pack.
    matched = [found[item] for item in seeds if item in found and found[item] in chosen]
    # Siblings are interleaved after the hit that brought them, so what is left once the hits are
    # taken out is the siblings, in the order they were found.
    hit_ids = {item.id for item in matched}
    row = (
        [
            item
            for item in _with_row_siblings(env, matched, types, spec.statuses)
            if item.id not in hit_ids
        ]
        if matched
        else []
    )
    placed = {item.id for item in (*matched, *row)}
    ordered = [
        *matched,
        *row,
        *_rank([item for item in chosen if item.id not in seeds and item.id not in placed]),
    ]
    basis = tuple(dict.fromkeys(item for sid in seeds for item in _concept_basis(env, sid, types)))
    pack = _pack(
        env,
        spec,
        Intent.WHY,
        ordered,
        budget=budget,
        mining=_mining(env),
        coverage_ids=basis,
    )
    if basis:
        return pack
    return dataclasses.replace(
        pack,
        absence=(*pack.absence, "the seed is about no concept, so completeness cannot be checked"),
    )


def _concept_basis(
    env: EnvironmentFile, statement_id: str, types: Sequence[StatementType]
) -> tuple[str, ...]:
    """ADR-009 coverage basis for ``why``; empty when the seed is about no concept.

    The basis is every active canonical statement of the plan's types about one of the seed's
    non-root concepts.
    """
    edge_repo = EdgeRepo(env)
    roots = ConceptRepo(env).root_concept_ids()
    about = edge_repo.neighbor_ids_from_many([statement_id], [EdgeType.ABOUT]).get(statement_id, [])
    concepts = sorted(dst for dst in about if dst not in roots)
    if not concepts:
        return ()
    return tuple(edge_repo.canonical_about(concepts, types))


def _modify(env: EnvironmentFile, spec: PlanSpec, params: Mapping[str, str], budget: int) -> Pack:
    anchor = params.get("anchor", "").strip()
    if not anchor:
        raise QueryError("CTX-QRY-002")
    path, _, symbol = anchor.partition("#")
    assets = AssetRepo(env).assets_at_path(path)
    mining = 1.0 if assets else 0.0
    warnings: list[str] = []
    if symbol and assets and not any(symbol in _symbol_names(asset) for asset in assets):
        warnings.append("symbol is not in the asset index")
    if not assets:
        sufficiency = compute_sufficiency(
            intent=Intent.MODIFY, coverage=0.0, mining_completeness=mining
        )
        return _empty(
            spec,
            sufficiency,
            mining=mining,
            absence=("anchor asset is not in the environment",),
            warnings=tuple(warnings),
        )
    contents = _contents(env, assets)
    own = _contained(contents, spec.types, min_trust=spec.min_trust)
    cited = _implemented(env, spec, params, assets, symbol, exclude={s.id for s in own})
    linked = _with_section_mates(env, spec, cited)
    members = [] if symbol else sorted({n for asset in assets for n in _symbol_names(asset)})
    named, named_by = _named_rules(
        env,
        spec,
        params,
        path,
        symbol,
        exclude={s.id for s in (*own, *linked)},
        members=members[:_MAX_MEMBERS],
    )
    drafts = sum(1 for item in linked if item.trust < spec.min_trust)
    if drafts:
        warnings.append(
            f"{drafts} statement(s) cite this file or sit in the section that does, and are "
            f"below trust {spec.min_trust} (unconfirmed model readings)"
        )
    if named_by:
        warnings.append(
            "rules matched by the anchor's name, not by a recorded implementation link: "
            + ", ".join(named_by)
        )
    seeds = [*own, *linked, *named]
    depth = _depth(params, default=spec.depth)
    walked = _walk(env, [statement.id for statement in seeds], spec.edges, depth)
    extra: list[Statement] = []
    seed_ids = {statement.id for statement in seeds}
    rivals, conflicts = _conflicts(env, seed_ids)
    types = _types(params, spec.types)
    for statement in (
        StatementRepo(env).get_statements(n for n in walked if n not in seed_ids).values()
    ):
        if statement.status not in spec.statuses:
            continue
        # A statement in conflict with a seed is shown whatever its type or trust.
        weak = statement.type not in types or statement.trust < spec.min_trust
        if weak and statement.id not in rivals:
            continue
        extra.append(statement)
    # The anchor's own rules come first: a neighbour with higher trust must not push them
    # out of a budget-limited pack.
    ordered = [*_rank(own), *linked, *_rank(named), *_rank(extra)]
    stale = _stale_rules([*contents, *linked, *named])
    pack = _pack(
        env,
        spec,
        Intent.MODIFY,
        ordered,
        budget=budget,
        mining=mining,
        open_conflicts=conflicts,
        stale_on_rules=stale,
        coverage_ids=tuple(statement.id for statement in seeds),
    )
    absence = pack.absence
    if not seeds:
        absence = (*absence, "no rule, constraint or decision on the anchor")
    return Pack(
        plan=pack.plan,
        plan_version=pack.plan_version,
        result_type=pack.result_type,
        sufficiency=pack.sufficiency,
        coverage=pack.coverage,
        mining_completeness=pack.mining_completeness,
        nodes=pack.nodes,
        warnings=(*pack.warnings, *warnings),
        absence=absence,
        withheld=pack.withheld,
        next_steps=pack.next_steps,
    )


def _implemented(
    env: EnvironmentFile,
    spec: PlanSpec,
    params: Mapping[str, str],
    assets: Sequence[Asset],
    symbol: str,
    *,
    exclude: set[str],
) -> list[Statement]:
    """Statements with an ``implemented_in`` edge to the anchor (ADR-039).

    A link that names a symbol serves an anchor on that symbol, on its class or on one of its
    members, and an anchor on the whole file; a link with no symbol serves every anchor in the
    file. Any type is kept, since a document states the path in a fact and the rule beside it
    (ADR-040), unless the caller narrowed ``types``; trust is at least ``cited_min_trust``.
    """
    wanted = _types(params, spec.types)
    types = tuple(StatementType) if len(wanted) == len(spec.types) else wanted
    edges = EdgeRepo(env).edges_to_many([asset.id for asset in assets], [EdgeType.IMPLEMENTED_IN])
    ids = [
        edge.src_id
        for asset in assets
        for edge in edges.get(asset.id, ())
        if edge.src_id not in exclude and _serves(edge.locator, symbol)
    ]
    return [
        statement
        for statement in _canonical(env, list(dict.fromkeys(ids)), types, statuses=spec.statuses)
        if statement.trust >= spec.cited_min_trust and statement.status is StatementStatus.ACTIVE
    ]


def _with_section_mates(
    env: EnvironmentFile, spec: PlanSpec, cited: Sequence[Statement]
) -> list[Statement]:
    """The cited statements that sit beside rules, then those rules a round at a time (ADR-040).

    The rule a paragraph states and the fact that names the file it applies to are two
    statements of one section; only the second names a path. A pack holds a handful of nodes,
    so the citations are ordered by what ``modify`` is for: a statement whose section holds
    rules, constraints or decisions leads, the more the better, then trust. The first
    :data:`_CITED_HEADS` come first, each followed by its nearest rule-bearing mate, then the
    second nearest of each, so one paragraph with many neighbours cannot use up the budget
    before another has brought its rule. The remaining citations follow.
    """
    statement_repo = StatementRepo(env)
    pool = _rank(cited)[:_CITED_POOL]
    mates = statement_repo.row_siblings([item.id for item in pool], per_statement=_CITED_MATES)
    known = {item.id for item in cited}
    found = {
        item.id: item
        for item in _canonical_ids(
            env,
            [
                statement
                for statement in statement_repo.get_statements(
                    other for others in mates.values() for other in others if other not in known
                ).values()
                if statement.status in spec.statuses and statement.trust >= spec.cited_min_trust
            ],
        )
    }

    def ruled(statement: Statement) -> bool:
        return statement.type in spec.types

    def around(item: Statement) -> list[Statement]:
        """Its mates in line order, rule-bearing ones first."""
        near = [found[other] for other in mates.get(item.id, ()) if other in found]
        return sorted(near, key=lambda mate: not ruled(mate))

    weight = {item.id: sum(1 for mate in around(item) if ruled(mate)) for item in pool}
    ranked = sorted(pool, key=lambda item: (not ruled(item), -weight[item.id]))
    heads = ranked[:_CITED_HEADS]
    queues = [around(item) for item in heads]
    out: list[Statement] = []
    taken: set[str] = set()

    def take(statement: Statement) -> None:
        if statement.id not in taken:
            taken.add(statement.id)
            out.append(statement)

    for item, queue in zip(heads, queues, strict=True):
        take(item)
        if queue:
            take(queue[0])
    for turn in range(1, _CITED_MATES):
        for queue in queues:
            if turn < len(queue):
                take(queue[turn])
    tail = [item for item in _rank(cited) if item.id not in taken]
    return [item for item in (*out, *tail) if item.trust >= spec.cited_min_trust]


def _serves(locator: Mapping[str, object] | None, symbol: str) -> bool:
    linked = str((locator or {}).get("symbol", ""))
    if not linked or not symbol:
        return True
    return linked == symbol or linked.startswith(symbol + ".") or symbol.startswith(linked + ".")


def _named_rules(
    env: EnvironmentFile,
    spec: PlanSpec,
    params: Mapping[str, str],
    path: str,
    symbol: str,
    *,
    exclude: set[str],
    members: Sequence[str] = (),
) -> tuple[list[Statement], list[str]]:
    """Rules, constraints and decisions about the concepts the anchor's name states (ADR-033).

    An anchor on a whole file also reads the names of the symbols the file defines (ADR-046).
    """
    matched = anchor_concepts(ConceptRepo(env).list_concepts(), path, symbol, members=members)
    types = _types(params, spec.types)
    found: dict[str, Statement] = {}
    names: list[str] = []
    for concept in matched:
        about = [
            statement
            for statement in _canonical(env, _about(env, concept.id), types, statuses=spec.statuses)
            if statement.trust >= spec.min_trust and statement.id not in exclude
        ]
        if about:
            names.append(concept.name)
        for statement in about:
            found.setdefault(statement.id, statement)
    return list(found.values()), names


def _pack(
    env: EnvironmentFile,
    spec: PlanSpec,
    intent: Intent,
    relevant: Sequence[Statement],
    *,
    budget: int,
    mining: float,
    open_conflicts: int = 0,
    stale_on_rules: int = 0,
    coverage_ids: Sequence[str] | None = None,
    unmined: Sequence[str] = (),
    missing: int = 0,
) -> Pack:
    pool = _canonical_ids(env, relevant) if spec.dedup else list(relevant)

    def build(included: Sequence[Statement], excluded: Sequence[Statement]) -> Pack:
        return _assemble(
            env,
            spec,
            intent,
            included,
            excluded,
            mining=mining,
            open_conflicts=open_conflicts,
            stale_on_rules=stale_on_rules,
            coverage_ids=coverage_ids,
            unmined=unmined,
            pool=pool,
            missing=missing,
        )

    return select_for_budget(pool, budget=budget, max_nodes=spec.max_nodes, build=build)


def _assemble(
    env: EnvironmentFile,
    spec: PlanSpec,
    intent: Intent,
    included: Sequence[Statement],
    excluded: Sequence[Statement],
    *,
    mining: float,
    open_conflicts: int,
    stale_on_rules: int,
    coverage_ids: Sequence[str] | None,
    unmined: Sequence[str],
    pool: Sequence[Statement],
    missing: int = 0,
) -> Pack:
    if coverage_ids is None:
        coverage = (len(included) / len(pool)) if pool else 0.0
    else:
        basis = set(coverage_ids)
        hit = sum(1 for item in included if item.id in basis)
        # ``missing`` counts what was asked about and has no statement at all (ADR-050).
        coverage = (hit / (len(basis) + missing)) if basis else 0.0
    changed = _changed_sources(env, included)
    if intent is Intent.MODIFY:
        stale_on_rules += sum(
            1 for item in included if item.id in changed and item.type in _RULE_TYPES
        )
    min_trust = min((item.trust for item in included), default=0.0)
    dropoff = score_dropoff(included, excluded)
    needs_evidence = any(item.type in spec.types and not item.evidence for item in included)
    sufficiency = compute_sufficiency(
        intent=intent,
        coverage=coverage,
        mining_completeness=mining,
        open_conflicts=open_conflicts,
        stale_on_rules=stale_on_rules,
        needs_evidence=needs_evidence,
        min_trust_delivered=min_trust,
        score_dropoff=dropoff,
    )
    warnings = tuple(f"statement {item.id} is below 0.7" for item in included if item.trust < 0.7)
    warnings += tuple(
        f"statement {item.id}: source changed since mining"
        for item in included
        if item.id in changed
    )
    warnings += tuple(
        f"statement {item.id} is cut to fit the token budget; ctx_get returns it whole"
        for item in included
        if item.text.endswith(TRUNCATED)
    )
    withheld = Withheld(uncompared=len(excluded))
    absence: tuple[str, ...] = ()
    if not pool:
        absence = ("nothing mined for this selection",)
    return Pack(
        plan=spec.name,
        plan_version=spec.version,
        result_type="context",
        sufficiency=sufficiency,
        coverage=coverage,
        mining_completeness=mining,
        nodes=tuple(_node(item) for item in included),
        warnings=warnings,
        absence=absence,
        withheld=withheld,
        unmined=tuple(unmined),
        next_steps=next_steps(intent, sufficiency),
    )


def _empty(
    spec: PlanSpec,
    sufficiency: Sufficiency,
    *,
    mining: float,
    result_type: str = "context",
    absence: tuple[str, ...] = (),
    warnings: tuple[str, ...] = (),
    unmined: Sequence[str] = (),
    form: Mapping[str, object] | None = None,
) -> Pack:
    return Pack(
        plan=spec.name,
        plan_version=spec.version,
        result_type=result_type,
        sufficiency=sufficiency,
        coverage=0.0,
        mining_completeness=mining,
        nodes=(),
        warnings=warnings,
        absence=absence,
        unmined=tuple(unmined),
        next_steps=next_steps(Intent(spec.name), sufficiency),
        form=form,
    )


def _changed_sources(env: EnvironmentFile, statements: Sequence[Statement]) -> frozenset[str]:
    """Ids of statements with evidence on an asset whose local file changed or is gone."""
    asset_ids = {span.asset_id for statement in statements for span in statement.evidence}
    found = AssetRepo(env).get_assets(sorted(asset_ids))
    stale = stale_assets([found[aid] for aid in sorted(found)])
    if not stale:
        return frozenset()
    return frozenset(
        statement.id
        for statement in statements
        if any(span.asset_id in stale for span in statement.evidence)
    )


def _node(statement: Statement) -> PackNode:
    quotes = tuple(span.text for span in statement.evidence if span.text)
    return PackNode(
        id=statement.id,
        type=statement.type.value,
        text=statement.text,
        trust=statement.trust,
        status=statement.status.value,
        evidence=quotes,
        evidence_uri=f"ctx://evidence/{statement.id}",
    )


def _about(env: EnvironmentFile, concept_id: str) -> list[str]:
    return EdgeRepo(env).neighbor_ids_to_many([concept_id], [EdgeType.ABOUT]).get(concept_id, [])


def _canonical(
    env: EnvironmentFile,
    statement_ids: Sequence[str],
    types: Sequence[StatementType],
    *,
    statuses: frozenset[StatementStatus],
) -> list[Statement]:
    found = [
        statement
        for statement in StatementRepo(env).get_statements(statement_ids).values()
        if statement.status in statuses and statement.type in types
    ]
    return _rank(_canonical_ids(env, found))


#: Hits whose table row is expanded, and the cells each may bring (ADR-029).
_ROW_HITS = 3
_ROW_CELLS = 4
#: Symbols of a whole-file anchor read for concept names (ADR-046).
_MAX_MEMBERS = 300
#: Cited statements whose section is brought in for ``modify`` (ADR-040).
_CITED_HEADS = 4
_CITED_POOL = 24
#: Mates read per cited statement; the rule-bearing ones among them are delivered first.
_CITED_MATES = 8


def _with_row_siblings(
    env: EnvironmentFile,
    ordered: Sequence[Statement],
    types: Sequence[StatementType],
    statuses: frozenset[StatementStatus],
) -> list[Statement]:
    """``ordered`` with the other cells of each of the first hits' table rows after it.

    A table row is mined as one statement per cell, so a query that matches the row's label
    cell does not match the cell with the answer. Only the first :data:`_ROW_HITS` hits are
    expanded, by at most :data:`_ROW_CELLS` cells, so a table cannot crowd out the other hits.
    A cell that is itself a hit stays where it is.
    """
    statement_repo = StatementRepo(env)
    head = ordered[:_ROW_HITS]
    siblings = statement_repo.row_siblings([item.id for item in head], per_statement=_ROW_CELLS)
    known = {item.id for item in ordered}
    wanted = [other for item in head for other in siblings.get(item.id, ()) if other not in known]
    cells = {
        item.id: item
        for item in _canonical_ids(
            env,
            [
                found
                for found in statement_repo.get_statements(wanted).values()
                if found.status in statuses and found.type in types
            ],
        )
    }
    out: list[Statement] = []
    for index, item in enumerate(ordered):
        out.append(item)
        if index < _ROW_HITS:
            for other in siblings.get(item.id, ()):
                if other in cells:
                    out.append(cells.pop(other))
    return out


def _canonical_ids(env: EnvironmentFile, statements: Sequence[Statement]) -> list[Statement]:
    duplicates = EdgeRepo(env).neighbor_ids_from_many(
        (statement.id for statement in statements), [EdgeType.DUPLICATE_OF]
    )
    return [statement for statement in statements if statement.id not in duplicates]


def _rank(statements: Sequence[Statement]) -> list[Statement]:
    def key(statement: Statement) -> tuple[float, int, str, str]:
        # Verified by the day: finer than that is the order files were mined in, not recency.
        # The text, not the random id, settles a tie: the same corpus orders the same on every
        # run, however it was mined (ADR-054).
        day = int(statement.verified_at.timestamp() // 86400) if statement.verified_at else 0
        return (-statement.trust, -day, statement.text, statement.id)

    return sorted(statements, key=key)


def _contained(
    contents: Sequence[Statement],
    types: Sequence[StatementType],
    *,
    min_trust: float,
) -> list[Statement]:
    return [
        statement
        for statement in contents
        if statement.status is StatementStatus.ACTIVE
        and statement.type in types
        and statement.trust >= min_trust
    ]


def _contents(env: EnvironmentFile, assets: Sequence[Asset]) -> list[Statement]:
    """Statements the assets contain, per asset in edge order (a repeat appears again)."""
    targets = EdgeRepo(env).neighbor_ids_from_many(
        (asset.id for asset in assets), [EdgeType.CONTAINS]
    )
    order = [dst for asset in assets for dst in targets.get(asset.id, [])]
    found = StatementRepo(env).get_statements(order)
    return [found[sid] for sid in order if sid in found]


def _walk(
    env: EnvironmentFile,
    seeds: Sequence[str],
    edge_types: Sequence[EdgeType],
    depth: int,
) -> list[str]:
    edge_repo = EdgeRepo(env)
    seen = list(dict.fromkeys(seeds))
    known = set(seen)
    frontier = list(seen)
    types = list(edge_types)
    roots = ConceptRepo(env).root_concept_ids()
    for _hop in range(depth):
        nxt: list[str] = []
        expand = [node_id for node_id in frontier if node_id not in roots]
        outgoing = edge_repo.neighbor_ids_from_many(expand, types)
        incoming = edge_repo.neighbor_ids_to_many(expand, types)
        for node_id in expand:
            taken = 0
            for other in outgoing.get(node_id, []) + incoming.get(node_id, []):
                if other in known or other in roots:
                    continue
                known.add(other)
                nxt.append(other)
                taken += 1
                if taken >= 25:
                    break
        frontier = nxt
        seen.extend(nxt)
    return seen


def _stale_rules(contents: Sequence[Statement]) -> int:
    return sum(
        1
        for statement in contents
        if statement.type in _RULE_TYPES and statement.status is StatementStatus.STALE
    )


def _conflicts(env: EnvironmentFile, seeds: set[str]) -> tuple[frozenset[str], int]:
    """Statements joined to a seed by ``conflicts_with`` either way, and seed-to-seed pairs."""
    edge_repo = EdgeRepo(env)
    kinds = [EdgeType.CONFLICTS_WITH]
    outgoing = edge_repo.neighbor_ids_from_many(sorted(seeds), kinds)
    incoming = edge_repo.neighbor_ids_to_many(sorted(seeds), kinds)
    rivals = frozenset(
        [dst for dsts in outgoing.values() for dst in dsts]
        + [src for srcs in incoming.values() for src in srcs]
    )
    pairs = {
        (min(src, dst), max(src, dst))
        for src, dsts in outgoing.items()
        for dst in dsts
        if dst in seeds
    }
    return rivals, len(pairs)


def _symbol_names(asset: Asset) -> set[str]:
    raw = asset.resolver.params.get("symbols")
    if not isinstance(raw, list):
        return set()
    names: set[str] = set()
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            names.add(str(item["name"]))
    return names


def _mining(env: EnvironmentFile, candidates: Sequence[str] = ()) -> float:
    """Mined assets ÷ mined assets plus shallow-index candidates (ADR-009)."""
    stored = AssetRepo(env).count_assets()
    if not candidates:
        return 1.0 if stored else 0.0
    return stored / (stored + len(candidates))


def _name_hits(term: str, paths: Sequence[str]) -> tuple[str, ...]:
    """Unmined paths whose name contains ``term``. ``term`` is not logged."""
    needle = _fold_term(term)
    if len(needle) < 3:
        return ()
    return tuple(path for path in paths if needle in _fold_term(path))


def _fold_term(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    without_marks = "".join(char for char in decomposed if not unicodedata.combining(char))
    return without_marks.casefold()


def _types(
    params: Mapping[str, str], default: tuple[StatementType, ...]
) -> tuple[StatementType, ...]:
    raw = params.get("types", "").strip()
    if not raw:
        return default
    try:
        return tuple(StatementType(part.strip()) for part in raw.split(",") if part.strip())
    except ValueError:
        raise QueryError("CTX-QRY-002") from None


def _depth(params: Mapping[str, str], *, default: int) -> int:
    raw = params.get("max_depth", "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise QueryError("CTX-QRY-002") from None
    if value < 0:
        raise QueryError("CTX-QRY-002")
    return value


def _review_id() -> str:
    return "Q-" + secrets.token_hex(6)
