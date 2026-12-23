"""Identity resolution on re-mine (docs/v1/03 §11).

A candidate is matched to an existing statement of the same asset and type, in order:

1. Same structural locator and same normalized subject. The locator is the value span's
   ``table_index``, ``row`` and ``col``. ``key_hash`` is extension group 1 and is not consulted.
2. Same ``statement_hash``.
3. Value-span text overlap ≥ 0.8 (``SequenceMatcher`` ratio).

A match keeps the existing id and takes the candidate's text, evidence and verification. An
existing statement that nothing matched becomes ``superseded`` when a newly inserted statement
has the same subject and type, and ``stale`` otherwise.

Workaround, stated: matching does not cross assets. ``translation_of`` / ``rendered_from``
canonicalization from §11 is not applied.

Sensitivity handling: comparison uses statement text and evidence quotes in memory. Results
carry ids and statuses only, and nothing here is logged.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from difflib import SequenceMatcher

from koku.model.enums import EvidenceRole, StatementStatus
from koku.model.hashing import normalize_text
from koku.model.records import EvidenceSpan, Statement

_OVERLAP = 0.8
_LOCATOR = ("table_index", "row", "col")
_REOPENABLE = frozenset({StatementStatus.ACTIVE, StatementStatus.STALE})


@dataclass(frozen=True, slots=True)
class Resolution:
    """What to write. ``live`` keeps or receives an id; the others are status changes."""

    live: tuple[Statement, ...]
    inserted: tuple[str, ...]
    updated: tuple[str, ...]
    stale: tuple[str, ...]
    superseded: tuple[str, ...]


def resolve_statements(
    existing: tuple[Statement, ...] | list[Statement],
    candidates: tuple[Statement, ...] | list[Statement],
) -> Resolution:
    """Match ``candidates`` onto ``existing`` without minting a new id for a known cell."""
    pool = [statement for statement in existing if statement.status in _REOPENABLE]
    keys = _Keys(pool)
    taken: set[str] = set()
    live: list[Statement] = []
    inserted: list[str] = []
    updated: list[str] = []
    for candidate in candidates:
        match = _match(candidate, pool, taken, keys)
        if match is None:
            live.append(candidate)
            inserted.append(candidate.id)
            continue
        taken.add(match.id)
        live.append(_adopt(match, candidate))
        updated.append(match.id)
    inserted_ids = set(inserted)
    inserted_keys = {
        (_asset_of(statement), subject_key(statement), statement.type)
        for statement in live
        if statement.id in inserted_ids
    }
    stale: list[str] = []
    superseded: list[str] = []
    for statement in pool:
        if statement.id in taken:
            continue
        key = (_asset_of(statement), subject_key(statement), statement.type)
        if key in inserted_keys:
            superseded.append(statement.id)
        else:
            stale.append(statement.id)
    return Resolution(
        live=tuple(live),
        inserted=tuple(inserted),
        updated=tuple(updated),
        stale=tuple(stale),
        superseded=tuple(superseded),
    )


def subject_key(statement: Statement) -> str:
    """Normalized subject: row label and column header, else the statement text."""
    label = _span_text(statement, EvidenceRole.ROW_LABEL)
    header = _span_text(statement, EvidenceRole.COLUMN_HEADER)
    parts = [part for part in (label, header) if part]
    raw = " / ".join(parts) if parts else statement.text
    return normalize_text(raw).casefold()


def structural_key(statement: Statement) -> tuple[str, str, object, object, object] | None:
    """Asset, type and the value span's table position. ``None`` when the span has no table."""
    span = _value_span(statement)
    if span is None or any(field not in span.locator for field in _LOCATOR):
        return None
    return (
        span.asset_id,
        statement.type.value,
        span.locator["table_index"],
        span.locator["row"],
        span.locator["col"],
    )


class _Keys:
    """The pool indexed by structural key and subject, and by ``statement_hash``, in pool order."""

    def __init__(self, pool: list[Statement]) -> None:
        self.by_locator: dict[tuple[object, ...], list[Statement]] = {}
        self.by_hash: dict[str, list[Statement]] = {}
        for statement in pool:
            locator = structural_key(statement)
            if locator is not None:
                key = (*locator, subject_key(statement))
                self.by_locator.setdefault(key, []).append(statement)
            self.by_hash.setdefault(statement.statement_hash, []).append(statement)


def _match(
    candidate: Statement, pool: list[Statement], taken: set[str], keys: _Keys
) -> Statement | None:
    locator = structural_key(candidate)
    if locator is not None:
        for statement in keys.by_locator.get((*locator, subject_key(candidate)), ()):
            if statement.id not in taken and statement.type is candidate.type:
                return statement
    for statement in keys.by_hash.get(candidate.statement_hash, ()):
        if (
            statement.id not in taken
            and statement.type is candidate.type
            and _same_asset(statement, candidate)
        ):
            return statement
    best: tuple[float, Statement] | None = None
    for statement in pool:
        if statement.id in taken:
            continue
        if statement.type is not candidate.type or not _same_asset(statement, candidate):
            continue
        ratio = _overlap(statement, candidate)
        if ratio >= _OVERLAP and (best is None or ratio > best[0]):
            best = (ratio, statement)
    return None if best is None else best[1]


def _adopt(existing: Statement, candidate: Statement) -> Statement:
    """Keep ``existing.id`` and its validity window; take the candidate's content."""
    adopted = replace(
        candidate,
        id=existing.id,
        status=StatementStatus.ACTIVE,
        valid_from=existing.valid_from,
        valid_to=existing.valid_to,
        statement_hash="",
    )
    return adopted


def _asset_of(statement: Statement) -> str | None:
    span = _value_span(statement)
    return None if span is None else span.asset_id


def _same_asset(left: Statement, right: Statement) -> bool:
    left_asset = _asset_of(left)
    return left_asset is not None and left_asset == _asset_of(right)


def _overlap(left: Statement, right: Statement) -> float:
    left_text = _span_text(left, EvidenceRole.VALUE)
    right_text = _span_text(right, EvidenceRole.VALUE)
    if not left_text or not right_text:
        return 0.0
    return SequenceMatcher(None, normalize_text(left_text), normalize_text(right_text)).ratio()


def _value_span(statement: Statement) -> EvidenceSpan | None:
    for span in statement.evidence:
        if span.role is EvidenceRole.VALUE:
            return span
    return statement.evidence[0] if statement.evidence else None


def _span_text(statement: Statement, role: EvidenceRole) -> str:
    for span in statement.evidence:
        if span.role is role and span.text:
            return span.text
    return ""
