"""T0 ``CODEOWNERS`` facts (docs/v1/09 step 4).

Each ownership rule becomes one ``fact``. Comments and blank lines are skipped. Ownership
edges (``owns``) are extension group 4 and are not written here.

Sensitivity handling: patterns and owner names are user content. Credential-shaped lines
are counted and dropped. Nothing is logged.
"""

from __future__ import annotations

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

RULE_VERSION = "codeowners@1"


@dataclass(frozen=True, slots=True)
class CodeownersMine:
    """One CODEOWNERS asset and the ownership facts it yielded."""

    asset: Asset
    statements: tuple[Statement, ...]
    rejected_secret_like: int


def looks_like_codeowners(uri: str) -> bool:
    """True when the file name is ``CODEOWNERS``."""
    return PurePosixPath(uri).name == "CODEOWNERS"


def mine_codeowners(
    text: str,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str = "en-US",
    source_tier: float = 1.0,
    extracted_at: datetime | None = None,
) -> CodeownersMine:
    """Mine ownership lines. ``source_tier`` is the tier setup assigned to this source."""
    asset, when = prepare_asset(
        text,
        uri=uri,
        domain=domain,
        sensitivity=sensitivity,
        locale=locale,
        kind=AssetKind.CONFIG,
        method="codeowners",
        rule_version=RULE_VERSION,
        extracted_at=extracted_at,
    )
    statements: list[Statement] = []
    rejected = 0
    for index, (pattern, owners, raw) in enumerate(_rules(text), start=1):
        rendered = f"{pattern} is owned by {owners}"
        if looks_like_secret(rendered) or looks_like_secret(raw):
            rejected += 1
            continue
        statements.append(
            mined_statement(
                asset=asset,
                type_=StatementType.FACT,
                text=rendered,
                evidence=(
                    value_span(
                        asset=asset,
                        role=EvidenceRole.VALUE,
                        text=raw,
                        locator={"table": "codeowners", "row": index, "col": "owners"},
                    ),
                ),
                rule_version=RULE_VERSION,
                when=when,
                source_tier=source_tier,
            )
        )
    return CodeownersMine(asset=asset, statements=tuple(statements), rejected_secret_like=rejected)


def persist_codeowners(env: EnvironmentFile, mine: CodeownersMine) -> Resolution:
    """Write one CODEOWNERS mine, reusing ids this asset already has."""
    return persist_statements(
        env, mine.asset, mine.statements, RULE_VERSION, when=mine.asset.last_seen_at
    )


def _rules(text: str) -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    for line in text.splitlines():
        raw = line.split("#", 1)[0].strip()
        if not raw:
            continue
        parts = raw.split()
        if len(parts) < 2:
            continue
        pattern, owners = parts[0], " ".join(parts[1:])
        if owners.startswith("@"):
            found.append((pattern, owners, raw))
    return found
