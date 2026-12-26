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
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import cast

from koku.engine import brain, me
from koku.engine.errors import EngineError
from koku.memory.federated import (
    L0_DEFAULT_BUDGET,
    CrossRefEdge,
    FederatedCandidate,
    Scope,
    SessionLedger,
    pack_federated,
)
from koku.memory.recall import (
    KINDS,
    Query,
    candidates_for_federation,
    parse_when,
)
from koku.memory.store import CONTENT_POLICY, MemoryStore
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
        self._ledger = SessionLedger()
        self.stats: Counter[str] = Counter()

    def reset_session(self, agent_id: str, session_id: str) -> None:
        """Clear delivered URN ledger for ``(agent_id, session_id)`` (e.g. after compaction)."""
        self._ledger.reset(agent_id, session_id)

    def token_economy(self, *, vault_id: str | None = None) -> dict[str, object]:
        """Aggregate counts-only Token Economy ROI metrics (never holds user content)."""
        with self.rt.registry_lock:
            totals = self.handles.registry.token_economy_summary(vault_id=vault_id)
        queries = totals["queries"]
        delivered = totals["tokens_delivered"]
        saved = totals["dedup_saved"] + totals["cutoff_saved"] + totals["est_source_avoided"]
        denom = delivered + saved
        return {
            **totals,
            "hit_rate": round(totals["hits"] / queries, 3) if queries else 0.0,
            "avg_tokens": round(delivered / queries, 1) if queries else 0.0,
            "savings_pct": round((saved / denom) * 100.0, 1) if denom else 0.0,
        }

    @interactive
    def federated_memory(  # noqa: PLR0915
        self,
        env_id: str,
        query: str,
        *,
        budget: int = L0_DEFAULT_BUDGET,
        agent_id: str = "default",
        session_id: str = "",
        include_global: bool = True,
        since: str = "",
        until: str = "",
        kinds: Sequence[str] = (),
        sources: Sequence[str] = (),
        explain: bool = False,
    ) -> dict[str, object]:
        """Python-side 3-tier federated recall (project -> workspace -> global brain).

        Acquires each vault's own ``vault_lock`` only for its local SQL read, runs optional
        FlashRank cross-encoder reranking outside all locks, applies specificity overrides and
        session deduplication, and logs counts-only Token Economy telemetry.
        """
        if not query.strip():
            raise EngineError("CTX-MEM-102")
        if any(kind not in KINDS for kind in kinds):
            raise EngineError("CTX-MEM-104")
        start_dt, end_dt = parse_when(since), parse_when(until, end=True)
        if (since.strip() and start_dt is None) or (until.strip() and end_dt is None):
            raise EngineError("CTX-MEM-104")

        started = time.perf_counter()
        with self.rt.registry_lock:
            chain = self.handles.vault_chain(env_id, include_global=include_global)
            rec = self.handles.registry.get(env_id)
            root = Path(rec.root) if rec is not None else None

        encoder = self._encoders.get(root)
        q = Query(
            text=query[:2000],
            budget=max(100, min(int(budget), 8000)),
            since=start_dt,
            until=end_dt,
            kinds=tuple(kinds),
            sources=tuple(brain.source_name(s) for s in sources),
        )

        all_candidates: list[FederatedCandidate] = []
        all_edges: list[CrossRefEdge] = []
        context_cards: list[dict[str, object]] = []
        used_encoder = "fts-only"

        for scope_str, vault_id in chain:
            scope = cast(Scope, scope_str)
            prefix = "brain" if scope == "global" else vault_id
            with self.rt.vault_lock(vault_id):
                cands, edges, cards, enc = self.handles.with_vault(
                    vault_id,
                    lambda env, sc=scope, pf=prefix: candidates_for_federation(  # type: ignore[misc]
                        MemoryStore(env), q, encoder, scope=sc, vault_prefix=pf
                    ),
                )
            all_candidates.extend(cands)
            all_edges.extend(edges)
            if enc != "fts-only":
                used_encoder = enc
            for card in cards:
                card_urn = f"{prefix}:{card['card_id']}"
                if session_id and self._ledger.has(agent_id, session_id, card_urn):
                    continue
                context_cards.append({**card, "scope": scope, "urn": card_urn})

        # Optional local FlashRank cross-encoder reranking strictly OUTSIDE vault locks.
        reranker = self._encoders.reranker()
        ce_scores: dict[str, float] | None = None
        reranker_name = "none"
        if reranker is not None and all_candidates:
            try:
                passages = [(c.urn, c.text) for c in all_candidates[:40]]
                ce_scores = reranker.rerank(q.text, passages)
                reranker_name = getattr(reranker, "model_name", "flashrank")
            except Exception:
                ce_scores = None

        packed = pack_federated(
            all_candidates,
            edges=all_edges,
            budget=q.budget,
            ledger=self._ledger if session_id else None,
            agent_id=agent_id,
            session_id=session_id,
            ce_scores=ce_scores,
        )
        if session_id and context_cards:
            self._ledger.mark(agent_id, session_id, [str(c["urn"]) for c in context_cards])

        hit = 1 if packed.verdict != "INSUFFICIENT" else 0
        with self.rt.registry_lock:
            self.handles.registry.record_token_economy(
                day=datetime.now(UTC).date().isoformat(),
                agent_id=agent_id,
                vault_id=env_id,
                queries=1,
                hits=hit,
                tokens_delivered=packed.tokens_delivered,
                dedup_saved=packed.dedup_saved,
                cutoff_saved=packed.cutoff_saved,
            )

        if packed.verdict == "INSUFFICIENT" and not explain:
            self._signals.unanswered(env_id, query)

        body: dict[str, object] = {
            "resultType": "complete",
            "env": env_id,
            "verdict": packed.verdict,
            "encoder": used_encoder,
            "reranker": reranker_name,
            "nodes": [
                {
                    "id": item.node_id,
                    "urn": item.canonical_urn or item.urn,
                    "scope": item.scope,
                    "kind": item.kind,
                    "text": item.text,
                    "trust": round(item.trust, 3),
                    "strength": round(item.strength, 3),
                }
                for item in packed.items
            ],
            "context_cards": context_cards,
            "already_in_context": list(packed.already_in_context),
            "overridden_count": len(packed.overridden),
            "tokens": packed.tokens_delivered,
            "dedup_saved": packed.dedup_saved,
            "cutoff_saved": packed.cutoff_saved,
            "content_policy": CONTENT_POLICY,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        }
        if explain:
            body["explain"] = {
                "vault_chain": [{"scope": s, "vault_id": v} for s, v in chain],
                "overridden": list(packed.overridden),
                "candidate_count": len(all_candidates),
                "reranker": reranker_name,
            }
        return body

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
