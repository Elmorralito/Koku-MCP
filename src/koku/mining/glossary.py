"""T0 glossary miner: concept hubs and definition statements (docs/v1/09 step 4, docs/v1/19).

A file is a glossary when its name contains ``glossary`` or its first heading is
``Glossary``. Each term becomes a concept (aliases in parentheses) and one ``definition``
whose text names the term, so layer-2 ``about`` edges can attach. Prose outside these
shapes is left for a model tier.

Sensitivity handling: term and definition text are user content. They are stored and not
logged. Credential-shaped lines are counted and dropped.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from koku.mining.facts import mined_statement, prepare_asset, value_span
from koku.mining.identity import Resolution
from koku.mining.persist import persist_concepts, persist_statements
from koku.mining.quotes import plain
from koku.mining.secrets import looks_like_secret
from koku.mining.settings import concept_overrides
from koku.model.enums import AssetKind, EvidenceRole, Sensitivity, StatementType
from koku.model.ids import concept_id, sense_id
from koku.model.records import Asset, Concept, Statement
from koku.storage.environment import EnvironmentFile

RULE_VERSION = "glossary-terms@3"
_TITLE = frozenset({"glossary", "glosario"})
_TERM_HEADER = frozenset({"term", "name", "concept", "termino", "término"})
_DEF_HEADER = frozenset({"definition", "meaning", "description", "definicion", "definición"})
_ALIAS_HEADER = frozenset({"alias", "aliases", "also"})
#: ADR-031: a definition that opens with one of these (folded) names everything, so a concept
#: so defined is a generic hub and a root. Spanish, English, French, German, Italian, Portuguese.
_UNIVERSAL = (
    "cualquier cosa",
    "todo lo que",
    "todo aquello que",
    "anything",
    "everything",
    "whatever",
    "all that",
    "tout ce qui",
    "n'importe quoi",
    "alles was",
    "alles, was",
    "qualsiasi cosa",
    "tutto cio che",
    "qualquer coisa",
    "tudo o que",
)
_LEADING_ARTICLE = re.compile(r"^(?:el|la|lo|the|le|la|les|der|die|das|il|o|a)\s+")
_SEP = r"[:\-\u2014\u2013]"
_BOLD = re.compile(
    rf"^\*\*(?P<term>[^*]+)\*\*(?:\s*\((?P<aliases>[^)]+)\))?\s*{_SEP}\s*(?P<body>.+)$"
)
_HEADING = re.compile(r"^(#{1,6})[ \t]+(?P<body>.+?)[ \t]*#*[ \t]*$")
_TERM_LINE = re.compile(rf"^(?P<term>[^:|#`][^:]{{1,80}}?)\s*{_SEP}\s+(?P<body>\S.+)$")


@dataclass(frozen=True, slots=True)
class GlossaryMine:
    """One glossary asset, its concepts and its definition statements."""

    asset: Asset
    concepts: tuple[Concept, ...]
    statements: tuple[Statement, ...]
    rejected_secret_like: int


def looks_like_glossary(text: str, uri: str) -> bool:
    """True when ``uri`` or the first heading names a glossary."""
    if "glossary" in PurePosixPath(uri).stem.casefold():
        return True
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        heading = _HEADING.match(stripped)
        title = heading.group("body") if heading else stripped
        return title.strip().casefold() in _TITLE
    return False


def mine_glossary(
    text: str,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str = "en-US",
    source_tier: float = 1.0,
    extracted_at: datetime | None = None,
) -> GlossaryMine:
    """Mine glossary terms. ``source_tier`` is the tier setup assigned to this source."""
    asset, when = prepare_asset(
        text,
        uri=uri,
        domain=domain,
        sensitivity=sensitivity,
        locale=locale,
        kind=AssetKind.DOC,
        method="glossary",
        rule_version=RULE_VERSION,
        extracted_at=extracted_at,
    )
    concepts: list[Concept] = []
    statements: list[Statement] = []
    rejected = 0
    roots, keep = concept_overrides(uri)
    groups: dict[str, list[_Entry]] = {}
    for index, entry in enumerate(_entries(text), start=1):
        if any(looks_like_secret(part) for part in (entry.term, entry.definition, entry.quote)):
            rejected += 1
            continue
        try:
            cid = concept_id(entry.term)
        except ValueError:
            continue
        group = groups.setdefault(cid, [])
        folded = plain(entry.definition)
        if any(plain(other.definition) == folded for other in group):
            continue
        group.append(dataclasses.replace(entry, row=index))
    for cid, group in groups.items():
        first = group[0]
        hubs = [_is_hub(item, roots, keep) for item in group]
        aliases = tuple(dict.fromkeys(name for item in group for name in item.aliases))
        concepts.append(
            Concept(id=cid, name=first.term, aliases={locale: aliases}, is_root=all(hubs))
        )
        sensed = len(group) > 1
        taken: set[str] = set()
        for number, item in enumerate(group, start=1):
            label = _label(item, number) if sensed else ""
            sid = _free_sense(cid, label, taken) if sensed else ""
            if sensed:
                taken.add(sid)
                concepts.append(
                    Concept(id=sid, name=item.term, aliases={locale: aliases}, sense_of=cid)
                )
            statements.append(
                _definition(asset, item, label=label, sense=sid, when=when, source_tier=source_tier)
            )
    return GlossaryMine(
        asset=asset,
        concepts=tuple(concepts),
        statements=tuple(statements),
        rejected_secret_like=rejected,
    )


@dataclass(frozen=True, slots=True)
class _Entry:
    """One glossary entry as found in the text."""

    term: str
    aliases: tuple[str, ...]
    definition: str
    quote: str
    line: int
    section: str
    row: int = 0


def _is_hub(item: _Entry, roots: Collection[str], keep: Collection[str]) -> bool:
    named = plain(item.term)
    return named in roots or (named not in keep and names_everything(item.definition))


def _label(item: _Entry, number: int) -> str:
    """The words that tell the meanings of one term apart: its section, else its number."""
    return item.section or f"meaning {number}"


def _free_sense(parent: str, label: str, taken: set[str]) -> str:
    """A sense id for ``label`` that no sibling uses yet."""
    try:
        base = sense_id(parent, label)
    except ValueError:
        base = sense_id(parent, "meaning")
    candidate, number = base, 2
    while candidate in taken:
        candidate = f"{base}-{number}"
        number += 1
    return candidate


def _definition(
    asset: Asset,
    item: _Entry,
    *,
    label: str,
    sense: str,
    when: datetime,
    source_tier: float,
) -> Statement:
    """The ``definition`` statement of one entry; a sense's text carries its label."""
    if sense:
        body = f"{item.term} ({label}): {item.definition}"
    elif item.term.casefold() in item.definition.casefold():
        body = item.definition
    else:
        body = f"{item.term}: {item.definition}"
    locator: dict[str, object] = {"table": "glossary", "row": item.row, "col": "definition"}
    if sense:
        locator["sense"] = sense
    return mined_statement(
        asset=asset,
        type_=StatementType.DEFINITION,
        text=body,
        evidence=(
            value_span(asset=asset, role=EvidenceRole.DEFINITION, text=item.quote, locator=locator),
        ),
        rule_version=RULE_VERSION,
        when=when,
        source_tier=source_tier,
    )


