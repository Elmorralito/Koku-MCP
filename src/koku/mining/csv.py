"""T0 CSV miner: one fact per body cell, same locator shape as markdown tables.

XLSX lives in :mod:`koku.mining.xlsx` and reuses this locator shape.
Sensitivity handling: cell text is user content. Credential-shaped cells are counted in
``rejected_secret_like`` and do not appear in any returned statement. Nothing is logged.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime
from io import StringIO

from koku.mining.errors import MiningError
from koku.mining.facts import mined_statement, prepare_asset, value_span
from koku.mining.headers import clean_headers
from koku.mining.identity import Resolution
from koku.mining.persist import persist_statements
from koku.mining.secrets import looks_like_secret
from koku.model.enums import AssetKind, EvidenceRole, Sensitivity, StatementType
from koku.model.records import Asset, EvidenceSpan, Statement
from koku.storage.environment import EnvironmentFile

RULE_VERSION = "csv-cells@1"


@dataclass(frozen=True, slots=True)
class CsvMine:
    """One CSV asset and the cell facts it yielded."""

    asset: Asset
    statements: tuple[Statement, ...]
    rejected_secret_like: int


def mine_csv(
    text: str,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str = "en-US",
    source_tier: float = 1.0,
    extracted_at: datetime | None = None,
) -> CsvMine:
    """Mine ``text`` as one CSV asset. ``extracted_at`` defaults to now so tests can pin it."""
    asset, when = prepare_asset(
        text,
        uri=uri,
        domain=domain,
        sensitivity=sensitivity,
        locale=locale,
        kind=AssetKind.DOC,
        method="csv",
        rule_version=RULE_VERSION,
        extracted_at=extracted_at,
    )
    try:
        rows = [
            tuple(cell.strip() for cell in row)
            for row in csv.reader(StringIO(text, newline=""))
            if any(cell.strip() for cell in row)
        ]
    except csv.Error:
        raise MiningError("CTX-MIN-041", "csv could not be read") from None
    if not rows:
        return CsvMine(asset=asset, statements=(), rejected_secret_like=0)
    header = rows[0]
    if any(looks_like_secret(cell) for cell in header):
        return CsvMine(asset=asset, statements=(), rejected_secret_like=1)
    header = tuple(clean_headers(header))
    statements: list[Statement] = []
    rejected = 0
    label_is_column = len(header) > 1
    for row_number, cells in enumerate(rows[1:], start=1):
        if any(looks_like_secret(cell) for cell in cells):
            rejected += 1
            continue
        label = cells[0] if label_is_column and cells else str(row_number)
        value_start = 1 if label_is_column else 0
        for column in range(value_start, len(header)):
            value = cells[column] if column < len(cells) else ""
            if not value:
                continue
            column_header = header[column] or f"col {column + 1}"
            statements.append(
                cell_statement(
                    asset=asset,
                    header=column_header,
                    label=label,
                    value=value,
                    row_number=row_number,
                    label_is_column=label_is_column,
                    when=when,
                    source_tier=source_tier,
                    first_header=header[0] if header else "",
                )
            )
    return CsvMine(asset=asset, statements=tuple(statements), rejected_secret_like=rejected)


def persist_csv(env: EnvironmentFile, mine: CsvMine) -> Resolution:
    """Write one CSV mine, reusing ids this asset already has."""
    return persist_statements(
        env, mine.asset, mine.statements, RULE_VERSION, when=mine.asset.last_seen_at
    )


def cell_statement(
    *,
    asset: Asset,
    header: str,
    label: str,
    value: str,
    row_number: int,
    label_is_column: bool,
    when: datetime,
    source_tier: float,
    first_header: str,
    table: str = "csv",
    rule_version: str = RULE_VERSION,
) -> Statement:
    """One cell fact. ``value`` is user content and is not logged."""
    base: dict[str, object] = {"table": table, "table_index": 1, "row": row_number}
    evidence: list[EvidenceSpan] = [
        value_span(
            asset=asset,
            role=EvidenceRole.VALUE,
            text=value,
            locator={**base, "col": header},
        )
    ]
    if label_is_column and label != str(row_number):
        evidence.append(
            value_span(
                asset=asset,
                role=EvidenceRole.ROW_LABEL,
                text=label,
                locator={**base, "col": first_header},
            )
        )
    evidence.append(
        value_span(
            asset=asset,
            role=EvidenceRole.COLUMN_HEADER,
            text=header,
            locator={**base, "col": header, "row": 0},
        )
    )
    return mined_statement(
        asset=asset,
        type_=StatementType.FACT,
        text=f"{label} / {header}: {value}",
        evidence=tuple(evidence),
        rule_version=rule_version,
        when=when,
        source_tier=source_tier,
    )
