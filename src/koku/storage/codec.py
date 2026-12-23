"""Row and column codecs for the environment file (docs/v1/03 §12).

Times are naive UTC in ``TIMESTAMP`` columns; ``VARIANT`` columns are read as JSON text and
written as bound JSON text. Nothing here logs content.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from koku.model.enums import (
    AssetFormat,
    AssetKind,
    Certainty,
    EdgeType,
    EvidenceRole,
    Sensitivity,
    StatementStatus,
    StatementType,
)
from koku.model.records import (
    Asset,
    Concept,
    Edge,
    EvidenceSpan,
    Provenance,
    Resolver,
    Statement,
)


def to_db_time(ts: datetime | None) -> datetime | None:
    """Aware datetime -> naive UTC for a ``TIMESTAMP`` column (docs/v1/03 §12)."""
    if ts is None:
        return None
    return ts.astimezone(UTC).replace(tzinfo=None)


def from_db_time(ts: datetime | None) -> datetime | None:
    """Naive UTC ``TIMESTAMP`` -> aware datetime."""
    if ts is None:
        return None
    return ts.replace(tzinfo=UTC)


def utc_text(ts: datetime) -> str:
    """An aware datetime as naive-UTC text that DuckDB casts to ``TIMESTAMP``."""
    return ts.astimezone(UTC).replace(tzinfo=None).isoformat(sep=" ")


def as_mapping(value: object) -> dict[str, str]:
    """Coerce a stored VARIANT into a string map. The values are not logged."""
    raw: object = value
    if isinstance(value, str):
        try:
            raw = json.loads(value)
        except json.JSONDecodeError:
            return {}
    if isinstance(raw, Mapping):
        return {str(key): str(item) for key, item in raw.items()}
    return {}


def json_text(value: object) -> str:
    """Serialize a Python object for a ``VARIANT`` column (bound as JSON text)."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def join_ids(values: Iterable[str]) -> str:
    """Bind a list of ids as one string, split in SQL with ``string_split(?, chr(31))``.

    DuckDB 1.5.6 retries a pandas import for every element of a Python list parameter when
    pandas is absent (about 85 ms per 1,000 ids). Ids are generated and never contain U+001F.
    """
    return "\x1f".join(values)


def statement_params(stmt: Statement) -> list[object]:
    """The bound values of one ``statements`` row, in ``STATEMENT_ROW`` order."""
    prov = stmt.provenance
    return [
        stmt.id,
        stmt.type.value,
        stmt.text,
        stmt.asserted_by,
        stmt.certainty.value,
        stmt.statement_hash,
        stmt.status.value,
        stmt.trust,
        to_db_time(stmt.valid_from),
        to_db_time(stmt.valid_to),
        to_db_time(stmt.verified_at),
        stmt.verified_level,
        stmt.domain,
        stmt.sensitivity.value,
        json_text(
            {
                "rule_version": prov.rule_version,
                "model_digest": prov.model_digest,
                "prompt_version": prov.prompt_version,
                "extracted_at": prov.extracted_at.astimezone(UTC).isoformat(),
                "memo_key": prov.memo_key,
            }
        ),
    ]


def load_json(value: str | None) -> dict[str, Any] | None:
    """A ``::JSON`` VARIANT read; SQL NULL and a stored JSON ``null`` both give ``None``."""
    loaded = json.loads(value) if value is not None else None
    return dict(loaded) if loaded is not None else None


def asset_from_row(row: tuple[Any, ...]) -> Asset:
    """An ``ASSET_SELECT`` row as an :class:`Asset`."""
    resolver = load_json(row[5]) or {}
    return Asset(
        id=row[0],
        uri=row[1],
        kind=AssetKind(row[2]),
        format=AssetFormat(row[3]),
        locale=row[4],
        resolver=Resolver(
            method=str(resolver["method"]),
            params=dict(resolver.get("params") or {}),
            change_signal=resolver.get("change_signal"),
            replayable=bool(resolver.get("replayable", True)),
            volatility=str(resolver.get("volatility", "low")),
        ),
        asset_hash=row[6],
        domain=row[7],
        sensitivity=Sensitivity(row[8]),
        last_seen_at=from_db_time(row[9]) or datetime.now(tz=UTC),
    )


def statement_from_row(row: tuple[Any, ...], spans: Sequence[tuple[Any, ...]]) -> Statement:
    """A ``STATEMENT_SELECT`` row and its evidence rows as a :class:`Statement`."""
    prov = load_json(row[14]) or {}
    return Statement(
        id=row[0],
        type=StatementType(row[1]),
        text=row[2],
        asserted_by=row[3],
        certainty=Certainty(row[4]),
        statement_hash=row[5],
        status=StatementStatus(row[6]),
        trust=float(row[7]),
        valid_from=from_db_time(row[8]),
        valid_to=from_db_time(row[9]),
        verified_at=from_db_time(row[10]),
        verified_level=int(row[11]),
        domain=row[12],
        sensitivity=Sensitivity(row[13]),
        provenance=Provenance(
            rule_version=str(prov["rule_version"]),
            model_digest=str(prov["model_digest"]),
            prompt_version=str(prov["prompt_version"]),
            extracted_at=datetime.fromisoformat(str(prov["extracted_at"])),
            memo_key=str(prov["memo_key"]),
        ),
        evidence=tuple(
            EvidenceSpan(
                role=EvidenceRole(s[0]),
                asset_id=s[1],
                locator=load_json(s[2]) or {},
                hash=s[3],
                text=s[4],
            )
            for s in spans
        ),
    )


def concept_from_row(row: tuple[Any, ...]) -> Concept:
    """A ``CONCEPT_SELECT`` row as a :class:`Concept`."""
    aliases_raw: Mapping[str, Sequence[str]] = load_json(row[2]) or {}
    return Concept(
        id=row[0],
        name=row[1],
        aliases={lang: tuple(names) for lang, names in aliases_raw.items()},
        is_root=bool(row[3]),
        sense_of=None if row[4] is None else str(row[4]),
    )


def edge_from_row(row: tuple[Any, ...]) -> Edge:
    """An ``EDGE_SELECT`` row as an :class:`Edge`."""
    return Edge(
        src_id=row[0],
        dst_id=row[1],
        edge_type=EdgeType(row[2]),
        weight=float(row[3]),
        provenance=row[4],
        locator=load_json(row[5]),
        created_at=from_db_time(row[6]) or datetime.now(tz=UTC),
    )
