"""Read models of the knowledge graph for the explorer.

Every verb is a read: the views are computed from the environment file when asked, capped in
size (level of detail), and write nothing. A person's ``link`` and ``unlink`` are teaching
actions (``KnowledgeService.teach_apply``), not graph verbs.

Sensitivity handling: views hold redacted node text. They are returned to the local explorer
and never logged; ``sealed`` and forgotten nodes are placeholders without text.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from koku.memory import graph
from koku.memory.store import MemoryStore
from koku.services.base import Service, interactive, locked
from koku.services.handles import EnvironmentHandles
from koku.services.me import MeService
from koku.services.runtime import Runtime
from koku.storage.environment import EnvironmentFile


class GraphService(Service):
    """The explorer's projections: overview, a view, the timeline, neighbours, node detail."""

    def __init__(self, rt: Runtime, handles: EnvironmentHandles, me_node: MeService) -> None:
        super().__init__(rt, handles)
        self._me = me_node

    def _root(self, env_id: str) -> Path:
        return Path(self.handles.require(env_id).root)

    def _has_me(self) -> bool:
        try:
            return self._me.record() is not None
        except Exception:  # a broken Me registry never hides the graph
            return False

    @interactive
    @locked
    def view(  # noqa: PLR0917
        self,
        env_id: str,
        projection: str = "overview",
        key: str = "",
        filters: Mapping[str, object] | None = None,
        limit: int = graph.LIMIT,
        offset: int = 0,
    ) -> dict[str, object]:
        """One projection of the graph, at most ``limit`` nodes. User content; not logged."""
        parsed = graph.Filters.of(filters or {})
        root = self._root(env_id)
        me = self._has_me()

        def read(env: EnvironmentFile) -> dict[str, object]:
            return graph.view(
                MemoryStore(env), root, projection, key, parsed, limit=limit, offset=offset, me=me
            )

        return self.handles.with_env(env_id, read)

    @interactive
    @locked
    def timeline(
        self,
        env_id: str,
        filters: Mapping[str, object] | None = None,
        bucket: str = "week",
        limit: int = graph.LIMIT,
    ) -> dict[str, object]:
        """Counts per time bucket, and the items when there are few. User content; not logged."""
        parsed = graph.Filters.of(filters or {})
        return self.handles.with_env(
            env_id,
            lambda env: graph.timeline(MemoryStore(env), parsed, bucket=bucket, limit=limit),
        )

    @interactive
    @locked
    def neighbors(
        self,
        env_id: str,
        node_id: str,
        filters: Mapping[str, object] | None = None,
        limit: int = graph.LIMIT,
    ) -> dict[str, object]:
        """Everything one edge from ``node_id``. User content; not logged."""
        parsed = graph.Filters.of(filters or {})
        root = self._root(env_id)
        return self.handles.with_env(
            env_id,
            lambda env: graph.neighbors(MemoryStore(env), root, node_id, parsed, limit=limit),
        )

    @interactive
    @locked
    def detail(self, env_id: str, node_id: str) -> dict[str, object]:
        """One node: what it is, its trust and decay, evidence, chain, links and history."""
        root = self._root(env_id)
        return self.handles.with_env(
            env_id, lambda env: graph.detail(MemoryStore(env), root, node_id)
        )
