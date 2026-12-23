"""Number-sequence fingerprints for layer-1 ``translation_of`` and ``rendered_from``.

Dates are removed before the numbers are read (docs/v1/01 D4a). An ordered overlap of at
least 0.97, and at least four numbers, links the pair. Different locales become
``translation_of`` (the edge runs from the asset whose uri sorts later to the one that sorts
earlier). The same locale
with the same stem and a rendered suffix becomes ``rendered_from``.

Sensitivity handling: statement text is read in memory to extract numbers. The text is
not logged. Edges carry ids and the overlap, never the text.
"""

from __future__ import annotations

import json
import math
import re
import weakref
from bisect import bisect_left, bisect_right, insort
from collections import Counter
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

from koku.model.enums import EdgeType, StatementStatus
from koku.model.records import Asset, Edge
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo, EdgeRepo

PROVENANCE = "number-fingerprint@1"
THRESHOLD = 0.97
_MIN_NUMBERS = 4
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b")
_NUMBER = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_CAP = 200
_DERIVED = frozenset({".html", ".pdf", ".txt"})
_SOURCE = frozenset({".md"})


def number_sequence(text: str) -> tuple[str, ...]:
    """Numbers left after date tokens are removed, in the order they appear.

    ``text`` is user content and is not logged or retained.
    """
    stripped = _DATE.sub(" ", text)
    found = tuple(_NUMBER.findall(stripped)[:_CAP])
    return tuple(item.replace(",", "") for item in found)


def ordered_overlap(left: tuple[str, ...], right: tuple[str, ...]) -> float:
    """Length of the longest common subsequence divided by the longer sequence."""
    if not left or not right:
        return 0.0
    return _lcs(left, right) / max(len(left), len(right))


def link_fingerprints(
    env: EnvironmentFile,
    *,
    asset_ids: Collection[str] | None = None,
    created_at: datetime | None = None,
) -> int:
    """Rebuild fingerprint edges and return how many were written.

    With ``asset_ids``, only pairs that involve those assets are recomputed: their old
    fingerprint edges are deleted and each is compared with every stored asset whose sequence
    length can still reach :data:`THRESHOLD`. Without it, every such pair is. Pairs whose
    number multisets cannot reach the threshold are skipped before the
    longest-common-subsequence step.

    The sequences live in a per-handle index built on the first call, so a sync pass reads
    every asset's numbers once; each call re-reads only the assets it names.
    """
    when = created_at if created_at is not None else datetime.now(tz=UTC)
    changed = None if asset_ids is None else set(asset_ids)
    _delete_fingerprints(env, changed)
    if changed is None:
        _INDEXES.pop(env, None)
        index = _index(env)
        pairs = _all_pairs(index)
    else:
        index = _index(env)
        _refresh(env, index, changed)
        pairs = _changed_pairs(index, changed)
    edges: list[Edge] = []
    for left, right in pairs:
        left_seq = index.sequences[left]
        right_seq = index.sequences[right]
        if not _may_match(left_seq, right_seq, index.counts[left], index.counts[right]):
            continue
        overlap = ordered_overlap(left_seq, right_seq)
        if overlap < THRESHOLD:
            continue
        edge = _edge_for(index.assets[left], index.assets[right], overlap, when)
        if edge is not None:
            edges.append(edge)
    return EdgeRepo(env).add_edges(edges)


@dataclass
class _Index:
    """Assets and number sequences of one open environment file, by sequence length."""

    assets: dict[str, Asset] = field(default_factory=dict)
    sequences: dict[str, tuple[str, ...]] = field(default_factory=dict)
    counts: dict[str, Counter[str]] = field(default_factory=dict)
    by_length: list[tuple[int, str]] = field(default_factory=list)

    def put(self, asset: Asset, sequence: tuple[str, ...]) -> None:
        self.drop(asset.id)
        self.assets[asset.id] = asset
        self.sequences[asset.id] = sequence
        if len(sequence) >= _MIN_NUMBERS:
            self.counts[asset.id] = Counter(sequence)
            insort(self.by_length, (len(sequence), asset.id))

    def drop(self, asset_id: str) -> None:
        self.assets.pop(asset_id, None)
        sequence = self.sequences.pop(asset_id, ())
        if self.counts.pop(asset_id, None) is None:
            return
        entry = (len(sequence), asset_id)
        position = bisect_left(self.by_length, entry)
        if position < len(self.by_length) and self.by_length[position] == entry:
            del self.by_length[position]

    def near(self, length: int) -> list[str]:
        """Ids whose sequence length is within the threshold ratio of ``length`` (a superset)."""
        start = bisect_left(self.by_length, (math.floor(length * THRESHOLD), ""))
        end = bisect_right(self.by_length, (math.ceil(length / THRESHOLD), "\uffff"))
        return [asset_id for _length, asset_id in self.by_length[start:end]]


_INDEXES: weakref.WeakKeyDictionary[EnvironmentFile, _Index] = weakref.WeakKeyDictionary()


def _index(env: EnvironmentFile) -> _Index:
    index = _INDEXES.get(env)
    if index is None:
        index = _Index()
        sequences = _sequences(env)
        for asset in AssetRepo(env).list_assets():
            index.put(asset, sequences.get(asset.id, ()))
        _INDEXES[env] = index
    return index


def _refresh(env: EnvironmentFile, index: _Index, changed: set[str]) -> None:
    sequences = _sequences(env, changed)
    for asset_id in sorted(changed):
        asset = AssetRepo(env).get_asset(asset_id)
        if asset is None:
            index.drop(asset_id)
        else:
            index.put(asset, sequences.get(asset_id, ()))


