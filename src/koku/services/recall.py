"""Read-only retrieval: v1 plans, memory recall, and pointers.

Recall is read-only.

Sensitivity handling: packs hold statement text and redacted user content. They are returned
to the caller and never logged.
"""

from __future__ import annotations

import copy
import time
from collections import Counter, OrderedDict
from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path

from koku.engine import brain, me
from koku.engine.errors import EngineError
from koku.retrieval.plans import QueryError, run_plan
from koku.services.base import Service, interactive, locked
from koku.services.encoders import Encoders
from koku.services.handles import EnvironmentHandles
from koku.services.me import MeService
from koku.services.runtime import Runtime
from koku.services.signals import RecallSignals
from koku.storage.environment import EnvironmentFile

#: Recall results kept for a repeated question: how many, and for how long. Any
#: event (a cycle, a teaching action, a forget) empties the cache, so an answer is never stale.
CACHE_SIZE = 64
CACHE_SECONDS = 300.0


class RecallService(Service):
    """Plans, memory recall and pointers."""

    def __init__(
        self,
        rt: Runtime,
        handles: EnvironmentHandles,
        encoders: Encoders,
        me_node: MeService,
        signals: RecallSignals | None = None,
    ) -> None:
        super().__init__(rt, handles)
        self._encoders = encoders
        self._me = me_node
        self._signals = signals if signals is not None else RecallSignals()
        self._cache: OrderedDict[tuple[object, ...], tuple[int, float, dict[str, object]]] = (
            OrderedDict()
        )
        self.stats: Counter[str] = Counter()

    @interactive
    @locked
    def query(
        self,
        env_id: str,
        plan: str,
        params: Mapping[str, str],
        max_tokens: int,
    ) -> dict[str, object]:
        """Run a Phase 1 plan. The returned pack contains statement text; do not log it.

        ``params["sealed"]`` names the sealed scopes to search, comma separated; only ``me`` is
        known (ADR-048). Without it, a pack only says that a Me node exists.
        """
        plan_params = {key: value for key, value in params.items() if key != "sealed"}

        def read(env: EnvironmentFile) -> dict[str, object]:
            try:
                return self._answer(env, env_id, plan, plan_params, max_tokens)
            except QueryError as exc:
                raise EngineError(exc.code) from None

        body = self.handles.with_env(env_id, read)
        wanted = {part.strip() for part in params.get("sealed", "").split(",")}
        return self._me.with_me(env_id, body, asked=me.NAME in wanted)

    def _answer(
        self,
        env: EnvironmentFile,
        env_id: str,
        plan: str,
        params: Mapping[str, str],
        max_tokens: int,
    ) -> dict[str, object]:
        """One plan run."""
        return run_plan(
            env,
            plan,
            params,
            max_tokens=max_tokens,
            unmined=self.handles.unmined(env, env_id) if plan == "define" else (),
        ).to_dict()

    @interactive
    @locked
    def memory(  # noqa: PLR0917
        self,
        env_id: str,
        query: str,
        budget: int = 1200,
        since: str = "",
        until: str = "",
        kinds: Sequence[str] = (),
        sources: Sequence[str] = (),
    ) -> dict[str, object]:
        """``ctx_recall``. The result holds redacted user content; do not log it.

        A question asked again before anything changed is answered from the cache (counted as
        ``repeated`` in :attr:`stats`, with the tokens each answer delivered).
        """
        root = Path(self.handles.require(env_id).root)
        encoder = self._encoders.get(root)
        key = (env_id, encoder.model_id, query, budget, since, until, tuple(kinds), tuple(sources))
        cached = self._cached(key)
        self.stats["calls"] += 1
        if cached is not None:
            self.stats["repeated"] += 1
            self._count(env_id, query, cached)
            return cached
        body = self.handles.with_env(
            env_id,
            partial(
                brain.recall_memory,
                embedder=encoder,
                query=query,
                budget=budget,
                since=since,
                until=until,
                kinds=kinds,
                sources=sources,
            ),
        )
        body["env"] = env_id
        self._keep(key, body)
        self._count(env_id, query, body)
        return body

    def _count(self, env_id: str, query: str, body: Mapping[str, object]) -> None:
        tokens = body.get("tokens")
        self.stats["tokens_delivered"] += tokens if isinstance(tokens, int) else 0
        verdict = body.get("sufficiency")
        if isinstance(verdict, dict) and verdict.get("verdict") == "INSUFFICIENT":
            self.stats["insufficient"] += 1
            self._signals.unanswered(env_id, query)  # a teaching candidate (ADR-069 D6)

    def _cached(self, key: tuple[object, ...]) -> dict[str, object] | None:
        found = self._cache.get(key)
        if found is None:
            return None
        seq, at, body = found
        if seq != self.handles.events.last_seq or time.monotonic() - at > CACHE_SECONDS:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        return copy.deepcopy(body)

    def _keep(self, key: tuple[object, ...], body: dict[str, object]) -> None:
        self._cache[key] = (self.handles.events.last_seq, time.monotonic(), copy.deepcopy(body))
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)

    @interactive
    @locked
    def memory_explain(  # noqa: PLR0917
        self,
        env_id: str,
        query: str,
        budget: int = 1200,
        since: str = "",
        until: str = "",
        kinds: Sequence[str] = (),
        sources: Sequence[str] = (),
    ) -> dict[str, object]:
        """Recall with every candidate's ranking factors.

        The same ranking as :meth:`memory`. A diagnostic: it is not a question the person asked
        the brain, so an INSUFFICIENT verdict here is not kept as a teaching signal.
        """
        root = Path(self.handles.require(env_id).root)
        body = self.handles.with_env(
            env_id,
            partial(
                brain.recall_memory,
                embedder=self._encoders.get(root),
                query=query,
                budget=budget,
                since=since,
                until=until,
                kinds=kinds,
                sources=sources,
                explain=True,
            ),
        )
        body["env"] = env_id
        return body

    @interactive
    @locked
    def pointers(
        self,
        env_id: str,
        kind: str = "",
        topic: str = "",
        budget: int = 800,
        include_history: bool = False,
    ) -> dict[str, object]:
        """``ctx_pointers``. The result holds redacted user content; do not log it."""
        root = Path(self.handles.require(env_id).root)
        encoder = self._encoders.get(root)
        body = self.handles.with_env(
            env_id,
            partial(
                brain.list_pointers,
                embedder=encoder,
                kind=kind,
                topic=topic,
                budget=budget,
                include_history=include_history,
            ),
        )
        body["env"] = env_id
        return body
