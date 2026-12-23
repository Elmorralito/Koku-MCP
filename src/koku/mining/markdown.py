"""T0 markdown miner: headings as a locator index, GFM tables as fact statements.

Phase 1 parses structured sources only (docs/v1/04 §11, docs/v1/19 ``table-cells``). Prose is
not mined here; that is a model tier. Each body cell becomes one ``fact`` with evidence spans
for the value, the row label and the column header (docs/v1/03 §3, §8.1). The parser also
emits the layer-1 ``contains`` edges from the asset to each statement (docs/v1/03 §6: layer 1
is built by parsers). A markdown link becomes ``links_to`` only when the target asset is
already stored.

Sensitivity handling: ``text`` is user content. This module does not log it. Cells that look
like a credential assignment are counted in ``rejected_secret_like`` and do not appear in any
returned statement, edge or heading. ``mine_markdown`` mints fresh ids; ``persist_markdown_mine``
keeps the id of a statement this asset already has (docs/v1/03 §11).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath

from koku.mining.attribution import UNKNOWN_ORIGIN, unstated_origin
from koku.mining.errors import MiningError
from koku.mining.headers import clean_headers
from koku.mining.identity import Resolution
from koku.mining.persist import persist_statements
from koku.mining.secrets import looks_like_secret
from koku.model.enums import (
    AssetFormat,
    AssetKind,
    Certainty,
    EdgeType,
    EvidenceRole,
    Sensitivity,
    StatementType,
)
from koku.model.hashing import memo_key, normalize_text, sha256_hex
from koku.model.ids import asset_id, new_statement_id
from koku.model.records import (
    Asset,
    Edge,
    EvidenceSpan,
    Provenance,
    Resolver,
    Statement,
)
from koku.security.trust import REPORTED_TIER, AuthorKind, compute_trust
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo, EdgeRepo

RULE_VERSION = "markdown-tables@2"
MODEL_DIGEST = "t0"
PROMPT_VERSION = "none"
_MAX_BYTES = 5 * 1024 * 1024

_FENCE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")
_ATX = re.compile(r"^[ ]{0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_SETEXT = re.compile(r"^[ ]{0,3}(=+|-+)[ \t]*$")
_SEPARATOR_CELL = re.compile(r"^:?-{3,}:?$")
_LINK = re.compile(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)\)")


@dataclass(frozen=True, slots=True)
class Heading:
    """One heading. ``path`` is the ancestor titles plus this one, for evidence locators."""

    level: int
    text: str
    line: int
    path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MarkdownMine:
    """Everything a markdown file yields. ``headings`` are an index, not statements."""

    asset: Asset
    headings: tuple[Heading, ...]
    statements: tuple[Statement, ...]
    edges: tuple[Edge, ...]
    links: tuple[tuple[str, str], ...]
    rejected_secret_like: int


def mine_markdown(
    text: str,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str = "en-US",
    source_tier: float = 1.0,
    extracted_at: datetime | None = None,
    asset_hash: str | None = None,
    asset_format: AssetFormat = AssetFormat.SEMI,
    origin: str = "",
) -> MarkdownMine:
    """Mine ``text`` as one asset.

    ``source_tier`` is the tier setup assigned to this source (ADR-008); it is not read from
    the file. ``extracted_at`` defaults to now so tests can pin it. A document converted from a
    binary file (ADR-044) passes the hash of its bytes and ``AssetFormat.BINARY``. ``origin`` is
    the key of a download origin the operating system recorded (ADR-053): a table that says it
    was downloaded is then credited to that origin instead of to an unknown one.
    """
    if not uri.strip() or not domain.strip():
        raise MiningError("CTX-MIN-041", "uri and domain are required")
    raw = text.encode("utf-8")
    if len(raw) > _MAX_BYTES:
        raise MiningError("CTX-MIN-042", f"asset exceeds {_MAX_BYTES} bytes")
    when = extracted_at if extracted_at is not None else datetime.now(tz=UTC)
    if when.tzinfo is None:
        raise MiningError("CTX-MIN-041", "extracted_at must be timezone-aware")

    asset = Asset(
        id=asset_id(uri),
        uri=uri,
        kind=AssetKind.DOC,
        format=asset_format,
        locale=locale,
        resolver=Resolver(method="markdown", params={"parser": RULE_VERSION}),
        asset_hash=asset_hash if asset_hash is not None else sha256_hex(text),
        domain=domain,
        sensitivity=sensitivity,
        last_seen_at=when,
    )
    lines = text.splitlines()
    headings, tables, rejected = _scan(lines)
    statements: list[Statement] = []
    edges: list[Edge] = []
    previous_end = 0
    for table in tables:
        # A table that says it was downloaded, with no origin named, is not the file's own
        # assertion: it is unverified, from an unknown origin (ADR-035).
        unknown = unstated_origin(lines[previous_end : table.header_line - 1])
        previous_end = table.row_lines[-1] if table.row_lines else table.header_line + 1
        for statement in _statements_for_table(
            table,
            asset=asset,
            when=when,
            source_tier=source_tier,
            unknown_origin=unknown,
            credited=origin or UNKNOWN_ORIGIN,
        ):
            statements.append(statement)
            edges.append(
                Edge(
                    asset.id,
                    statement.id,
                    EdgeType.CONTAINS,
                    provenance=RULE_VERSION,
                    created_at=when,
                )
            )
    return MarkdownMine(
        asset=asset,
        headings=tuple(headings),
        statements=tuple(statements),
        edges=tuple(edges),
        links=_links(lines),
        rejected_secret_like=rejected,
    )


def persist_markdown_mine(env: EnvironmentFile, mine: MarkdownMine) -> Resolution:
    """Write one mine result, reusing ids for statements this asset already has.

    Matching follows docs/v1/03 §11 via :func:`koku.mining.identity.resolve_statements`.
    Each write is atomic; the batch is not one transaction (docs/v1/04 §15). ``contains``
    edges are rebuilt for the live ids. Unmatched previous statements of this rule are
    marked stale or superseded and keep their edges.
    """
    resolved = persist_statements(
        env, mine.asset, mine.statements, RULE_VERSION, when=mine.asset.last_seen_at
    )
    _persist_links(env, mine)
    return resolved


def _links(lines: Sequence[str]) -> tuple[tuple[str, str], ...]:
    """Inline links outside fenced blocks. Targets with a scheme or a bare anchor are skipped."""
    found: list[tuple[str, str]] = []
    fence: str | None = None
    for line in lines:
        marker = _fence_marker(line)
        if marker is not None:
            fence = None if fence == marker else marker if fence is None else fence
            continue
        if fence is not None:
            continue
        for match in _LINK.finditer(line):
            target = match.group(2)
            if "://" in target or target.startswith("#"):
                continue
            path = target.split("#", 1)[0].split("?", 1)[0]
            if path:
                found.append((match.group(1), path))
    return tuple(found)


def _persist_links(env: EnvironmentFile, mine: MarkdownMine) -> None:
    """``links_to`` from this asset to a target that is already stored. Nothing is logged."""
    for _label, target in mine.links:
        other = _find_link_target(env, mine.asset.uri, target)
        if other is None or other.id == mine.asset.id:
            continue
        EdgeRepo(env).add_edge(
            Edge(
                mine.asset.id,
                other.id,
                EdgeType.LINKS_TO,
                provenance="markdown-links@1",
                locator={"target": target},
                created_at=mine.asset.last_seen_at,
            )
        )


def _find_link_target(env: EnvironmentFile, source_uri: str, target: str) -> Asset | None:
    for candidate in _link_candidates(source_uri, target):
        found = AssetRepo(env).find_asset_by_uri(candidate)
        if found is not None:
            return found
    return None


def _link_candidates(source_uri: str, target: str) -> tuple[str, ...]:
    parent = PurePosixPath(source_uri).parent
    joined = target if str(parent) in ("", ".") else f"{parent}/{target}"
    ordered = (target, _posix_norm(joined))
    seen: list[str] = []
    for item in ordered:
        if item and item not in seen:
            seen.append(item)
    return tuple(seen)


def _posix_norm(path: str) -> str:
    absolute = path.startswith("/")
    parts: list[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == ".." and parts:
            parts.pop()
            continue
        if part == "..":
            continue
        parts.append(part)
    normalized = "/".join(parts)
    return f"/{normalized}" if absolute else normalized


@dataclass(frozen=True, slots=True)
class _Table:
    index: int
    name: str
    heading_path: tuple[str, ...]
    header: tuple[str, ...]
    header_line: int
    rows: tuple[tuple[str, ...], ...]
    row_lines: tuple[int, ...]


def _scan(lines: Sequence[str]) -> tuple[list[Heading], list[_Table], int]:
    headings: list[Heading] = []
    tables: list[_Table] = []
    stack: list[tuple[int, str]] = []
    rejected = 0
    fence: str | None = None
    index = 0
    while index < len(lines):
        line = lines[index]
        marker = _fence_marker(line)
        if fence is not None:
            if marker == fence:
                fence = None
            index += 1
            continue
        if marker is not None:
            fence = marker
            index += 1
            continue
        atx = _ATX.match(line)
        if atx:
            _push_heading(
                headings, stack, level=len(atx.group(1)), text=atx.group(2).strip(), line=index + 1
            )
            index += 1
            continue
        if _opens_table(lines, index):
            table, index, skipped = _read_table(
                lines, index, len(tables) + 1, tuple(title for _, title in stack)
            )
            if table is not None:
                tables.append(table)
            rejected += skipped
            continue
        if _opens_setext(lines, index):
            level = 1 if lines[index + 1].strip().startswith("=") else 2
            _push_heading(headings, stack, level=level, text=line.strip(), line=index + 1)
            index += 2
            continue
        index += 1
    return headings, tables, rejected


def _push_heading(
    headings: list[Heading], stack: list[tuple[int, str]], *, level: int, text: str, line: int
) -> None:
    while stack and stack[-1][0] >= level:
        stack.pop()
    stack.append((level, text))
    headings.append(
        Heading(level=level, text=text, line=line, path=tuple(title for _, title in stack))
    )


def _fence_marker(line: str) -> str | None:
    match = _FENCE.match(line)
    if match is None:
        return None
    return match.group(1)[0]


def _split_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_separator(line: str) -> bool:
    cells = _split_row(line)
    return bool(cells) and all(_SEPARATOR_CELL.match(cell) for cell in cells)


def _opens_table(lines: Sequence[str], index: int) -> bool:
    if index + 1 >= len(lines) or "|" not in lines[index]:
        return False
    return _is_separator(lines[index + 1])


def _opens_setext(lines: Sequence[str], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    title = lines[index].strip()
    if not title or title.startswith(("#", "|", ">", "-")) or "|" in title:
        return False
    underline = lines[index + 1]
    return bool(_SETEXT.match(underline) and len(underline.strip()) >= 3)


def _read_table(
    lines: Sequence[str], index: int, table_index: int, heading_path: tuple[str, ...]
) -> tuple[_Table | None, int, int]:
    header = tuple(_split_row(lines[index]))
    header_line = index + 1
    cursor = index + 2
    rows: list[tuple[str, ...]] = []
    row_lines: list[int] = []
    rejected = 0
    while cursor < len(lines):
        body = lines[cursor]
        if not body.strip() or _ATX.match(body) or _FENCE.match(body):
            break
        if "|" not in body:
            break
        cells = tuple(_split_row(body))
        if any(looks_like_secret(cell) for cell in cells):
            rejected += 1
            cursor += 1
            continue
        rows.append(cells)
        row_lines.append(cursor + 1)
        cursor += 1
    if any(looks_like_secret(cell) for cell in header):
        return None, cursor, rejected + 1
    name = heading_path[-1] if heading_path else f"table {table_index}"
    table = _Table(
        index=table_index,
        name=name,
        heading_path=heading_path,
        header=tuple(clean_headers(header)),
        header_line=header_line,
        rows=tuple(rows),
        row_lines=tuple(row_lines),
    )
    return table, cursor, rejected


def _statements_for_table(
    table: _Table,
    *,
    asset: Asset,
    when: datetime,
    source_tier: float,
    unknown_origin: bool = False,
    credited: str = UNKNOWN_ORIGIN,
) -> list[Statement]:
    trust = compute_trust(
        source_tier=source_tier,
        asserter_tier=REPORTED_TIER if unknown_origin else None,
        author_kind=AuthorKind.HUMAN,
        verification=1.0,
    )
    statements: list[Statement] = []
    label_is_column = len(table.header) > 1
    for row_number, (cells, line) in enumerate(
        zip(table.rows, table.row_lines, strict=True), start=1
    ):
        label = cells[0] if label_is_column and cells else str(row_number)
        value_start = 1 if label_is_column else 0
        for column in range(value_start, len(table.header)):
            value = cells[column] if column < len(cells) else ""
            if not value:
                continue
            header = table.header[column] or f"col {column + 1}"
            statements.append(
                _cell_statement(
                    asset=asset,
                    table=table,
                    header=header,
                    label=label,
                    value=value,
                    line=line,
                    row_number=row_number,
                    when=when,
                    trust=trust,
                    unknown_origin=unknown_origin,
                    credited=credited,
                )
            )
    return statements


def _cell_statement(
    *,
    asset: Asset,
    table: _Table,
    header: str,
    label: str,
    value: str,
    line: int,
    row_number: int,
    when: datetime,
    trust: float,
    unknown_origin: bool,
    credited: str,
) -> Statement:
    text = normalize_text(f"{label} / {header}: {value}")
    span_hash = sha256_hex(value)
    base_locator: dict[str, object] = {
        "table": table.name,
        "table_index": table.index,
        "heading_path": list(table.heading_path),
        "row": row_number,
        "line": line,
    }
    evidence = [
        EvidenceSpan(
            role=EvidenceRole.VALUE,
            asset_id=asset.id,
            locator={**base_locator, "col": header},
            hash=span_hash,
            text=value,
        ),
        EvidenceSpan(
            role=EvidenceRole.COLUMN_HEADER,
            asset_id=asset.id,
            locator={**base_locator, "col": header, "row": 0, "line": table.header_line},
            hash=sha256_hex(header),
            text=header,
        ),
    ]
    if label != str(row_number):
        evidence.insert(
            1,
            EvidenceSpan(
                role=EvidenceRole.ROW_LABEL,
                asset_id=asset.id,
                locator={**base_locator, "col": table.header[0]},
                hash=sha256_hex(label),
                text=label,
            ),
        )
    return Statement(
        id=new_statement_id(),
        type=StatementType.FACT,
        text=text,
        asserted_by=f"E:{credited}" if unknown_origin else f"E:{asset.id}",
        certainty=Certainty.UNVERIFIED if unknown_origin else Certainty.ASSERTED,
        evidence=tuple(evidence),
        domain=asset.domain,
        sensitivity=asset.sensitivity,
        provenance=Provenance(
            rule_version=RULE_VERSION,
            model_digest=MODEL_DIGEST,
            prompt_version=PROMPT_VERSION,
            extracted_at=when,
            memo_key=memo_key(
                span_hash=span_hash,
                rule_version=RULE_VERSION,
                model_digest=MODEL_DIGEST,
                prompt_version=PROMPT_VERSION,
            ),
        ),
        trust=trust,
        verified_at=when,
        verified_level=2,
    )