def _changed_pairs(index: _Index, changed: set[str]) -> Iterator[tuple[str, str]]:
    """Each changed asset against every other one it could match (a changed pair once)."""
    for left in sorted(changed):
        if left not in index.counts:
            continue
        for right in index.near(len(index.sequences[left])):
            if right == left or (right in changed and right < left):
                continue
            yield left, right


def _all_pairs(index: _Index) -> Iterator[tuple[str, str]]:
    ordered = index.by_length
    for position, (length, left) in enumerate(ordered):
        ceiling = math.ceil(length / THRESHOLD)
        for other_length, right in ordered[position + 1 :]:
            if other_length > ceiling:
                break
            yield left, right


def _delete_fingerprints(env: EnvironmentFile, changed: set[str] | None) -> None:
    kinds = [PROVENANCE, EdgeType.TRANSLATION_OF.value, EdgeType.RENDERED_FROM.value]
    if changed is None:
        env.execute("DELETE FROM edges WHERE provenance = ? AND edge_type IN (?, ?)", kinds)
        return
    if not changed:
        return
    joined = "\x1f".join(sorted(changed))
    env.execute(
        """
        DELETE FROM edges WHERE provenance = ? AND edge_type IN (?, ?)
          AND (src_id IN (SELECT unnest(string_split(?, chr(31))))
               OR dst_id IN (SELECT unnest(string_split(?, chr(31)))))
        """,
        [*kinds, joined, joined],
    )


def _may_match(
    left: tuple[str, ...],
    right: tuple[str, ...],
    left_counts: Counter[str],
    right_counts: Counter[str],
) -> bool:
    """False when the pair cannot reach the threshold, without computing the LCS.

    The LCS is at most the shorter sequence and at most the multiset intersection, so both
    bounds must clear the threshold first.
    """
    longer = max(len(left), len(right))
    if longer < _MIN_NUMBERS or min(len(left), len(right)) / longer < THRESHOLD:
        return False
    return sum((left_counts & right_counts).values()) / longer >= THRESHOLD


def _sequences(
    env: EnvironmentFile, asset_ids: Collection[str] | None = None
) -> dict[str, tuple[str, ...]]:
    """Each asset's number sequence (or only ``asset_ids``'): active statements in locator order."""
    sql = """
        SELECT DISTINCT m.asset_id, s.id, s.text, f.locator::JSON
        FROM evidence m
        JOIN statements s ON s.id = m.statement_id
        JOIN evidence f ON f.statement_id = s.id AND f.ordinal = 0
        WHERE s.status = ?
        """
    params: list[object] = [StatementStatus.ACTIVE.value]
    if asset_ids is not None:
        sql += " AND m.asset_id IN (SELECT unnest(string_split(?, chr(31))))"
        params.append("\x1f".join(sorted(asset_ids)))
    rows = env.execute(sql, params).fetchall()
    grouped: dict[str, list[tuple[tuple[int, int, str, str], str]]] = {}
    for asset_id, statement_id, text, locator in rows:
        parsed: object = json.loads(locator) if locator else {}
        fields = parsed if isinstance(parsed, dict) else {}
        grouped.setdefault(asset_id, []).append((_locator_key(fields, statement_id), text))
    return {
        asset_id: number_sequence("\n".join(text for _key, text in sorted(items)))
        for asset_id, items in grouped.items()
    }


def _locator_key(locator: Mapping[str, object], statement_id: str) -> tuple[int, int, str, str]:
    table_index = locator.get("table_index")
    row = locator.get("row")
    column = locator.get("col")
    return (
        table_index if isinstance(table_index, int) else 0,
        row if isinstance(row, int) else 0,
        "" if column is None else str(column),
        statement_id,
    )


def _edge_for(left: Asset, right: Asset, overlap: float, when: datetime) -> Edge | None:
    same_locale = left.locale.casefold() == right.locale.casefold()
    if not same_locale:
        source, translation = sorted((left, right), key=lambda asset: asset.uri)
        return Edge(
            translation.id,
            source.id,
            EdgeType.TRANSLATION_OF,
            weight=overlap,
            provenance=PROVENANCE,
            created_at=when,
        )
    rendered, original = _render_pair(left, right)
    if rendered is None or original is None:
        return None
    return Edge(
        rendered.id,
        original.id,
        EdgeType.RENDERED_FROM,
        weight=overlap,
        provenance=PROVENANCE,
        created_at=when,
    )


def _render_pair(left: Asset, right: Asset) -> tuple[Asset | None, Asset | None]:
    left_suffix, left_stem = _stem(left.uri)
    right_suffix, right_stem = _stem(right.uri)
    if left_stem != right_stem:
        return None, None
    if left_suffix in _DERIVED and right_suffix in _SOURCE:
        return left, right
    if right_suffix in _DERIVED and left_suffix in _SOURCE:
        return right, left
    return None, None


def _stem(uri: str) -> tuple[str, str]:
    name = uri.rsplit("/", 1)[-1]
    if "." not in name:
        return "", name.casefold()
    stem, _, suffix = name.rpartition(".")
    return f".{suffix.casefold()}", stem.casefold()


def _lcs(left: tuple[str, ...], right: tuple[str, ...]) -> int:
    if len(left) < len(right):
        left, right = right, left
    previous = [0] * (len(right) + 1)
    for item in left:
        current = [0]
        for index, other in enumerate(right):
            if item == other:
                current.append(previous[index] + 1)
            else:
                current.append(max(current[-1], previous[index + 1]))
        previous = current
    return previous[-1]
