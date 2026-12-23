"""Typed edges and graph expansion over them (ADR-003; docs/v1/03 §6).

Sensitivity handling: edges carry ids, types, weights and locators, never statement text.
Exceptions name the missing id only.
"""

from __future__ import annotations

from collections.abc import Iterable

from koku.model.enums import EdgeType, StatementStatus, StatementType
from koku.model.records import Edge
from koku.storage.codec import edge_from_row, join_ids, json_text, utc_text
from koku.storage.errors import EdgeEndpointError
from koku.storage.repos.base import Repository
from koku.storage.sql import EDGE_SELECT
from koku.storage.types import Reached


class EdgeRepo(Repository):
    """The ``edges`` table."""

    __slots__ = ()

    def add_edge(self, edge: Edge) -> None:
        """Insert or replace an edge. ``similar_to`` cannot exist: it is not an ``EdgeType``.

        Both endpoints must already be nodes. The message carries the missing id only.
        """
        self.add_edges([edge])

    def add_edges(self, edges: Iterable[Edge]) -> int:
        """Insert or replace edges in one statement and return how many rows were written.

        Every endpoint must already be a node, checked in one query; otherwise nothing is
        written and the message names the first missing id. A key ``(src_id, dst_id,
        edge_type)`` repeated in the batch keeps its last edge.
        """
        batch = list({(e.src_id, e.dst_id, e.edge_type.value): e for e in edges}.values())
        if not batch:
            return 0
        missing = self._missing_nodes({e.src_id for e in batch} | {e.dst_id for e in batch})
        for edge in batch:
            for node_id in (edge.src_id, edge.dst_id):
                if node_id in missing:
                    raise EdgeEndpointError(
                        f"edge {edge.edge_type.value} references unknown node {node_id}"
                    )
        self.env.execute(
            """
            INSERT OR REPLACE INTO edges
              (src_id, dst_id, edge_type, weight, provenance, locator, created_at)
            SELECT src, dst, kind, CAST(weight AS DOUBLE), provenance,
                   CASE WHEN locator = '' THEN NULL ELSE locator::JSON::VARIANT END,
                   CAST(created AS TIMESTAMP)
            FROM (
                SELECT unnest(string_split(?, chr(31))) AS src,
                       unnest(string_split(?, chr(31))) AS dst,
                       unnest(string_split(?, chr(31))) AS kind,
                       unnest(string_split(?, chr(31))) AS weight,
                       unnest(string_split(?, chr(31))) AS provenance,
                       unnest(string_split(?, chr(31))) AS locator,
                       unnest(string_split(?, chr(31))) AS created
            )
            """,
            [
                join_ids(e.src_id for e in batch),
                join_ids(e.dst_id for e in batch),
                join_ids(e.edge_type.value for e in batch),
                join_ids(repr(float(e.weight)) for e in batch),
                join_ids(e.provenance for e in batch),
                join_ids("" if e.locator is None else json_text(dict(e.locator)) for e in batch),
                join_ids(utc_text(e.created_at) for e in batch),
            ],
        )
        return len(batch)

    def _missing_nodes(self, node_ids: set[str]) -> set[str]:
        """Which of ``node_ids`` are not an asset, a statement or a concept."""
        joined = join_ids(sorted(node_ids))
        rows = self.env.execute(
            """
            SELECT id FROM assets WHERE id IN (SELECT unnest(string_split(?, chr(31))))
            UNION ALL
            SELECT id FROM statements WHERE id IN (SELECT unnest(string_split(?, chr(31))))
            UNION ALL
            SELECT id FROM concepts WHERE id IN (SELECT unnest(string_split(?, chr(31))))
            """,
            [joined, joined, joined],
        ).fetchall()
        return node_ids - {row[0] for row in rows}

    def edges_from(self, node_id: str, edge_types: Iterable[EdgeType] | None = None) -> list[Edge]:
        """Outgoing edges of ``node_id``, optionally restricted to ``edge_types``."""
        return self.edges_from_many([node_id], edge_types).get(node_id, [])

    def edges_to(self, node_id: str, edge_types: Iterable[EdgeType] | None = None) -> list[Edge]:
        """Incoming edges of ``node_id``, optionally restricted to ``edge_types``.

        ``about`` points from a statement to a concept, so plans that start at a concept
        read this direction. Returned edges carry ids, never statement text.
        """
        return self.edges_to_many([node_id], edge_types).get(node_id, [])

    def edges_from_many(
        self, node_ids: Iterable[str], edge_types: Iterable[EdgeType] | None = None
    ) -> dict[str, list[Edge]]:
        """Outgoing edges per node in one query, each list ordered as :meth:`edges_from`."""
        return self._edges_many("src_id", "dst_id", node_ids, edge_types)

    def edges_to_many(
        self, node_ids: Iterable[str], edge_types: Iterable[EdgeType] | None = None
    ) -> dict[str, list[Edge]]:
        """Incoming edges per node in one query, each list ordered as :meth:`edges_to`."""
        return self._edges_many("dst_id", "src_id", node_ids, edge_types)

    def _edges_many(
        self,
        key: str,
        other: str,
        node_ids: Iterable[str],
        edge_types: Iterable[EdgeType] | None,
    ) -> dict[str, list[Edge]]:
        ids = list(dict.fromkeys(node_ids))
        if not ids:
            return {}
        sql = f"{EDGE_SELECT} WHERE {key} IN (SELECT unnest(string_split(?, chr(31))))"
        params: list[object] = [join_ids(ids)]
        if edge_types is not None:
            sql += " AND edge_type IN (SELECT unnest(string_split(?, chr(31))))"
            params.append(join_ids(t.value for t in edge_types))
        sql += f" ORDER BY {key}, edge_type, {other}"
        grouped: dict[str, list[Edge]] = {}
        for row in self.env.execute(sql, params).fetchall():
            edge = edge_from_row(row)
            grouped.setdefault(edge.src_id if key == "src_id" else edge.dst_id, []).append(edge)
        return grouped

    def neighbor_ids_from_many(
        self, node_ids: Iterable[str], edge_types: Iterable[EdgeType] | None = None
    ) -> dict[str, list[str]]:
        """``dst_id`` of each outgoing edge per node, in :meth:`edges_from_many` order.

        For readers that need only the endpoints: the ``locator`` VARIANT is not read, which
        DuckDB 1.5.6 decodes for every row of the table before the id filter applies.
        """
        return self._neighbor_ids("src_id", "dst_id", node_ids, edge_types)

    def neighbor_ids_to_many(
        self, node_ids: Iterable[str], edge_types: Iterable[EdgeType] | None = None
    ) -> dict[str, list[str]]:
        """``src_id`` of each incoming edge per node, in :meth:`edges_to_many` order."""
        return self._neighbor_ids("dst_id", "src_id", node_ids, edge_types)

    def _neighbor_ids(
        self,
        key: str,
        other: str,
        node_ids: Iterable[str],
        edge_types: Iterable[EdgeType] | None,
    ) -> dict[str, list[str]]:
        ids = list(dict.fromkeys(node_ids))
        if not ids:
            return {}
        select = f"SELECT {key}, {other} FROM edges"  # noqa: S608
        sql = f"{select} WHERE {key} IN (SELECT unnest(string_split(?, chr(31))))"
        params: list[object] = [join_ids(ids)]
        if edge_types is not None:
            sql += " AND edge_type IN (SELECT unnest(string_split(?, chr(31))))"
            params.append(join_ids(t.value for t in edge_types))
        sql += f" ORDER BY {key}, edge_type, {other}"
        grouped: dict[str, list[str]] = {}
        for node_id, neighbor_id in self.env.execute(sql, params).fetchall():
            grouped.setdefault(node_id, []).append(neighbor_id)
        return grouped

    def expand(
        self,
        seeds: Iterable[str],
        edge_types: Iterable[EdgeType],
        *,
        max_depth: int = 2,
        fanout_cap: int = 25,
        skip_root_concepts: bool = True,
    ) -> list[Reached]:
        """Typed breadth-first expansion over the edge table (ADR-003).

        Implemented as a recursive CTE with ``USING KEY`` so cycles terminate and each node is
        reached once at its shortest depth. ``fanout_cap`` bounds the neighbours taken per node
        per hop (docs/v1/03 §6); root concepts are excluded from traversal when
        ``skip_root_concepts`` is set.
        """
        seed_list = sorted(set(seeds))
        type_list = sorted({t.value for t in edge_types})
        if not seed_list or not type_list or max_depth < 0:
            return []
        rows = self.env.execute(
            """
            WITH RECURSIVE reach USING KEY (node_id) AS (
                SELECT s.node_id, 0 AS depth, NULL::VARCHAR AS via
                FROM (SELECT unnest(string_split(?, chr(31))) AS node_id) s
                UNION
                SELECT nxt.dst_id, nxt.depth, nxt.edge_type
                FROM (
                    SELECT e.dst_id, r.depth + 1 AS depth, e.edge_type,
                           row_number() OVER (PARTITION BY r.node_id
                                              ORDER BY e.edge_type, e.dst_id) AS rn
                    FROM reach r
                    JOIN edges e ON e.src_id = r.node_id
                    WHERE r.depth < ?
                      AND e.edge_type IN (SELECT unnest(string_split(?, chr(31))))
                      AND e.dst_id NOT IN (SELECT node_id FROM recurring.reach)
                      AND (NOT ? OR e.dst_id NOT IN (SELECT id FROM concepts WHERE is_root))
                ) nxt
                WHERE nxt.rn <= ?
            )
            SELECT node_id, depth, via FROM reach ORDER BY depth, node_id
            """,
            [join_ids(seed_list), max_depth, join_ids(type_list), skip_root_concepts, fanout_cap],
        ).fetchall()
        return [Reached(node_id=r[0], depth=int(r[1]), via=r[2]) for r in rows]

    def origin_map(self, asserters: Iterable[str]) -> dict[str, str]:
        """``E:<asset>`` refs mapped to the origin of the asset they are a copy of.

        A translation (``translation_of``) or a rendering (``rendered_from``) repeats its
        source; it is not a second origin to corroborate it (ADR-008, ADR-043). Follows the
        edges to the earliest asset; refs that are their own origin are left out.
        """
        current = {a[2:]: a[2:] for a in asserters if a.startswith("E:")}
        types = [EdgeType.TRANSLATION_OF, EdgeType.RENDERED_FROM]
        for _hop in range(8):
            out = self.edges_from_many(set(current.values()), types)
            moved = False
            for asset, here in list(current.items()):
                targets = [edge.dst_id for edge in out.get(here, [])]
                if targets and min(targets) != here:
                    current[asset] = min(targets)
                    moved = True
            if not moved:
                break
        return {f"E:{a}": f"E:{r}" for a, r in current.items() if a != r}

    def canonical_about(
        self,
        concept_ids: Iterable[str],
        types: Iterable[StatementType],
        *,
        status: StatementStatus = StatementStatus.ACTIVE,
    ) -> list[str]:
        """Ids of statements about any of ``concept_ids`` that are not a ``duplicate_of``.

        Only ``types`` and ``status`` count. One query that reads ids only, in id order.
        """
        concepts = list(dict.fromkeys(concept_ids))
        kinds = [kind.value for kind in types]
        if not concepts or not kinds:
            return []
        rows = self.env.execute(
            """
            SELECT DISTINCT s.id
            FROM edges e JOIN statements s ON s.id = e.src_id
            WHERE e.edge_type = ?
              AND e.dst_id IN (SELECT unnest(string_split(?, chr(31))))
              AND s.status = ?
              AND s.session_id IS NULL
              AND s.type IN (SELECT unnest(string_split(?, chr(31))))
              AND s.id NOT IN (SELECT src_id FROM edges WHERE edge_type = ?)
            ORDER BY s.id
            """,
            [
                EdgeType.ABOUT.value,
                join_ids(concepts),
                status.value,
                join_ids(kinds),
                EdgeType.DUPLICATE_OF.value,
            ],
        ).fetchall()
        return [row[0] for row in rows]
