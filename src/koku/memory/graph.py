"""Read models of the knowledge graph for the explorer.

Nothing here is stored: every view is computed from the environment file when asked, so it is
never stale and needs no migration. Each view returns at most ``limit`` nodes (level of
detail): what does not fit is folded into a *cluster* node that carries a count and the view
that opens it. Turns are never listed except one episode's, a page at a time, so a 100k-turn
environment costs the same to open as a small one.

The graph (docs/v2/03-data-model.md):

- **Nodes:** sessions (``SE-``), episodes (``EP-``), turns (``TU-``), pointers (``PT-``/``PF-``),
  v1 statements (``S-``), concepts (``C-``), assets (``A-``), files an episode touched but no
  asset holds (``path:``), clusters (``CL:``) and the Me node (``ME``, always withheld).
- **Edges:** ``contains`` (session → episode → turn, asset → statement), ``next``,
  ``touched``, ``cites``, ``same_thread`` and ``human`` (``mem_links``), ``evidence`` (pointer →
  the episode or turn it cites), ``supersedes`` / ``merged_into`` (pointer → pointer), and the
  v1 layer edges of ``edges`` (``about``, ``conflicts_with``, ...).

Privacy (ADR-071 D4): every label is stored text, which is redacted at ingest. ``sealed`` nodes
and forgotten ones show as withheld placeholders with no text; ``personal`` nodes follow recall
(shown to the user's own client, never pushed elsewhere).

Sensitivity handling: labels and details hold redacted user content. They are returned to the
local explorer and never logged.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from koku.engine.errors import EngineError
from koku.memory import decay, teach
from koku.memory.store import MemoryStore, aware, now_utc
from koku.memory.text import clip
from koku.security import policy
from koku.sources.base import relative_to

#: Default and hard caps of nodes per view (level of detail).
LIMIT = 300
MAX_LIMIT = 1000
#: Turns of one episode per page.
TURN_PAGE = 50
LABEL_CHARS = 120
PROJECTIONS = ("overview", "source", "session", "episode", "kind", "file", "statements")
GROUPS = (
    "session",
    "episode",
    "turn",
    "pointer",
    "statement",
    "concept",
    "file",
    "cluster",
    "me",
)
#: Pointer statuses a filter may name. ``forgotten`` shows tombstones as placeholders.
STATUSES = ("active", "superseded", "decayed", "deactivated", "merged", "forgotten")
LABELS = ("public", "internal", "confidential", "personal", "sealed")
#: v1 statement statuses that count as each pointer-style status in a filter.
_STATEMENT_STATUS = {
    "active": ("active",),
    "superseded": ("superseded",),
    "deactivated": ("quarantined",),
    "decayed": ("stale",),
}
ME_ID = "ME"
FADING = 0.5

Node = dict[str, Any]
Edge = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Filters:
    """What a view keeps. Empty means "no restriction" except ``statuses`` (active only)."""

    groups: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    since: datetime | None = None
    until: datetime | None = None
    labels: tuple[str, ...] = ()
    statuses: tuple[str, ...] = ("active",)
    min_trust: float = 0.0

    @classmethod
    def of(cls, body: Mapping[str, object]) -> Filters:
        """Filters from wire params; an unknown value is ``CTX-QRY-002`` (never a wider view)."""

        def strs(key: str, allowed: Sequence[str] | None) -> tuple[str, ...]:
            value = body.get(key, [])
            if isinstance(value, str):
                value = [v for v in value.split(",") if v.strip()]
            if not isinstance(value, list | tuple) or not all(isinstance(v, str) for v in value):
                raise EngineError("CTX-QRY-002")
            out = tuple(v.strip() for v in value)
            if allowed is not None and any(v not in allowed for v in out):
                raise EngineError("CTX-QRY-002")
            return out

        def when(key: str) -> datetime | None:
            value = body.get(key)
            if value in (None, ""):
                return None
            if not isinstance(value, str):
                raise EngineError("CTX-QRY-002")
            try:
                return aware(datetime.fromisoformat(value.replace("Z", "+00:00")))
            except ValueError:
                raise EngineError("CTX-QRY-002") from None

        trust = body.get("min_trust", 0.0)
        if isinstance(trust, bool) or not isinstance(trust, int | float | str):
            raise EngineError("CTX-QRY-002")
        try:
            min_trust = float(trust or 0.0)
        except ValueError:
            raise EngineError("CTX-QRY-002") from None
        if not 0.0 <= min_trust <= 1.0:
            raise EngineError("CTX-QRY-002")
        statuses = strs("statuses", STATUSES) or ("active",)
        return cls(
            groups=strs("groups", GROUPS),
            sources=strs("sources", None),
            since=when("since"),
            until=when("until"),
            labels=strs("labels", LABELS),
            statuses=statuses,
            min_trust=min_trust,
        )

    def to_dict(self) -> dict[str, object]:
        """The filters as applied, echoed in every view."""
        return {
            "groups": list(self.groups),
            "sources": list(self.sources),
            "since": self.since.isoformat() if self.since else None,
            "until": self.until.isoformat() if self.until else None,
            "labels": list(self.labels),
            "statuses": list(self.statuses),
            "min_trust": self.min_trust,
        }

    def keeps(self, node: Mapping[str, Any]) -> bool:  # noqa: PLR0911
        """Whether ``node`` passes.

        Clusters, the Me node and the view's focus always pass. *Context* nodes (a superseded
        pointer shown for its chain) skip only the status and trust filters, and still count
        against the cap.
        """
        group = str(node.get("group", ""))
        if group in {"cluster", "me"} or node.get("focus"):
            return True
        if self.groups and group not in self.groups:
            return False
        if self.labels and node.get("sensitivity") and node["sensitivity"] not in self.labels:
            return False
        if (
            self.sources
            and node.get("source")
            and not (set(str(node["source"]).split(",")) & set(self.sources))
        ):
            return False
        at = node.get("at")
        if isinstance(at, str) and (self.since or self.until):
            moment = aware(datetime.fromisoformat(at))
            if moment is not None and self.since and moment < self.since:
                return False
            if moment is not None and self.until and moment >= self.until:
                return False
        if group in {"pointer", "statement"} and not node.get("context"):
            status = str(node.get("status", ""))
            if status not in self._statuses_for(group):
                return False
            if float(node.get("trust", 1.0)) < self.min_trust:
                return False
        return True

    def _statuses_for(self, group: str) -> set[str]:
        if group == "pointer":
            return set(self.statuses)
        out: set[str] = set()
        for status in self.statuses:
            out.update(_STATEMENT_STATUS.get(status, ()))
        return out


@dataclass(slots=True)
class View:
    """Nodes and edges of one answer, capped at ``limit`` with overflow folded into clusters.

    Only the focus node may go over the cap. Cluster nodes (what was folded) are not counted.
    """

    limit: int
    filters: Filters
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: dict[tuple[str, str, str], Edge] = field(default_factory=dict)
    hidden: dict[str, int] = field(default_factory=dict)
    folded: int = 0

    def add(self, node: Node, *, overflow: str = "") -> bool:
        """Add ``node`` if the filters keep it and there is room; else count it under ``overflow``.

        Returns whether the node is in the view.
        """
        if node["id"] in self.nodes:
            return True
        if node.get("group") == "cluster":
            self.nodes[node["id"]] = node
            return True
        if not self.filters.keeps(node):
            self.hidden[str(node.get("group"))] = self.hidden.get(str(node.get("group")), 0) + 1
            return False
        if self.shown >= self.limit and not node.get("focus"):
            self.folded += 1
            if overflow and overflow in self.nodes:
                self.nodes[overflow]["count"] = int(self.nodes[overflow].get("count", 0)) + 1
            return False
        self.nodes[node["id"]] = node
        return True

    @property
    def shown(self) -> int:
        """Nodes in the view that are not clusters."""
        return sum(1 for n in self.nodes.values() if n.get("group") != "cluster")

    def link(self, src: str, dst: str, kind: str, weight: float = 1.0, count: int = 0) -> None:
        """An edge between two nodes in the view; edges to absent nodes are dropped."""
        if src not in self.nodes or dst not in self.nodes or src == dst:
            return
        key = (src, dst, kind)
        edge = self.edges.get(key)
        if edge is None:
            edge = {"src": src, "dst": dst, "type": kind, "weight": round(float(weight), 3)}
            if count:
                edge["count"] = count
            self.edges[key] = edge
        elif count:
            edge["count"] = int(edge.get("count", 0)) + count

    def body(self, projection: str, key: str, started: float) -> dict[str, object]:
        """The wire form."""
        return {
            "projection": projection,
            "key": key,
            "nodes": list(self.nodes.values()),
            "edges": list(self.edges.values()),
            "shown": self.shown,
            "clusters": len(self.nodes) - self.shown,
            "folded": self.folded,
            "hidden_by_filters": dict(sorted(self.hidden.items())),
            "limit": self.limit,
            "filters": self.filters.to_dict(),
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        }


# -- node builders -------------------------------------------------------------------------------


def _iso(value: object) -> str | None:
    moment = aware(value)
    return moment.isoformat() if moment is not None else None


def _label(text: object, sensitivity: str, status: str = "") -> tuple[str, bool]:
    """The text a node may show, and whether it is withheld (sealed, forgotten)."""
    # Clusters and files carry no label; anything that has one goes through the policy.
    if status == "forgotten" or (sensitivity and not policy.shows_text(sensitivity)):
        return "", True
    return clip(" ".join(str(text or "").split()), LABEL_CHARS), False


def _node(node_id: str, group: str, label: str, **extra: Any) -> Node:  # noqa: ANN401
    sensitivity = str(extra.get("sensitivity") or "")
    shown, withheld = _label(label, sensitivity, str(extra.get("status") or ""))
    out: Node = {"id": node_id, "group": group, "label": shown}
    if withheld:
        out["withheld"] = True
    out.update({k: v for k, v in extra.items() if v is not None and v != ""})
    return out


def cluster(cluster_id: str, label: str, count: int, projection: str, key: str = "") -> Node:
    """A folded set of nodes and the view that opens it."""
    return {
        "id": cluster_id,
        "group": "cluster",
        "label": label,
        "count": count,
        "expand": {"projection": projection, "key": key},
    }


def me_node() -> Node:
    """The Me node: sealed, never searched, shown only as a placeholder (ADR-048)."""
    return {
        "id": ME_ID,
        "group": "me",
        "label": "Me (sealed)",
        "withheld": True,
        "sensitivity": "sealed",
    }


_SESSION_SQL = (
    "SELECT id, source, title, started_at, ended_at, turn_count, sensitivity, status, "
    # forgetting a session clears its title and every turn's text (ADR-059)
    "title = '' AND NOT EXISTS (SELECT 1 FROM mem_turns t WHERE t.session_id = mem_sessions.id "
    "AND t.text <> '') "
    "FROM mem_sessions"
)


def _session(r: Sequence[Any]) -> Node:
    return _node(
        str(r[0]),
        "session",
        str(r[2]) or "(untitled session)",
        source=str(r[1]),
        at=_iso(r[3]),
        until=_iso(r[4]),
        count=int(r[5]),
        sensitivity=str(r[6]),
        session_status=str(r[7]),
        status="forgotten" if r[8] else None,
    )


_EPISODE_SQL = (
    "SELECT e.id, e.session_id, e.title, e.summary, e.started_at, e.ended_at, "
    "e.last_seq - e.first_seq + 1, e.sensitivity, e.status, s.source, e.files "
    "FROM mem_episodes e JOIN mem_sessions s ON s.id = e.session_id"
)


def _episode(r: Sequence[Any]) -> Node:
    # Forgetting an episode (or its turns) clears its title and summary until consolidation
    # rebuilds them from what is left: until then it is a placeholder (ADR-059).
    forgotten = not str(r[2]) and not str(r[3])
    return _node(
        str(r[0]),
        "episode",
        str(r[2]) or str(r[3]),
        session=str(r[1]),
        at=_iso(r[4]),
        until=_iso(r[5]),
        count=int(r[6]),
        sensitivity=str(r[7]),
        episode_status=str(r[8]),
        source=str(r[9]),
        status="forgotten" if forgotten else None,
    )


_TURN_SQL = (
    "SELECT t.id, t.session_id, t.seq, t.role, t.kind, t.text, coalesce(t.occurred_at, "
    "s.started_at), t.sensitivity, t.episode_id, s.source "
    "FROM mem_turns t JOIN mem_sessions s ON s.id = t.session_id"
)


def _turn(r: Sequence[Any]) -> Node:
    text = str(r[5])
    status = "forgotten" if not text else ""
    return _node(
        str(r[0]),
        "turn",
        f"{r[3]}: {text}" if text else "",
        session=str(r[1]),
        seq=int(r[2]),
        role=str(r[3]),
        kind=str(r[4]),
        at=_iso(r[6]),
        sensitivity=str(r[7]),
        episode=str(r[8] or ""),
        source=str(r[9]),
        status=status,
    )


#: A pointer's evidence, read as empty when the stored value is not valid JSON (never a crash).
_EVIDENCE = "CASE WHEN json_valid(p.evidence) THEN p.evidence ELSE '[]' END"

_POINTER_SQL = (
    "SELECT p.id, p.kind, p.text, p.status, p.trust, p.strength, p.tier, p.sensitivity, "  # noqa: S608 - constants only
    "p.valid_from, p.valid_to, p.superseded_by, p.evidence, "
    "coalesce((SELECT string_agg(DISTINCT ps.source, ',' ORDER BY ps.source) FROM mem_sessions ps "
    "WHERE list_contains(json_extract_string(" + _EVIDENCE + ", '$[*].session'), ps.id)), '') "
    "FROM mem_pointers p"
)


def _pointer(r: Sequence[Any]) -> Node:
    status = str(r[3])
    return _node(
        str(r[0]),
        "pointer",
        str(r[2]),
        kind=str(r[1]),
        status=status,
        trust=round(float(r[4]), 3),
        strength=round(float(r[5]), 3),
        tier=str(r[6]),
        human=str(r[6]) == teach.HUMAN_TIER,
        sensitivity=str(r[7]),
        at=_iso(r[8]),
        until=_iso(r[9]),
        superseded_by=str(r[10]) if r[10] else None,
        source=str(r[12]),
    )


_STATEMENT_SQL = (
    "SELECT id, type, text, status, trust, sensitivity, valid_from, valid_to, author_kind "
    "FROM statements"
)


def _statement(r: Sequence[Any]) -> Node:
    return _node(
        str(r[0]),
        "statement",
        str(r[2]),
        kind=str(r[1]),
        status=str(r[3]),
        trust=round(float(r[4]), 3),
        sensitivity=str(r[5]),
        at=_iso(r[6]),
        until=_iso(r[7]),
        author=str(r[8] or ""),
    )


def _file(node_id: str, path: str, count: int = 0) -> Node:
    return _node(node_id, "file", path, path=path, count=count or None)


# -- queries -------------------------------------------------------------------------------------


def _rows(store: MemoryStore, sql: str, params: Sequence[object] = ()) -> list[Sequence[Any]]:
    return list(store.env.execute(sql, list(params)).fetchall())


def _pointer_status_sql(filters: Filters) -> tuple[str, list[object]]:
    where = " WHERE list_contains(?, p.status) AND p.trust >= ?"
    return where, [list(filters.statuses), filters.min_trust]


def _assets(store: MemoryStore, root: Path) -> dict[str, str]:
    """Asset id → path relative to the environment root (absolute paths reveal the account)."""
    try:
        rows = _rows(store, "SELECT id, uri FROM assets")
    except Exception:
        return {}
    return {
        str(a): relative_to(str(u).removeprefix("file://"), root).removeprefix("./")
        for a, u in rows
    }


def _file_node(node_id: str, assets: Mapping[str, str], count: int = 0) -> Node:
    path = assets.get(node_id) or node_id.removeprefix("path:")
    return _file(node_id, path, count)


def _pointer_episodes(
    store: MemoryStore, pointer_ids: Iterable[str]
) -> list[tuple[str, str, str, str]]:
    """``(pointer, turn, episode, session)`` for every evidence turn of ``pointer_ids``."""
    wanted = sorted(set(pointer_ids))
    if not wanted:
        return []
    return [
        (str(r[0]), str(r[1]), str(r[2] or ""), str(r[3]))
        for r in _rows(
            store,
            "SELECT p.id, t.id, t.episode_id, t.session_id FROM mem_pointers p, "  # noqa: S608
            "unnest(json_extract_string(" + _EVIDENCE + ", '$[*].node_id')) AS u(turn_id) "
            "JOIN mem_turns t ON t.id = u.turn_id WHERE list_contains(?, p.id)",
            [wanted],
        )
    ]


def _pointers_citing(
    store: MemoryStore, *, turns: Sequence[str] = (), episodes: Sequence[str] = ()
) -> list[tuple[str, str, str]]:
    """``(pointer, turn, episode)`` for pointers whose evidence is one of these turns/episodes."""
    if not turns and not episodes:
        return []
    return [
        (str(r[0]), str(r[1]), str(r[2] or ""))
        for r in _rows(
            store,
            "SELECT p.id, t.id, t.episode_id FROM mem_pointers p, "  # noqa: S608
            "unnest(json_extract_string(" + _EVIDENCE + ", '$[*].node_id')) AS u(turn_id) "
            "JOIN mem_turns t ON t.id = u.turn_id "
            "WHERE list_contains(?, t.id) OR list_contains(?, t.episode_id)",
            [list(turns), list(episodes)],
        )
    ]


def _pointer_nodes(store: MemoryStore, ids: Iterable[str]) -> dict[str, Node]:
    wanted = sorted(set(ids))
    if not wanted:
        return {}
    rows = _rows(store, _POINTER_SQL + " WHERE list_contains(?, p.id)", [wanted])
    return {str(r[0]): _pointer(r) for r in rows}


def _add_pointers(view: View, store: MemoryStore, ids: Iterable[str], overflow: str = "") -> None:
    nodes = _pointer_nodes(store, ids)
    for node in sorted(nodes.values(), key=lambda n: (-float(n.get("trust", 0)), n["id"])):
        view.add(node, overflow=overflow)
    for node in nodes.values():
        if node.get("superseded_by"):
            kind = "merged_into" if node.get("status") == teach.MERGED else "supersedes"
            if kind == "supersedes":
                view.link(str(node["superseded_by"]), node["id"], kind)
            else:
                view.link(node["id"], str(node["superseded_by"]), kind)


def _human_links(view: View, store: MemoryStore) -> None:
    ids = list(view.nodes)
    if not ids:
        return
    for src, dst, kind, weight in _rows(
        store,
        "SELECT src_id, dst_id, link_type, weight FROM mem_links WHERE link_type = 'human' "
        "AND (list_contains(?, src_id) OR list_contains(?, dst_id))",
        [ids, ids],
    ):
        view.link(str(src), str(dst), str(kind), float(weight))


def _v1_edges(view: View, store: MemoryStore) -> None:
    ids = [i for i in view.nodes if i.startswith(("S-", "C-", "A-"))]
    if not ids:
        return
    try:
        rows = _rows(
            store,
            "SELECT src_id, dst_id, edge_type, weight FROM edges "
            "WHERE list_contains(?, src_id) AND list_contains(?, dst_id)",
            [ids, ids],
        )
    except Exception:
        return
    for src, dst, kind, weight in rows:
        view.link(str(src), str(dst), str(kind), float(weight))


def _page(
    view: View,
    nodes: Sequence[Node],
    offset: int,
    *,
    more: tuple[str, str, str],
    on_add: Any = None,  # noqa: ANN401
) -> list[str]:
    """Add ``nodes[offset:]`` until the cap; fold the rest into a cluster that opens the next page.

    ``more`` is ``(label, projection, key)`` of that cluster. Returns the ids added. A node the
    filters hide is passed over (it does not use the cap); the next page starts at the first
    node the cap left out.
    """
    added: list[str] = []
    consumed = 0
    for node in nodes[offset:]:
        if view.shown >= view.limit and not node.get("focus"):
            break
        consumed += 1
        if view.add(node):
            added.append(node["id"])
            if on_add is not None:
                on_add(node)
    rest = len(nodes) - offset - consumed
    if rest > 0:
        label, projection, key = more
        cluster_id = f"CL:more:{projection}:{key}:{offset + consumed}"
        node = cluster(cluster_id, f"{rest} more {label}", rest, projection, key)
        node["expand"]["offset"] = offset + consumed
        view.add(node)
        view.folded += rest
    return added


def _finish(view: View, store: MemoryStore) -> None:
    _human_links(view, store)
    _v1_edges(view, store)


# -- views ---------------------------------------------------------------------------------------


def overview(
    store: MemoryStore, root: Path, filters: Filters, *, limit: int = LIMIT, me: bool = False
) -> dict[str, object]:
    """The whole environment at the coarsest level, as clusters joined by counts.

    One cluster per source app, pointer kind and statement type, plus the busiest files.
    """
    started = time.perf_counter()
    view = View(limit=_cap(limit), filters=filters)
    if me:
        view.add(me_node())
    since, until = _window(filters)
    label_sql = " AND list_contains(?, sensitivity)" if filters.labels else ""
    label_params: list[object] = [list(filters.labels)] if filters.labels else []
    sources = _rows(
        store,
        "SELECT source, count(*), sum(turn_count) FROM mem_sessions "  # noqa: S608
        "WHERE (? IS NULL OR started_at >= ?) AND (? IS NULL OR started_at < ?)"
        f"{label_sql} GROUP BY source ORDER BY source",
        [since, since, until, until, *label_params],
    )
    for source, sessions, turns in sources:
        if filters.sources and str(source) not in filters.sources:
            continue
        node = cluster(
            f"CL:source:{source}",
            f"{source} · {int(sessions)} sessions · {int(turns or 0)} turns",
            int(sessions),
            "source",
            str(source),
        )
        node["source"] = str(source)
        view.add(node)
    where, params = _pointer_status_sql(filters)
    kinds = _rows(
        store,
        f"SELECT p.kind, count(*) FROM mem_pointers p{where} "  # noqa: S608
        "AND (? IS NULL OR p.valid_from >= ?) AND (? IS NULL OR p.valid_from < ?) "
        "GROUP BY p.kind ORDER BY p.kind",
        [*params, since, since, until, until],
    )
    for kind, n in kinds:
        view.add(
            cluster(f"CL:kind:{kind}", f"{kind.replace('_', ' ')} · {int(n)}", int(n), "kind", kind)
        )
    # pointers per source app: how sessions of each app became pointers
    edge_label_sql = " AND list_contains(?, s.sensitivity)" if filters.labels else ""
    for source, kind, n in _rows(
        store,
        "SELECT s.source, p.kind, count(DISTINCT p.id) FROM mem_pointers p, "  # noqa: S608
        "unnest(json_extract_string(" + _EVIDENCE + ", '$[*].session')) AS u(session_id) "
        f"JOIN mem_sessions s ON s.id = u.session_id{where} "
        "AND (? IS NULL OR p.valid_from >= ?) AND (? IS NULL OR p.valid_from < ?)"
        f"{edge_label_sql} GROUP BY s.source, p.kind",
        [*params, since, since, until, until, *label_params],
    ):
        view.link(f"CL:source:{source}", f"CL:kind:{kind}", "evidence", count=int(n))
    statuses = sorted({s for st in filters.statuses for s in _STATEMENT_STATUS.get(st, ())})
    try:
        types = _rows(
            store,
            "SELECT type, count(*) FROM statements WHERE list_contains(?, status) AND trust >= ? "
            "GROUP BY type ORDER BY type",
            [statuses, filters.min_trust],
        )
    except Exception:
        types = []
    for kind, n in types:
        view.add(
            cluster(
                f"CL:statements:{kind}",
                f"{kind} statements · {int(n)}",
                int(n),
                "statements",
                str(kind),
            )
        )
    _overview_files(view, store, root, filters, statuses)
    return {**view.body("overview", "", started), "totals": totals(store)}


def _overview_files(
    view: View, store: MemoryStore, root: Path, filters: Filters, statuses: list[str]
) -> None:
    assets = _assets(store, root)
    busiest = _rows(
        store,
        "SELECT l.dst_id, count(*) AS n FROM mem_links l WHERE l.link_type = 'touched' "
        "GROUP BY l.dst_id ORDER BY n DESC, l.dst_id LIMIT 25",
    )
    total = _rows(
        store, "SELECT count(DISTINCT dst_id) FROM mem_links WHERE link_type = 'touched'"
    )[0][0]
    shown = 0
    for dst, n in busiest:
        node = _file_node(str(dst), assets, int(n))
        node["expand"] = {"projection": "file", "key": str(dst)}
        if view.add(node):
            shown += 1
    if int(total) > shown:
        more = cluster("CL:files", f"{int(total) - shown} more files", int(total) - shown, "file")
        more["expand"]["offset"] = shown  # the overview showed the busiest; open the rest
        view.add(more)
    files = [i for i in view.nodes if i.startswith(("A-", "path:"))]
    if not files:
        return
    for dst, source, n in _rows(
        store,
        "SELECT l.dst_id, s.source, count(*) FROM mem_links l "
        "JOIN mem_episodes e ON e.id = l.src_id JOIN mem_sessions s ON s.id = e.session_id "
        "WHERE l.link_type = 'touched' AND list_contains(?, l.dst_id) GROUP BY 1, 2",
        [files],
    ):
        view.link(f"CL:source:{source}", str(dst), "touched", count=int(n))
    try:
        rows = _rows(
            store,
            "SELECT e.asset_id, s.type, count(DISTINCT s.id) FROM evidence e "
            "JOIN statements s ON s.id = e.statement_id WHERE list_contains(?, e.asset_id) "
            "AND list_contains(?, s.status) GROUP BY 1, 2",
            [files, statuses],
        )
    except Exception:
        rows = []
    for asset, kind, n in rows:
        view.link(str(asset), f"CL:statements:{kind}", "contains", count=int(n))


def totals(store: MemoryStore) -> dict[str, int]:
    """Counts of every node and edge kind (no text)."""
    out = dict(store.counts())
    for name, sql in (
        ("statements", "SELECT count(*) FROM statements"),
        ("concepts", "SELECT count(*) FROM concepts"),
        ("assets", "SELECT count(*) FROM assets"),
        ("edges", "SELECT count(*) FROM edges"),
    ):
        try:
            out[name] = int(_rows(store, sql)[0][0])
        except Exception:
            out[name] = 0
    return out


def view(
    store: MemoryStore,
    root: Path,
    projection: str,
    key: str,
    filters: Filters,
    *,
    limit: int = LIMIT,
    offset: int = 0,
    me: bool = False,
) -> dict[str, object]:
    """One projection: ``source``, ``session``, ``episode``, ``kind``, ``file``, ``statements``."""
    if projection == "overview":
        return overview(store, root, filters, limit=limit, me=me)
    started = time.perf_counter()
    out = View(limit=_cap(limit), filters=filters)
    builders = {
        "source": _by_source,
        "session": _by_session,
        "episode": _by_episode,
        "kind": _by_kind,
        "file": _by_file,
        "statements": _by_statement_type,
    }
    build = builders.get(projection)
    if build is None:
        raise EngineError("CTX-QRY-002")
    extra = build(out, store, root, key, max(0, offset))
    if key and key in out.nodes:
        _human_neighbors(out, store, root, key)
    _finish(out, store)
    return {**out.body(projection, key, started), **(extra or {})}


def _by_source(
    view: View, store: MemoryStore, _root: Path, key: str, offset: int
) -> dict[str, object]:
    since, until = _window(view.filters)
    # Source app and label filters in SQL too, so a page's count is what opening it shows.
    where = (
        " WHERE (? = '' OR source = ?) AND (? IS NULL OR started_at >= ?) "
        "AND (? IS NULL OR started_at < ?) AND (len(?) = 0 OR list_contains(?, source)) "
        "AND (len(?) = 0 OR list_contains(?, sensitivity))"
    )
    sources, labels = list(view.filters.sources), list(view.filters.labels)
    bound = [key, key, since, since, until, until, sources, sources, labels, labels]
    total = _rows(store, "SELECT count(*) FROM mem_sessions" + where, bound)[0][0]  # noqa: S608
    rows = _rows(
        store,
        _SESSION_SQL + where + " ORDER BY started_at DESC NULLS LAST, id LIMIT ? OFFSET ?",
        [*bound, view.limit, offset],
    )
    for r in rows:
        node = _session(r)
        node["expand"] = {"projection": "session", "key": node["id"]}
        view.add(node)
    ids = [i for i in view.nodes if i.startswith("SE-")]
    for a, b, n in _rows(
        store,
        "SELECT ea.session_id, eb.session_id, count(*) FROM mem_links l "
        "JOIN mem_episodes ea ON ea.id = l.src_id JOIN mem_episodes eb ON eb.id = l.dst_id "
        "WHERE l.link_type = 'same_thread' AND list_contains(?, ea.session_id) "
        "AND list_contains(?, eb.session_id) GROUP BY 1, 2",
        [ids, ids],
    ):
        view.link(str(a), str(b), "same_thread", count=int(n))
    rest = int(total) - offset - len(rows)
    if rest > 0:
        view.add(
            cluster(
                f"CL:more:{key}:{offset + len(rows)}", f"{rest} older sessions", rest, "source", key
            )
        )
        view.nodes[f"CL:more:{key}:{offset + len(rows)}"]["expand"]["offset"] = offset + len(rows)
    return {"total": int(total), "offset": offset}


def _by_session(
    view: View, store: MemoryStore, root: Path, key: str, offset: int
) -> dict[str, object]:
    found = _rows(store, _SESSION_SQL + " WHERE id = ?", [key])
    if not found:
        raise EngineError("CTX-QRY-001")
    focus = _session(found[0])
    focus["focus"] = True
    view.add(focus)
    episodes = []
    for r in _rows(store, _EPISODE_SQL + " WHERE e.session_id = ? ORDER BY e.first_seq", [key]):
        node = _episode(r)
        node["expand"] = {"projection": "episode", "key": node["id"]}
        episodes.append(node)
    shown = _page(
        view,
        episodes,
        offset,
        more=("episodes", "session", key),
        on_add=lambda node: view.link(key, node["id"], "contains"),
    )
    _episode_context(view, store, root, shown)
    return {"episodes_total": len(episodes), "offset": offset}


def _episode_context(
    view: View, store: MemoryStore, root: Path, episode_ids: list[str], turns: bool = False
) -> None:
    """Around some episodes: their chain, files, cited statements, threads and pointers."""
    if not episode_ids:
        return
    assets = _assets(store, root)
    links = _rows(
        store,
        "SELECT src_id, dst_id, link_type, weight FROM mem_links WHERE "
        "(list_contains(?, src_id) OR (link_type = 'same_thread' AND list_contains(?, dst_id))) "
        "AND list_contains(['next', 'touched', 'cites', 'same_thread'], link_type)",
        [episode_ids, episode_ids],
    )
    others = {str(d) for s, d, k, _ in links if k == "same_thread" and str(d) not in view.nodes} | {
        str(s) for s, d, k, _ in links if k == "same_thread" and str(s) not in view.nodes
    }
    for r in _rows(store, _EPISODE_SQL + " WHERE list_contains(?, e.id)", [sorted(others)]):
        node = _episode(r)
        node["expand"] = {"projection": "episode", "key": node["id"]}
        view.add(node)
    cited = sorted({str(d) for _, d, k, _ in links if k == "cites"})
    if cited:
        try:
            rows = _rows(store, _STATEMENT_SQL + " WHERE list_contains(?, id)", [cited])
        except Exception:
            rows = []
        for r in rows:
            view.add(_statement(r))
    for src, dst, kind, weight in links:
        dst_id = str(dst)
        if kind == "touched" and dst_id not in view.nodes:
            node = _file_node(dst_id, assets)
            node["expand"] = {"projection": "file", "key": dst_id}
            view.add(node)
        view.link(str(src), dst_id, str(kind), float(weight))
    citing = _pointers_citing(store, episodes=episode_ids)
    _add_pointers(view, store, {p for p, _, _ in citing})
    for pointer, turn, episode in citing:
        target = turn if turns and turn in view.nodes else episode
        view.link(pointer, target, "evidence")


def _by_episode(
    view: View, store: MemoryStore, root: Path, key: str, offset: int
) -> dict[str, object]:
    found = _rows(store, _EPISODE_SQL + " WHERE e.id = ?", [key])
    if not found:
        raise EngineError("CTX-QRY-001")
    focus = _episode(found[0])
    focus["focus"] = True
    view.add(focus)
    session = str(focus.get("session", ""))
    for r in _rows(store, _SESSION_SQL + " WHERE id = ?", [session]):
        node = _session(r)
        node["expand"] = {"projection": "session", "key": node["id"]}
        view.add(node)
        view.link(session, key, "contains")
    # Tool calls are not shown, so they are not counted either.
    total = int(
        _rows(
            store,
            "SELECT count(*) FROM mem_turns WHERE episode_id = ? AND kind <> 'tool_call'",
            [key],
        )[0][0]
    )
    rows = _rows(
        store,
        _TURN_SQL + " WHERE t.episode_id = ? AND t.kind <> 'tool_call' "
        "ORDER BY t.seq LIMIT ? OFFSET ?",
        [key, TURN_PAGE, offset],
    )
    # One page at most; the next page starts at the first turn the cap or the page left out.
    consumed = 0
    previous = ""
    for r in rows:
        if view.shown >= view.limit:
            break
        consumed += 1
        node = _turn(r)
        if view.add(node):
            view.link(key, node["id"], "contains")
            if previous:
                view.link(previous, node["id"], "next")
            previous = node["id"]
    nxt = offset + consumed
    if nxt < total:
        more = cluster(
            f"CL:more:episode:{key}:{nxt}", f"{total - nxt} more turns", total - nxt, "episode", key
        )
        more["expand"]["offset"] = nxt
        view.add(more)
        view.folded += total - nxt
        view.link(key, more["id"], "contains")
    _episode_context(view, store, root, [key], turns=True)
    return {"turns_total": total, "offset": offset}


def _by_kind(  # noqa: PLR0912
    view: View, store: MemoryStore, _root: Path, key: str, offset: int
) -> dict[str, object]:
    statuses = list(view.filters.statuses)
    # Supersession and merges are the point of this view: show the rows they lead to.
    for extra in ("superseded", teach.MERGED):
        if "active" in statuses and extra not in statuses:
            statuses.append(extra)
    # Paged in SQL: the cost follows the cap, not the number of pointers (audit 2026-11-17).
    where = " WHERE p.kind = ? AND list_contains(?, p.status) AND p.trust >= ?"
    bound = [key, statuses, view.filters.min_trust]
    total = int(_rows(store, "SELECT count(*) FROM mem_pointers p" + where, bound)[0][0])  # noqa: S608
    rows = _rows(
        store,
        _POINTER_SQL + where + " ORDER BY p.status = 'active' DESC, p.strength * p.trust DESC, "
        "p.id LIMIT ? OFFSET ?",
        [*bound, view.limit, offset],
    )
    nodes = [_pointer(r) for r in rows]
    shown: list[str] = []
    consumed = 0
    for node in nodes:
        if node["status"] != "active" and node["status"] not in view.filters.statuses:
            node["context"] = True  # shown for the chain, not matched by the filter
        if view.shown >= view.limit:
            break
        consumed += 1
        if view.add(node):
            shown.append(node["id"])
    nxt = offset + consumed
    if nxt < total:
        more = cluster(
            f"CL:more:kind:{key}:{nxt}",
            f"{total - nxt} more {key} pointers",
            total - nxt,
            "kind",
            key,
        )
        more["expand"]["offset"] = nxt
        view.add(more)
        view.folded += total - nxt
    for node in nodes:
        if node["id"] in view.nodes and node.get("superseded_by"):
            if node["status"] == teach.MERGED:
                view.link(node["id"], str(node["superseded_by"]), "merged_into")
            else:
                view.link(str(node["superseded_by"]), node["id"], "supersedes")
    # where each pointer came from: the episodes of its evidence (capped with the view)
    evidence = _pointer_episodes(store, shown)
    wanted = sorted({e for _, _, e, _ in evidence if e and e not in view.nodes})
    for r in _rows(store, _EPISODE_SQL + " WHERE list_contains(?, e.id)", [wanted]):
        node = _episode(r)
        node["expand"] = {"projection": "episode", "key": node["id"]}
        view.add(node)
    for pointer, _turn_id, episode, _session_id in evidence:
        view.link(pointer, episode, "evidence")
    return {"total": total, "offset": offset}


def _by_file(
    view: View, store: MemoryStore, root: Path, key: str, offset: int
) -> dict[str, object]:
    assets = _assets(store, root)
    if not key:
        total = int(
            _rows(
                store, "SELECT count(DISTINCT dst_id) FROM mem_links WHERE link_type = 'touched'"
            )[0][0]
        )
        rows = _rows(
            store,
            "SELECT dst_id, count(*) AS n FROM mem_links WHERE link_type = 'touched' "
            "GROUP BY dst_id ORDER BY n DESC, dst_id LIMIT ? OFFSET ?",
            [view.limit, offset],
        )
        for dst, n in rows:
            node = _file_node(str(dst), assets, int(n))
            node["expand"] = {"projection": "file", "key": str(dst)}
            view.add(node)
        nxt = offset + len(rows)
        if nxt < total:
            more = cluster(f"CL:more:file::{nxt}", f"{total - nxt} more files", total - nxt, "file")
            more["expand"]["offset"] = nxt
            view.add(more)
            view.folded += total - nxt
        return {"total": total, "offset": offset}
    focus = _file_node(key, assets)
    focus["focus"] = True
    view.add(focus)
    episodes = [
        str(r[0])
        for r in _rows(
            store,
            "SELECT l.src_id FROM mem_links l JOIN mem_episodes e ON e.id = l.src_id "
            "WHERE l.link_type = 'touched' AND l.dst_id = ? "
            "ORDER BY e.started_at DESC NULLS LAST, e.id",
            [key],
        )
    ]
    found = {
        str(r[0]): r
        for r in _rows(store, _EPISODE_SQL + " WHERE list_contains(?, e.id)", [episodes])
    }
    nodes = []
    for episode in episodes:  # newest first, as the link query ordered them
        if episode in found:
            node = _episode(found[episode])
            node["expand"] = {"projection": "episode", "key": episode}
            nodes.append(node)
    _page(
        view,
        nodes,
        offset,
        more=("episodes", "file", key),
        on_add=lambda node: view.link(node["id"], key, "touched"),
    )
    if key.startswith("A-"):
        try:
            rows = _rows(
                store,
                _STATEMENT_SQL + " WHERE id IN (SELECT statement_id FROM evidence "  # noqa: S608
                "WHERE asset_id = ?) ORDER BY trust DESC, id",
                [key],
            )
        except Exception:
            rows = []
        for r in rows:
            node = _statement(r)
            if view.add(node):
                view.link(key, node["id"], "contains")
        _concepts_of(view, store)
    shown = [i for i in view.nodes if i.startswith("EP-")]
    citing = _pointers_citing(store, episodes=shown)
    _add_pointers(view, store, {p for p, _, _ in citing})
    for pointer, _turn_id, episode in citing:
        view.link(pointer, episode, "evidence")
    return {"episodes_total": len(episodes), "offset": offset}


def _concepts_of(view: View, store: MemoryStore) -> None:
    statements = [i for i in view.nodes if i.startswith("S-")]
    if not statements:
        return
    try:
        rows = _rows(
            store,
            "SELECT e.src_id, c.id, c.name FROM edges e JOIN concepts c ON c.id = e.dst_id "
            "WHERE e.edge_type = 'about' AND list_contains(?, e.src_id)",
            [statements],
        )
    except Exception:
        return
    for src, concept, name in rows:
        view.add(_node(str(concept), "concept", str(name)))
        view.link(str(src), str(concept), "about")


def _by_statement_type(
    view: View, store: MemoryStore, root: Path, key: str, offset: int
) -> dict[str, object]:
    statuses = sorted({s for st in view.filters.statuses for s in _STATEMENT_STATUS.get(st, ())})
    try:
        rows = _rows(
            store,
            _STATEMENT_SQL + " WHERE (? = '' OR type = ?) AND list_contains(?, status) "
            "AND trust >= ? ORDER BY trust DESC, id",
            [key, key, statuses, view.filters.min_trust],
        )
    except Exception:
        rows = []
    shown = _page(
        view, [_statement(r) for r in rows], offset, more=("statements", "statements", key)
    )
    _concepts_of(view, store)
    assets = _assets(store, root)
    try:
        held = _rows(
            store,
            "SELECT DISTINCT asset_id, statement_id FROM evidence "
            "WHERE list_contains(?, statement_id)",
            [shown],
        )
    except Exception:
        held = []
    for asset, statement in held:
        if str(asset) not in view.nodes:
            if view.shown >= view.limit:
                continue  # the cap is full: this file is not drawn, and must not count as folded
            node = _file_node(str(asset), assets)
            node["expand"] = {"projection": "file", "key": str(asset)}
            view.add(node)
        view.link(str(asset), str(statement), "contains")
    return {"total": len(rows), "offset": offset}


# -- timeline ------------------------------------------------------------------------------------

BUCKETS = ("day", "week", "month")


def timeline(
    store: MemoryStore, filters: Filters, *, bucket: str = "week", limit: int = LIMIT
) -> dict[str, object]:
    """Counts per time bucket of sessions, episodes and pointers; the items when few enough."""
    if bucket not in BUCKETS:
        raise EngineError("CTX-QRY-002")
    started = time.perf_counter()
    since, until = _window(filters)
    where, params = _pointer_status_sql(filters)
    series: dict[str, dict[str, int]] = {}
    for group, sql, extra in (
        (
            "session",
            "SELECT date_trunc(?, started_at) AS b, count(*) FROM mem_sessions "
            "WHERE started_at IS NOT NULL AND (? IS NULL OR started_at >= ?) "
            "AND (? IS NULL OR started_at < ?) GROUP BY b",
            [],
        ),
        (
            "episode",
            "SELECT date_trunc(?, started_at) AS b, count(*) FROM mem_episodes "
            "WHERE started_at IS NOT NULL AND (? IS NULL OR started_at >= ?) "
            "AND (? IS NULL OR started_at < ?) GROUP BY b",
            [],
        ),
        (
            "pointer",
            "SELECT date_trunc(?, p.valid_from) AS b, count(*) FROM mem_pointers p "
            "WHERE p.valid_from IS NOT NULL AND (? IS NULL OR p.valid_from >= ?) "
            "AND (? IS NULL OR p.valid_from < ?) AND list_contains(?, p.status) "
            "AND p.trust >= ? GROUP BY b",
            params,
        ),
    ):
        if filters.groups and group not in filters.groups:
            continue
        for moment, n in _rows(store, sql, [bucket, since, since, until, until, *extra]):
            day = _iso(moment) or ""
            series.setdefault(day, {})[group] = int(n)
    del where
    buckets = [{"start": k, **v} for k, v in sorted(series.items())]
    items: list[Node] = []
    total = sum(sum(v.values()) for v in series.values())
    if total <= _cap(limit):
        view_ = View(limit=_cap(limit), filters=filters)
        window = "(? IS NULL OR {0} >= ?) AND (? IS NULL OR {0} < ?)"
        bounds = [since, since, until, until]
        for r in _rows(
            store,
            _SESSION_SQL
            + " WHERE started_at IS NOT NULL AND "
            + window.format("started_at")
            + " ORDER BY started_at, id LIMIT ?",
            [*bounds, view_.limit],
        ):
            node = _session(r)
            node["expand"] = {"projection": "session", "key": node["id"]}
            view_.add(node)
        for r in _rows(
            store,
            _EPISODE_SQL
            + " WHERE e.started_at IS NOT NULL AND "
            + window.format("e.started_at")
            + " ORDER BY e.started_at, e.id LIMIT ?",
            [*bounds, view_.limit],
        ):
            node = _episode(r)
            node["expand"] = {"projection": "episode", "key": node["id"]}
            view_.add(node)
        for r in _rows(
            store,
            _POINTER_SQL
            + " WHERE p.valid_from IS NOT NULL AND "
            + window.format("p.valid_from")
            + " AND list_contains(?, p.status) AND p.trust >= ? "
            "ORDER BY p.valid_from, p.id LIMIT ?",
            [*bounds, list(filters.statuses), filters.min_trust, view_.limit],
        ):
            view_.add(_pointer(r))
        items = sorted(view_.nodes.values(), key=lambda n: (str(n.get("at") or ""), n["id"]))
    return {
        "projection": "timeline",
        "bucket": bucket,
        "buckets": buckets,
        "items": items,
        "total": total,
        "filters": filters.to_dict(),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }


# -- neighbours ----------------------------------------------------------------------------------


def neighbors(
    store: MemoryStore, root: Path, node_id: str, filters: Filters, *, limit: int = LIMIT
) -> dict[str, object]:
    """Everything one edge away from ``node_id`` (the "expand" of any node)."""
    started = time.perf_counter()
    if node_id.startswith("EP-"):
        return view(store, root, "episode", node_id, filters, limit=limit)
    if node_id.startswith("SE-"):
        return view(store, root, "session", node_id, filters, limit=limit)
    if node_id.startswith(("A-", "path:")):
        return view(store, root, "file", node_id, filters, limit=limit)
    out = View(limit=_cap(limit), filters=filters)
    if node_id.startswith(("PT-", "PF-")):
        _pointer_neighbors(out, store, node_id)
    elif node_id.startswith("TU-"):
        _turn_neighbors(out, store, node_id)
    elif node_id.startswith(("S-", "C-")):
        _v1_neighbors(out, store, root, node_id)
    elif node_id == ME_ID:
        out.add(me_node())
    else:
        raise EngineError("CTX-QRY-001")
    _finish(out, store)
    _human_neighbors(out, store, root, node_id)
    return out.body("neighbors", node_id, started)


def _pointer_neighbors(view: View, store: MemoryStore, node_id: str) -> None:
    """A pointer, its supersession chain and merges, and the turns and episodes it cites."""
    nodes = _pointer_nodes(store, [node_id])
    if not nodes:
        raise EngineError("CTX-QRY-001")
    focus = nodes[node_id]
    focus["focus"] = True
    view.add(focus)
    found = store.pointers(ids=[node_id])
    chain = [c["id"] for c in teach.chain(store, found[0])] if found else []
    merged = [
        str(r[0])
        for r in _rows(store, "SELECT id FROM mem_pointers WHERE superseded_by = ?", [node_id])
    ]
    for node in _pointer_nodes(store, [*chain, *merged]).values():
        node["context"] = True  # the chain shows whatever the status filter says
        view.add(node)
    _add_pointers(view, store, list(view.nodes))
    evidence = _pointer_episodes(store, [node_id])
    turns = _rows(
        store, _TURN_SQL + " WHERE list_contains(?, t.id)", [[t for _, t, _, _ in evidence]]
    )
    for r in turns:
        node = _turn(r)
        if view.add(node):
            view.link(node_id, node["id"], "evidence")
    episodes = sorted({e for _, _, e, _ in evidence if e})
    for r in _rows(store, _EPISODE_SQL + " WHERE list_contains(?, e.id)", [episodes]):
        node = _episode(r)
        node["expand"] = {"projection": "episode", "key": node["id"]}
        view.add(node)
    for r in turns:
        if r[8]:
            view.link(str(r[8]), str(r[0]), "contains")


def _turn_neighbors(view: View, store: MemoryStore, node_id: str) -> None:
    """A turn, its episode, and the pointers that cite it."""
    rows = _rows(store, _TURN_SQL + " WHERE t.id = ?", [node_id])
    if not rows:
        raise EngineError("CTX-QRY-001")
    focus = _turn(rows[0])
    focus["focus"] = True
    view.add(focus)
    episode = str(focus.get("episode") or "")
    for r in _rows(store, _EPISODE_SQL + " WHERE e.id = ?", [episode]):
        node = _episode(r)
        node["expand"] = {"projection": "episode", "key": node["id"]}
        view.add(node)
        view.link(episode, node_id, "contains")
    citing = _pointers_citing(store, turns=[node_id])
    _add_pointers(view, store, {p for p, _, _ in citing})
    for pointer, _t, _e in citing:
        view.link(pointer, node_id, "evidence")


def _v1_neighbors(view: View, store: MemoryStore, root: Path, node_id: str) -> None:
    try:
        if node_id.startswith("S-"):
            rows = _rows(store, _STATEMENT_SQL + " WHERE id = ?", [node_id])
            if not rows:
                raise EngineError("CTX-QRY-001")
            focus = _statement(rows[0])
        else:
            rows = _rows(store, "SELECT id, name FROM concepts WHERE id = ?", [node_id])
            if not rows:
                raise EngineError("CTX-QRY-001")
            focus = _node(str(rows[0][0]), "concept", str(rows[0][1]))
        focus["focus"] = True
        view.add(focus)
        edges = _rows(
            store,
            "SELECT src_id, dst_id, edge_type, weight FROM edges WHERE src_id = ? OR dst_id = ? "
            "ORDER BY weight DESC LIMIT ?",
            [node_id, node_id, view.limit],
        )
    except EngineError:
        raise
    except Exception:
        return
    others = {str(s) for s, _, _, _ in edges} | {str(d) for _, d, _, _ in edges}
    others.discard(node_id)
    statements = sorted(o for o in others if o.startswith("S-"))
    for r in _rows(store, _STATEMENT_SQL + " WHERE list_contains(?, id)", [statements]):
        view.add(_statement(r))
    for cid, name in _rows(
        store,
        "SELECT id, name FROM concepts WHERE list_contains(?, id)",
        [sorted(o for o in others if o.startswith("C-"))],
    ):
        view.add(_node(str(cid), "concept", str(name)))
    assets = _assets(store, root)
    for asset in sorted(o for o in others if o.startswith("A-")):
        node = _file_node(asset, assets)
        node["expand"] = {"projection": "file", "key": asset}
        view.add(node)
    for src, dst, kind, weight in edges:
        view.link(str(src), str(dst), str(kind), float(weight))
    episodes = [
        str(r[0])
        for r in _rows(
            store,
            "SELECT src_id FROM mem_links WHERE link_type = 'cites' AND dst_id = ? LIMIT ?",
            [node_id, view.limit],
        )
    ]
    for r in _rows(store, _EPISODE_SQL + " WHERE list_contains(?, e.id)", [episodes]):
        node = _episode(r)
        node["expand"] = {"projection": "episode", "key": node["id"]}
        if view.add(node):
            view.link(node["id"], node_id, "cites")


def _human_neighbors(view: View, store: MemoryStore, root: Path, node_id: str) -> None:
    """Nodes a person linked to ``node_id`` (ADR-069 D5), whatever their kind."""
    rows = _rows(
        store,
        "SELECT src_id, dst_id FROM mem_links WHERE link_type = 'human' "
        "AND (src_id = ? OR dst_id = ?)",
        [node_id, node_id],
    )
    others = sorted({str(d) if str(s) == node_id else str(s) for s, d in rows} - set(view.nodes))
    for other in others:
        node = node_stub(store, root, other)
        if node is not None:
            view.add(node)
    _human_links(view, store)


def node_stub(store: MemoryStore, root: Path, node_id: str) -> Node | None:  # noqa: PLR0911
    """The graph node for any id, or ``None``."""
    if node_id.startswith(("PT-", "PF-")):
        return _pointer_nodes(store, [node_id]).get(node_id)
    query = {
        "SE-": (_SESSION_SQL + " WHERE id = ?", _session),
        "EP-": (_EPISODE_SQL + " WHERE e.id = ?", _episode),
        "TU-": (_TURN_SQL + " WHERE t.id = ?", _turn),
        "S-": (_STATEMENT_SQL + " WHERE id = ?", _statement),
    }
    for prefix, (sql, build) in query.items():
        if node_id.startswith(prefix):
            try:
                rows = _rows(store, sql, [node_id])
            except Exception:
                return None
            return build(rows[0]) if rows else None
    if node_id.startswith("C-"):
        try:
            rows = _rows(store, "SELECT id, name FROM concepts WHERE id = ?", [node_id])
        except Exception:
            return None
        return _node(node_id, "concept", str(rows[0][1])) if rows else None
    if node_id.startswith(("A-", "path:")):
        return _file_node(node_id, _assets(store, root))
    if node_id == ME_ID:
        return me_node()
    return None


# -- node detail ---------------------------------------------------------------------------------


def detail(store: MemoryStore, root: Path, node_id: str) -> dict[str, object]:
    """Everything the explorer shows about one node: what it is, why, and where it came from."""
    if node_id == ME_ID:
        return {**me_node(), "explain": "The Me node is sealed: it is never searched or shown."}
    if node_id.startswith("CL:"):
        raise EngineError("CTX-QRY-002")
    stub = node_stub(store, root, node_id)
    if stub is None:
        raise EngineError("CTX-QRY-001")
    out: dict[str, Any] = dict(stub)
    withheld = bool(stub.get("withheld"))
    if node_id.startswith(("PT-", "PF-")):
        explained = teach.explain(store.env, node_id)
        # Each item is scrubbed on its own: a visible pointer may replace a sealed one.
        explained["chain"] = _scrub_chain(store, explained.get("chain", []))
        explained["evidence"] = _scrub_turns(store, explained.get("evidence", []))
        out.update(explained)
        out["decay"] = _decay(stub)
        out["sources"] = [s for s in str(stub.get("source", "")).split(",") if s]
    elif node_id.startswith("S-"):
        out.update(teach.explain(store.env, node_id))
        out["evidence"] = _statement_evidence(store, root, node_id)
    elif node_id.startswith("EP-"):
        out.update(_episode_detail(store, node_id, withheld=withheld))
    elif node_id.startswith("TU-"):
        rows = _rows(store, "SELECT text FROM mem_turns WHERE id = ?", [node_id])
        text, withheld = _label(rows[0][0] if rows else "", str(stub.get("sensitivity", "")))
        out["text"] = "" if withheld or stub.get("withheld") else clip(str(text), 2000)
        out["cited_by"] = sorted({p for p, _, _ in _pointers_citing(store, turns=[node_id])})
    elif node_id.startswith("SE-"):
        out["episodes"] = int(
            _rows(store, "SELECT count(*) FROM mem_episodes WHERE session_id = ?", [node_id])[0][0]
        )
    out["links"] = _links_of(store, node_id)
    out["history"] = out.get("history") or teach.log(store.env, node_id=node_id, limit=50)
    out.pop("focus", None)
    if withheld:  # sealed or forgotten: no text in any field (ADR-071 D4)
        out["text"] = out["label"] = ""
        out["evidence"] = [
            {**e, **{k: "" for k in ("text", "quote") if k in e}} for e in out.get("evidence", [])
        ]
        out["notes"] = [{**n, "why": ""} for n in out.get("notes", [])]
        out["history"] = [{**h, "why": ""} for h in out["history"]]
    return out


def _scrub_chain(store: MemoryStore, chain: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    nodes = _pointer_nodes(store, [str(c["id"]) for c in chain])
    return [
        {**c, "text": ""} if nodes.get(str(c["id"]), {}).get("withheld") else dict(c) for c in chain
    ]


def _scrub_turns(store: MemoryStore, evidence: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    sealed = {
        str(r[0])
        for r in _rows(
            store,
            "SELECT id FROM mem_turns WHERE list_contains(?, id) "
            "AND (list_contains(?, sensitivity) OR text = '')",
            [[str(e.get("id", "")) for e in evidence], list(policy.withheld_labels())],
        )
    }
    return [{**e, "text": ""} if str(e.get("id")) in sealed else dict(e) for e in evidence]


def _decay(stub: Mapping[str, Any]) -> dict[str, object]:
    """How a pointer fades (ADR-059): half-life, strength, and days left above the floor."""
    kind = str(stub.get("kind", ""))
    half_life = float(decay.HALF_LIFE_DAYS.get(kind, 45.0))
    strength = float(stub.get("strength", 0.0))
    status = str(stub.get("status", ""))
    if status == "decayed":
        state = "decayed"
    elif stub.get("human"):
        state = "kept by a person"
    elif strength < FADING:
        state = "fading"
    else:
        state = "fresh"
    left = (
        round(half_life * math.log2(strength / decay.FLOOR), 1)
        if strength > decay.FLOOR and status == "active"
        else 0.0
    )
    return {
        "state": state,
        "strength": round(strength, 3),
        "half_life_days": half_life,
        "floor": decay.FLOOR,
        "days_until_floor": left,
    }


def _statement_evidence(store: MemoryStore, root: Path, node_id: str) -> list[dict[str, object]]:
    assets = _assets(store, root)
    try:
        rows = _rows(
            store,
            "SELECT role, asset_id, text FROM evidence WHERE statement_id = ? ORDER BY ordinal",
            [node_id],
        )
    except Exception:
        return []
    return [
        {
            "role": str(r[0]),
            "asset": str(r[1]),
            "path": assets.get(str(r[1]), ""),
            "quote": clip(str(r[2] or ""), 400),
        }
        for r in rows
    ]


def _episode_detail(store: MemoryStore, node_id: str, *, withheld: bool) -> dict[str, object]:
    rows = _rows(
        store,
        "SELECT summary, files, first_seq, last_seq, sensitivity FROM mem_episodes WHERE id = ?",
        [node_id],
    )
    if not rows:
        raise EngineError("CTX-QRY-001")
    summary, files, first, last, sensitivity = rows[0]
    hidden = withheld or not policy.shows_text(str(sensitivity))
    try:
        paths = [] if hidden else json.loads(str(files))
    except ValueError:
        paths = []
    return {
        "summary": "" if hidden else clip(str(summary), 1200),
        "files": sorted({str(p) for p in paths})[:50],
        "turns": int(last) - int(first) + 1,
        "pointers": sorted({p for p, _, _ in _pointers_citing(store, episodes=[node_id])}),
    }


def _links_of(store: MemoryStore, node_id: str) -> list[dict[str, object]]:
    rows = _rows(
        store,
        "SELECT src_id, dst_id, link_type, weight, basis FROM mem_links "
        "WHERE (src_id = ? OR dst_id = ?) AND link_type <> 'linked' "
        "ORDER BY link_type, weight DESC LIMIT 200",
        [node_id, node_id],
    )
    out: list[dict[str, object]] = []
    for src, dst, kind, weight, basis in rows:
        item: dict[str, object] = {
            "src": str(src),
            "dst": str(dst),
            "type": str(kind),
            "weight": round(float(weight), 3),
        }
        if kind == "human":
            try:
                item["tx"] = json.loads(str(basis)).get("tx", "")
            except ValueError:
                item["tx"] = ""
        out.append(item)
    return out


# -- helpers -------------------------------------------------------------------------------------


def _cap(limit: int) -> int:
    return max(1, min(int(limit), MAX_LIMIT))


def _window(filters: Filters) -> tuple[datetime | None, datetime | None]:
    def naive(moment: datetime | None) -> datetime | None:
        return moment.astimezone(now_utc().tzinfo).replace(tzinfo=None) if moment else None

    return naive(filters.since), naive(filters.until)
