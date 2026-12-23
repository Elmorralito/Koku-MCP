"""Write the value, key and derivation of statements (docs/v1/03 §4 groups 1 and 2, ADR-043).

A table cell has its meaning in its row label and column header: the row is what the figure is
about, the header says which figure. The result is a :class:`Extension`: the parsed value, the
key two statements about the same thing share (and its hash), an optional derivation with its
recomputed verdict and an optional scenario.

A figure that does not follow from its inputs makes its statement ``inconsistent``.

Sensitivity handling: quotes and fields are user content read in memory; what is stored is
numbers, folded names and short codes. Nothing is logged.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from koku.mining.values import key_of, parse_value
from koku.model.enums import StatementStatus
from koku.security.trust import refresh_trust
from koku.storage.environment import CellFact, EnvironmentFile
from koku.storage.repos import AssetRepo, StatementRepo


@dataclass(frozen=True, slots=True)
class Extension:
    """What extension groups 1 and 2 add to one statement."""

    value: Mapping[str, object] | None
    key: Mapping[str, object] | None
    key_hash: str | None
    derivation: Mapping[str, object] | None = None
    scenario_id: str | None = None
    scenario_name: str = ""
    inconsistent: bool = False


def cell_extension(cell: CellFact, locale: str) -> Extension | None:
    """The extension of a table cell: row label is the subject, column header the metric."""
    value = parse_value(cell.value, locale)
    if value is None:
        return None
    key, key_hash = key_of(cell.row_label, cell.column_header, period=value.period)
    if not key:
        return None
    return Extension(value.as_dict(), key, key_hash)


def store_extensions(env: EnvironmentFile, rows: Mapping[str, Extension], domain: str) -> list[str]:
    """Write ``rows`` (statement id to extension). Returns the ids marked inconsistent."""
    statement_repo = StatementRepo(env)
    flagged: list[str] = []
    for statement_id, item in rows.items():
        if item.scenario_id:
            statement_repo.upsert_scenario(item.scenario_id, item.scenario_name, domain)
        statement_repo.set_extension(
            statement_id,
            value=item.value,
            key=item.key,
            key_hash=item.key_hash,
            derivation=item.derivation,
            scenario_id=item.scenario_id,
        )
        if item.inconsistent:
            statement_repo.set_status(statement_id, StatementStatus.INCONSISTENT)
            flagged.append(statement_id)
    if flagged:
        refresh_trust(env, flagged)
    return flagged


def enrich_cells(env: EnvironmentFile, statement_ids: Iterable[str]) -> int:
    """Give the table-cell statements among ``statement_ids`` that have no key theirs.

    Returns how many were written. Cells whose value reads as no number or date are left
    alone; they keep comparing by text.
    """
    statement_repo = StatementRepo(env)
    missing = statement_repo.ids_without_key(statement_ids)
    if not missing:
        return 0
    cells = statement_repo.cell_facts(ids=missing)
    assets = AssetRepo(env).get_assets({cell.asset_id for cell in cells})
    rows: dict[str, Extension] = {}
    for cell in cells:
        asset = assets.get(cell.asset_id)
        found = cell_extension(cell, asset.locale if asset is not None else "")
        if found is not None:
            rows[cell.id] = found
    domain = next((asset.domain for asset in assets.values()), "general")
    store_extensions(env, rows, domain)
    return len(rows)
