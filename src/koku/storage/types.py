"""Plain records the environment file returns besides the model's own (docs/v1/04 §5)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class ReviewItem:
    """One review-queue row. ``payload`` may hold ids or paths and is omitted from ``repr``."""

    item_id: str
    kind: str
    payload: dict[str, str]
    severity: str
    request_state: str | None
    created_at: datetime | None = None

    def __repr__(self) -> str:
        return (
            f"ReviewItem(item_id={self.item_id!r}, kind={self.kind!r}, "
            f"request_state={self.request_state!r})"
        )


@dataclass(frozen=True, slots=True)
class StatementKey:
    """The fields layer-3 matching compares. ``text`` is user content and is omitted from repr."""

    id: str
    text: str
    asserted_by: str
    valid_from: datetime | None

    def __repr__(self) -> str:
        return f"StatementKey(id={self.id!r})"


@dataclass(frozen=True, slots=True)
class CellFact:
    """A table-cell statement's structural key and value. Text is omitted from repr."""

    id: str
    asset_id: str
    row_label: str
    column_header: str
    value: str

    def __repr__(self) -> str:
        return f"CellFact(id={self.id!r})"


@dataclass(frozen=True, slots=True)
class Reached:
    """One node reached by :meth:`EnvironmentFile.expand`."""

    node_id: str
    depth: int
    via: str | None
