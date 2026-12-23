"""T0 XLSX miner. The workbook is a zip of XML; Docling and openpyxl are not used.

The first worksheet becomes one fact per body cell, with the same locator shape as CSV.
Sensitivity handling: cell text is user content. Credential-shaped cells are counted and
dropped. Nothing is logged.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, replace
from datetime import datetime
from io import BytesIO
from xml.etree import ElementTree

from koku.mining.csv import cell_statement
from koku.mining.errors import MiningError
from koku.mining.facts import MAX_BYTES, prepare_asset
from koku.mining.headers import clean_headers
from koku.mining.identity import Resolution
from koku.mining.persist import persist_statements
from koku.mining.secrets import looks_like_secret
from koku.model.enums import AssetKind, Sensitivity
from koku.model.hashing import sha256_bytes_hex
from koku.model.records import Asset, Statement
from koku.storage.environment import EnvironmentFile

RULE_VERSION = "xlsx-cells@1"
_CELL_REF = re.compile(r"^([A-Z]+)(\d+)$")


@dataclass(frozen=True, slots=True)
class XlsxMine:
    """One workbook asset and the cell facts from its first sheet."""

    asset: Asset
    statements: tuple[Statement, ...]
    rejected_secret_like: int


def mine_xlsx(
    raw: bytes,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str = "en-US",
    source_tier: float = 1.0,
    extracted_at: datetime | None = None,
) -> XlsxMine:
    """Mine the first worksheet of ``raw``. ``extracted_at`` defaults to now."""
    if len(raw) > MAX_BYTES:
        raise MiningError("CTX-MIN-042", f"asset exceeds {MAX_BYTES} bytes")
    asset, when = prepare_asset(
        uri,
        uri=uri,
        domain=domain,
        sensitivity=sensitivity,
        locale=locale,
        kind=AssetKind.DOC,
        method="xlsx",
        rule_version=RULE_VERSION,
        extracted_at=extracted_at,
    )
    asset = replace(asset, asset_hash=sha256_bytes_hex(raw))
    grid = _first_sheet(raw)
    if not grid:
        return XlsxMine(asset=asset, statements=(), rejected_secret_like=0)
    rejected = 0
    header = grid[0]
    if any(looks_like_secret(cell) for cell in header):
        return XlsxMine(asset=asset, statements=(), rejected_secret_like=rejected + 1)
    header = tuple(clean_headers(header))
    statements: list[Statement] = []
    label_is_column = len(header) > 1
    for row_number, cells in enumerate(grid[1:], start=1):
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
                    table="xlsx",
                    rule_version=RULE_VERSION,
                )
            )
    return XlsxMine(asset=asset, statements=tuple(statements), rejected_secret_like=rejected)


def persist_xlsx(env: EnvironmentFile, mine: XlsxMine) -> Resolution:
    """Write one workbook mine, reusing ids this asset already has."""
    return persist_statements(
        env, mine.asset, mine.statements, RULE_VERSION, when=mine.asset.last_seen_at
    )


def _first_sheet(raw: bytes) -> list[tuple[str, ...]]:
    try:
        archive = zipfile.ZipFile(BytesIO(raw))
    except zipfile.BadZipFile:
        raise MiningError("CTX-MIN-041", "xlsx could not be read") from None
    with archive:
        names = set(archive.namelist())
        shared = _shared_strings(archive, names)
        sheets = sorted(
            name
            for name in names
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
        )
        if not sheets:
            return []
        root = _xml(archive.read(sheets[0]))
    cells: dict[tuple[int, int], str] = {}
    width = 0
    height = 0
    for element in root.iter():
        if _local(element.tag) != "c":
            continue
        ref = element.attrib.get("r", "")
        parsed = _CELL_REF.match(ref)
        if parsed is None:
            continue
        column = _column(parsed.group(1))
        row = int(parsed.group(2)) - 1
        value = _cell_text(element, element.attrib.get("t"), shared)
        cells[(row, column)] = value
        width = max(width, column + 1)
        height = max(height, row + 1)
    grid: list[tuple[str, ...]] = []
    for row in range(height):
        grid.append(tuple(cells.get((row, column), "") for column in range(width)))
    return grid


def _shared_strings(archive: zipfile.ZipFile, names: set[str]) -> list[str]:
    if "xl/sharedStrings.xml" not in names:
        return []
    root = _xml(archive.read("xl/sharedStrings.xml"))
    strings: list[str] = []
    for element in root:
        if _local(element.tag) != "si":
            continue
        parts = [node.text or "" for node in element.iter() if _local(node.tag) == "t"]
        strings.append("".join(parts))
    return strings


def _cell_text(element: ElementTree.Element, kind: str | None, shared: list[str]) -> str:
    if kind == "inlineStr":
        parts = [node.text or "" for node in element.iter() if _local(node.tag) == "t"]
        return "".join(parts).strip()
    value = ""
    for node in element:
        if _local(node.tag) == "v" and node.text:
            value = node.text
            break
    if kind == "s":
        try:
            return shared[int(value)].strip()
        except (ValueError, IndexError):
            return ""
    return value.strip()


def _column(letters: str) -> int:
    number = 0
    for char in letters:
        number = number * 26 + (ord(char) - 64)
    return number - 1


def _xml(raw: bytes) -> ElementTree.Element:
    """Parse workbook XML that declares no document type and no entities."""
    folded = raw.upper()
    if b"<!DOCTYPE" in folded or b"<!ENTITY" in folded:
        raise MiningError("CTX-MIN-041", "xlsx could not be read")
    return ElementTree.fromstring(raw)  # noqa: S314


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]