def names_everything(definition: str) -> bool:
    """The definition opens by naming everything ("anything the network offers", ADR-031)."""
    text = _LEADING_ARTICLE.sub("", plain(definition))
    return any(text.startswith(cue) for cue in _UNIVERSAL)


def persist_glossary(env: EnvironmentFile, mine: GlossaryMine) -> Resolution:
    """Write one glossary, reusing statement ids and merging aliases onto existing concepts."""
    resolved = persist_statements(
        env, mine.asset, mine.statements, RULE_VERSION, when=mine.asset.last_seen_at
    )
    persist_concepts(env, mine.concepts)
    return resolved


def _entries(text: str) -> list[_Entry]:
    lines = text.splitlines()
    found = [*_tables(lines), *_lines(lines)]
    return [
        _Entry(term, aliases, body, quote, line, _section(lines, line))
        for term, aliases, body, quote, line in found
    ]


def _section(lines: list[str], at: int) -> str:
    """The nearest heading above line ``at`` that encloses it; the glossary title is skipped."""
    own = _HEADING.match(lines[at].strip())
    below = len(own.group(1)) if own else 7
    for line in reversed(lines[:at]):
        heading = _HEADING.match(line.strip())
        if heading is None or len(heading.group(1)) >= below:
            continue
        name = heading.group("body").strip()
        if name.casefold() not in _TITLE:
            return name
    return ""


