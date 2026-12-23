"""T0 miner for a templated ADR: Status, Context, Decision and Consequences.

Section names are also read in Spanish, French, Portuguese, German and Italian (P-013).

A file is an ADR when its name starts with ``adr-`` or it has both a Status and a Decision
heading. Other prose is left to a later model tier. Sensitivity handling: section text is
user content and is not logged.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from koku.mining.facts import mined_statement, prepare_asset, value_span
from koku.mining.identity import Resolution
from koku.mining.persist import persist_statements
from koku.model.enums import AssetKind, EvidenceRole, Sensitivity, StatementType
from koku.model.records import Asset, Statement
from koku.storage.environment import EnvironmentFile

RULE_VERSION = "adr-sections@1"
_HEADING = re.compile(r"(?m)^##[ \t]+(.+?)[ \t]*$")
_MINED = {
    "status": StatementType.FACT,
    "context": StatementType.FACT,
    "decision": StatementType.DECISION,
    "consequences": StatementType.DECISION,
}
#: Section names in other languages, folded to the template's four (P-013). Case-folded and
#: accent-free; a name not listed here is an index entry only.
_SECTION_NAMES = {
    "status": "status",
    "estado": "status",
    "statut": "status",
    "stato": "status",
    "context": "context",
    "contexto": "context",
    "contexte": "context",
    "kontext": "context",
    "contesto": "context",
    "decision": "decision",
    "decisao": "decision",
    "entscheidung": "decision",
    "decisione": "decision",
    "consequences": "consequences",
    "consecuencias": "consequences",
    "consequencias": "consequences",
    "konsequenzen": "consequences",
    "conseguenze": "consequences",
}


@dataclass(frozen=True, slots=True)
class AdrMine:
    """One ADR asset and the section statements it yielded."""

    asset: Asset
    statements: tuple[Statement, ...]


def looks_like_adr(text: str, uri: str) -> bool:
    """True for a templated ADR. ``text`` is user content and is not logged."""
    name = PurePosixPath(uri).name.casefold()
    if name.startswith(("adr-", "adr_")):
        return True
    headings = {_section_key(match.group(1)) for match in _HEADING.finditer(text)}
    return "status" in headings and "decision" in headings


def mine_adr(
    text: str,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str = "en-US",
    source_tier: float = 1.0,
    extracted_at: datetime | None = None,
) -> AdrMine:
    """Mine the templated sections of an ADR. Other headings are an index only."""
    asset, when = prepare_asset(
        text,
        uri=uri,
        domain=domain,
        sensitivity=sensitivity,
        locale=locale,
        kind=AssetKind.DOC,
        method="adr",
        rule_version=RULE_VERSION,
        extracted_at=extracted_at,
    )
    statements: list[Statement] = []
    for index, (heading, body) in enumerate(_sections(text), start=1):
        type_ = _MINED.get(_section_key(heading))
        if type_ is None or not body.strip():
            continue
        locator: dict[str, object] = {
            "table": "adr",
            "table_index": 0,
            "row": index,
            "col": heading,
        }
        evidence = (
            value_span(asset=asset, role=EvidenceRole.VALUE, text=body.strip(), locator=locator),
            value_span(
                asset=asset,
                role=EvidenceRole.COLUMN_HEADER,
                text=heading,
                locator={**locator, "row": 0},
            ),
        )
        statements.append(
            mined_statement(
                asset=asset,
                type_=type_,
                text=f"{heading}: {body.strip()}",
                evidence=evidence,
                rule_version=RULE_VERSION,
                when=when,
                source_tier=source_tier,
            )
        )
    return AdrMine(asset=asset, statements=tuple(statements))


def persist_adr(env: EnvironmentFile, mine: AdrMine) -> Resolution:
    """Write one ADR mine, reusing ids this asset already has."""
    return persist_statements(
        env, mine.asset, mine.statements, RULE_VERSION, when=mine.asset.last_seen_at
    )


def _sections(text: str) -> list[tuple[str, str]]:
    matches = list(_HEADING.finditer(text))
    sections: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections.append((match.group(1).strip(), text[start:end].strip()))
    return sections


def _section_key(heading: str) -> str:
    """The template section ``heading`` names, in any listed language, or its folded text."""
    folded = unicodedata.normalize("NFKD", heading.strip().casefold())
    plain = "".join(char for char in folded if not unicodedata.combining(char))
    return _SECTION_NAMES.get(plain, plain)
