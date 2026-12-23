"""T0 seed rules from instruction files (docs/v1/09 step 4).

``CLAUDE.md``, ``AGENTS.md`` and files under ``.cursor/rules`` are imported as written.
Only a list item that states a norm (must, should, shall, never, always, require, cannot,
do not, need to / need a) becomes a ``rule``. Other prose stays for the model tier
(docs/v1/19 ``docs-rules`` is ``method: llm``).

Sensitivity handling: list text is user content. Credential-shaped items are counted and
dropped. Nothing is logged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from koku.mining.facts import mined_statement, prepare_asset, value_span
from koku.mining.identity import Resolution
from koku.mining.persist import persist_statements
from koku.mining.secrets import looks_like_secret
from koku.model.enums import AssetKind, EvidenceRole, Sensitivity, StatementType
from koku.model.records import Asset, Statement
from koku.storage.environment import EnvironmentFile

RULE_VERSION = "instruction-rules@1"
_ITEM = re.compile(r"^(?P<indent>[ \t]*)(?:[-*+]|\d+[.)])[ \t]+(?P<body>\S.+)$")
_NORMATIVE = re.compile(
    r"(?i)(?<![a-z])(?:must(?:\s+not)?|should(?:\s+not)?|shall(?:\s+not)?|never|always|"
    r"required|requires|require|cannot|can't|do not|don't|needs?\s+(?:to|an?|the))(?![a-z])"
)


@dataclass(frozen=True, slots=True)
class InstructionMine:
    """One instruction file and the normative list items it yielded."""

    asset: Asset
    statements: tuple[Statement, ...]
    rejected_secret_like: int


def looks_like_instructions(uri: str) -> bool:
    """True for ``CLAUDE.md``, ``AGENTS.md`` and ``.cursor/rules`` files."""
    path = PurePosixPath(uri)
    if path.name.casefold() in {"claude.md", "agents.md"}:
        return True
    parts = [part.casefold() for part in path.parts]
    return ".cursor" in parts and "rules" in parts


def mine_instructions(
    text: str,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str = "en-US",
    source_tier: float = 1.0,
    extracted_at: datetime | None = None,
) -> InstructionMine:
    """Mine normative list items. ``source_tier`` is the tier setup assigned to this source."""
    asset, when = prepare_asset(
        text,
        uri=uri,
        domain=domain,
        sensitivity=sensitivity,
        locale=locale,
        kind=AssetKind.DOC,
        method="instructions",
        rule_version=RULE_VERSION,
        extracted_at=extracted_at,
    )
    statements: list[Statement] = []
    rejected = 0
    for index, (line_no, body) in enumerate(_items(text), start=1):
        if looks_like_secret(body):
            rejected += 1
            continue
        statements.append(
            mined_statement(
                asset=asset,
                type_=StatementType.RULE,
                text=body,
                evidence=(
                    value_span(
                        asset=asset,
                        role=EvidenceRole.VALUE,
                        text=body,
                        locator={"table": "instructions", "row": line_no, "col": index},
                    ),
                ),
                rule_version=RULE_VERSION,
                when=when,
                source_tier=source_tier,
            )
        )
    return InstructionMine(asset=asset, statements=tuple(statements), rejected_secret_like=rejected)


def persist_instructions(env: EnvironmentFile, mine: InstructionMine) -> Resolution:
    """Write one instruction mine, reusing ids this asset already has."""
    return persist_statements(
        env, mine.asset, mine.statements, RULE_VERSION, when=mine.asset.last_seen_at
    )


def _items(text: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        match = _ITEM.match(line.rstrip())
        if match is None:
            continue
        body = re.sub(r"\*+", "", match.group("body")).strip()
        if len(body) < 12 or _NORMATIVE.search(body) is None:
            continue
        found.append((number, body))
    return found