_Found = tuple[str, tuple[str, ...], str, str, int]


def _lines(lines: list[str]) -> list[_Found]:
    found: list[_Found] = []
    index = 0
    while index < len(lines):
        raw = lines[index].strip()
        bold = _BOLD.match(raw)
        if bold:
            term, aliases = _split_term(bold.group("term"), bold.group("aliases"))
            body = bold.group("body").strip()
            if _usable(term, body):
                found.append((term, aliases, body, raw, index))
            index += 1
            continue
        heading = _HEADING.match(raw)
        if heading and heading.group("body").strip().casefold() not in _TITLE:
            term, aliases = _split_term(heading.group("body"), None)
            body, quote = _following_paragraph(lines, index + 1)
            if _usable(term, body) and not _is_section(body):
                found.append((term, aliases, body, quote or raw, index))
            index += 1
            continue
        plain_line = _TERM_LINE.match(raw)
        if plain_line and not raw.startswith("|"):
            term, aliases = _split_term(plain_line.group("term"), None)
            body = plain_line.group("body").strip()
            if _usable(term, body):
                found.append((term, aliases, body, raw, index))
        index += 1
    return found


def _is_section(paragraph: str) -> bool:
    """A heading over entries ("Finance" over ``**Close** - ...``) groups terms; it is not one."""
    first = paragraph.strip()
    return bool(_BOLD.match(first) or _TERM_LINE.match(first))


def _following_paragraph(lines: list[str], start: int) -> tuple[str, str]:
    chunk: list[str] = []
    for line in lines[start:]:
        stripped = line.strip()
        if not stripped:
            if chunk:
                break
            continue
        if _HEADING.match(stripped) or stripped.startswith("|"):
            break
        chunk.append(stripped)
    text = " ".join(chunk).strip()
    return text, text


def _tables(lines: list[str]) -> list[_Found]:
    found: list[_Found] = []
    index = 0
    while index < len(lines) - 1:
        header = _cells(lines[index])
        if header and _is_separator(lines[index + 1]):
            columns = _columns(header)
            if columns is not None:
                term_at, def_at, alias_at = columns
                row = index + 2
                while row < len(lines) and _cells(lines[row]):
                    cells = _cells(lines[row])
                    if cells and max(term_at, def_at) < len(cells):
                        term, aliases = _split_term(cells[term_at], None)
                        if alias_at is not None and alias_at < len(cells):
                            aliases = (*aliases, *_alias_list(cells[alias_at]))
                        body = cells[def_at].strip()
                        if _usable(term, body):
                            found.append((term, aliases, body, lines[row].strip(), row))
                    row += 1
                index = row
                continue
        index += 1
    return found


def _columns(header: list[str]) -> tuple[int, int, int | None] | None:
    folded = [cell.casefold().strip() for cell in header]
    term_at = next((i for i, cell in enumerate(folded) if cell in _TERM_HEADER), None)
    def_at = next((i for i, cell in enumerate(folded) if cell in _DEF_HEADER), None)
    if term_at is None or def_at is None:
        return None
    alias_at = next((i for i, cell in enumerate(folded) if cell in _ALIAS_HEADER), None)
    return term_at, def_at, alias_at


def _cells(line: str) -> list[str]:
    stripped = line.strip()
    if not stripped.startswith("|"):
        return []
    return [cell.strip() for cell in stripped.strip("|").split("|")]


def _is_separator(line: str) -> bool:
    cells = _cells(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) for cell in cells)


def _split_term(term: str, aliases: str | None) -> tuple[str, tuple[str, ...]]:
    match = re.match(r"^(?P<name>.+?)\s*\((?P<aliases>[^)]+)\)\s*$", term.strip())
    name = match.group("name").strip() if match else term.strip().strip("*").strip()
    extra = match.group("aliases") if match else aliases
    return name, _alias_list(extra)


def _alias_list(text: str | None) -> tuple[str, ...]:
    if not text:
        return ()
    names = [part.strip() for part in re.split(r"[,;/]", text) if part.strip()]
    return tuple(dict.fromkeys(names))


def _usable(term: str, body: str) -> bool:
    folded = term.casefold().strip()
    return folded not in _TITLE and len(folded) >= 3 and bool(body.strip())
