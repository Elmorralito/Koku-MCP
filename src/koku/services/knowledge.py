"""Node-level reads and writes of the second brain: statements, memory nodes, the map.

This is the service legacy-item extends with correct, deactivate and annotate. Recording keeps
the evidence rule (docs/v1/17 §5 rule 3): a fact or insight is stored only when its quote
occurs in a stored asset.

Sensitivity handling: statement text, quotes and node bodies are user content. They are stored
encrypted or returned to the caller, and never logged. Events carry ids and counts only.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path

from koku.contracts import counts_of
from koku.engine import brain
from koku.engine.errors import EngineError
from koku.engine.recording import (
    RECORD_ASSERTER,
    RECORD_RULE,
    quotable_text,
    recorded,
    rejected,
)
from koku.graph.build import link_statements
from koku.memory import candidates as teaching
from koku.memory import teach
from koku.memory.store import MemoryStore, now_utc
from koku.memory.teaching_v2 import QuickLearnEntry, build_quick_learn_entry

__all__ = ["KnowledgeService", "QuickLearnEntry", "build_quick_learn_entry"]
from koku.mining.quotes import quote_occurs
from koku.model.enums import EdgeType, StatementStatus, StatementType
from koku.model.records import Edge
from koku.security.keys import generate_data_key
from koku.services.base import Service, interactive, locked
from koku.services.encoders import Encoders
from koku.services.handles import EnvironmentHandles
from koku.services.policy import PolicyService
from koku.services.runtime import Runtime
from koku.services.session import SessionService
from koku.services.signals import RecallSignals
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo, ConceptRepo, EdgeRepo, StatementRepo

#: What ``record`` may store, by the ``kind`` a caller names (ADR-027).
_RECORD_KINDS = {"fact": StatementType.FACT, "insight": StatementType.INSIGHT}


class KnowledgeService(Service):
    """Statements and memory nodes, and the teaching protocol (ADR-069).

    Get, record, forget, verify; the map and download origins; teaching candidates, explain,
    preview, apply and the audit log.
    """

    def __init__(  # noqa: PLR0917
        self,
        rt: Runtime,
        handles: EnvironmentHandles,
        session: SessionService,
        policy: PolicyService,
        encoders: Encoders | None = None,
        signals: RecallSignals | None = None,
    ) -> None:
        super().__init__(rt, handles)
        self._session = session
        self._policy = policy
        self._encoders = encoders
        self._signals = signals if signals is not None else RecallSignals()

    @interactive
    @locked
    def statement(self, env_id: str, statement_id: str, level: str) -> dict[str, object]:
        """One statement at ``level``. The body contains user content; do not log it."""
        if level not in {"statement", "evidence", "asset", "section"}:
            raise EngineError("CTX-QRY-002")

        def read(env: EnvironmentFile) -> dict[str, object]:
            statement = StatementRepo(env).get_statement(statement_id)
            if statement is None:
                raise EngineError("CTX-QRY-001")
            body: dict[str, object] = {
                "id": statement.id,
                "type": statement.type.value,
                "text": statement.text,
                "trust": statement.trust,
                "status": statement.status.value,
            }
            if level == "statement":
                return body
            body["evidence"] = [
                {"role": span.role.value, "quote": span.text or "", "asset_id": span.asset_id}
                for span in statement.evidence
            ]
            if level == "section":
                body["section"] = "\n".join(span.text or "" for span in statement.evidence)
            if level == "asset":
                asset = AssetRepo(env).get_asset(statement.evidence[0].asset_id)
                if asset is not None:
                    body["asset"] = {"id": asset.id, "uri": asset.uri, "kind": asset.kind.value}
            return body

        return self.handles.with_env(env_id, read)

    @interactive
    @locked
    def record(
        self,
        env_id: str,
        text: str,
        evidence_quote: str,
        asset_uri: str,
        scope: str,
        *,
        kind: str = "fact",
        session_id: str = "",
    ) -> dict[str, object]:
        """Store a fact or insight whose quote occurs in a stored asset; reject or queue it.

        ``scope="session"`` instead keeps a pinned item, decision or open item stated in the
        conversation (``kind`` ``pinned``, ``decision`` or ``open``; no asset, no quote) for
        the compaction card (:mod:`koku.engine.session`); it never enters a pack.

        ``text`` and ``evidence_quote`` are user content. They are stored, not logged.
        Rejected with ``CTX-REC-030`` (docs/v1/23), and neither stored nor queued, when either
        looks like a credential or when the quote does not occur in the asset after NFC and
        whitespace folding (docs/v1/17 §5 rule 3). Queued as a review item holding only the uri
        and a reason when the asset is not stored or its text cannot be read. ``asset_uri``
        resolves like a ``modify`` anchor: an absolute match first, then a path relative to the
        environment root when that is unambiguous (``EnvironmentFile.find_asset_by_uri``).

        A stored statement is agent output: ADR-008 author kind ``ai_draft``, asserted by the
        agent rather than by the asset it quotes, so its trust stays below the 0.7 authority
        bar. Its edges are linked and the ``fts`` index rebuilt, so it is searchable at once.

        ``kind`` is ``fact`` (the default) or ``insight`` (ADR-027): distilled knowledge about
        why something is so, with the same evidence rule and trust. Recording the same text again
        under another kind retypes the stored statement instead of storing a second one.
        """
        if scope == "session":
            return self._session.record_item(env_id, text, kind, session_id)
        if not text.strip() or not evidence_quote.strip() or not asset_uri.strip():
            raise EngineError("CTX-QRY-002")
        if kind not in _RECORD_KINDS:
            raise EngineError("CTX-QRY-002")
        if scope != "environment":
            raise EngineError("CTX-QRY-002")
        if not self._policy.may_store(text, evidence_quote):
            return rejected("secret_like")

        def write(env: EnvironmentFile) -> dict[str, object]:
            statement_repo = StatementRepo(env)
            asset = AssetRepo(env).find_asset_by_uri(asset_uri)
            if asset is None:
                return rejected("asset_unknown")
            source = quotable_text(env, asset)
            if source is None:
                return rejected("quote_unverified")
            if not quote_occurs(evidence_quote, source):
                return rejected("quote_not_found")
            # A retry after CTX-IPC-001 must not store the same record twice: the engine may
            # have committed the first call before the caller gave up.
            for existing in statement_repo.statements_for_asset(asset.id):
                if (
                    existing.asserted_by == RECORD_ASSERTER
                    and existing.status is StatementStatus.ACTIVE
                    and existing.text == text
                ):
                    if existing.type is not _RECORD_KINDS[kind]:
                        statement_repo.retype_statement(existing.id, _RECORD_KINDS[kind])
                        self.handles.publish(env_id, "statement.retyped", (existing.id,), env=env)
                    return {"result_type": "stored", "id": existing.id}
            statement = recorded(
                asset.id,
                asset.domain,
                asset.sensitivity,
                text,
                evidence_quote,
                kind=_RECORD_KINDS[kind],
            )
            statement_repo.insert_statement(statement)
            EdgeRepo(env).add_edge(
                Edge(
                    asset.id,
                    statement.id,
                    EdgeType.CONTAINS,
                    provenance=RECORD_RULE,
                    created_at=statement.provenance.extracted_at,
                )
            )
            link_statements(env, [statement.id])
            env.rebuild_fts()
            self.rt.mark_dirty(env_id)
            self.handles.publish(env_id, "statement.recorded", (statement.id,), env=env)
            return {"result_type": "stored", "id": statement.id}

        return self.handles.with_env(env_id, write)

    @interactive
    @locked
    def map(self, env_id: str) -> dict[str, object]:
        """``ctx://map`` body. Concept names are content; there are no timestamps."""

        def read(env: EnvironmentFile) -> dict[str, object]:
            concepts: list[dict[str, object]] = []
            for concept in ConceptRepo(env).list_concepts():
                if concept.is_root or concept.sense_of is not None:
                    continue
                concepts.append(
                    {
                        "id": concept.id,
                        "name": concept.name,
                        "statements": len(EdgeRepo(env).edges_to(concept.id, [EdgeType.ABOUT])),
                    }
                )
            concepts.sort(key=lambda item: str(item["id"]))
            counts: Counter[str] = Counter()
            for statement in StatementRepo(env).list_statements():
                counts[statement.type.value] += 1
            return {
                "environment_id": env_id,
                "schema_version": env.schema_version,
                "concepts": concepts,
                "statement_types": dict(sorted(counts.items())),
                "plans": ["assess", "compare", "define", "modify", "why"],
            }

        return self.handles.with_env(env_id, read)

    @locked
    def origins(self, env_id: str) -> dict[str, object]:
        """Assets with an operating-system download origin on record (ADR-053). No content."""
        self.handles.require(env_id)

        def read(env: EnvironmentFile) -> dict[str, object]:
            asset_repo = AssetRepo(env)
            items = []
            for asset in asset_repo.list_assets():
                found = asset_repo.origin_of(asset.id)
                if found:
                    items.append({"uri": asset.uri, **found})
            return {"origins": items}

        return self.handles.with_env(env_id, read)

    @interactive
    @locked
    def node(self, env_id: str, node_id: str, level: str = "node") -> dict[str, object]:
        """``ctx_get`` for memory ids. The result holds redacted user content."""
        return self.handles.with_env(env_id, partial(brain.get_node, node_id=node_id, level=level))

    @locked
    def forget(self, env_id: str, node_id: str, reason: str = "") -> dict[str, object]:
        """Forget a memory node (CLI only, ADR-059)."""
        body = self.handles.with_env(env_id, partial(brain.forget, node_id=node_id, reason=reason))
        self.handles.publish(env_id, "node.forgotten", (node_id,))
        return body

    @locked
    def verify(self, env_id: str, limit: int = 200) -> dict[str, object]:
        """Re-check stored raw-span hashes against the sources. Counts only."""
        counts = self.handles.with_env(env_id, partial(brain.verify, limit=limit))
        self.handles.publish(env_id, "node.verified", counts=counts)
        return dict(counts)

    # -- teaching (ADR-069) ---------------------------------------------------------------------

    def _guard(self) -> teach.Guard:
        return teach.Guard(may_store=self._policy.may_store, redactor=self._policy.redactor())

    @interactive
    @locked
    def candidates(
        self, env_id: str, limit: int = 5, reasons: Sequence[str] = ()
    ) -> dict[str, object]:
        """One topic cluster of questions worth asking. Holds redacted user content; not logged."""
        unanswered = self._signals.recent(env_id)

        def read(env: EnvironmentFile) -> dict[str, object]:
            return teaching.candidates(
                MemoryStore(env),
                when=now_utc(),
                limit=limit,
                unanswered=unanswered,
                reasons=reasons,
            )

        return self.handles.with_env(env_id, read)

    @interactive
    @locked
    def explain(self, env_id: str, node_id: str) -> dict[str, object]:
        """A node's trust parts, supersession chain, audit history and notes. User content."""
        return self.handles.with_env(env_id, partial(teach.explain, node_id=node_id))

    @interactive
    @locked
    def teach_preview(self, env_id: str, draft: Mapping[str, object]) -> dict[str, object]:
        """The exact change ``draft`` would make and its ``base``; writes nothing."""
        parsed = teach.Draft.of(draft)
        if parsed.action == "skip" and not parsed.node_id and draft.get("query"):
            return {"action": "skip", "targets": [], "changes": [], "base": ""}
        guard = self._guard()
        return self.handles.with_env(
            env_id, lambda env: teach.preview(env, parsed, guard, when=now_utc())
        )

    @interactive
    @locked
    def teach_apply(
        self, env_id: str, draft: Mapping[str, object], actor: str = "mcp"
    ) -> dict[str, object]:
        """Apply an approved ``draft``: one audit row and one event. Refuses ``forget``.

        The approval itself is the caller's: the shim's elicitation, the UI's button or the
        CLI's prompt (ADR-069 D1, D7). The engine checks the rules and ``base``.
        """
        parsed = teach.Draft.of(draft)
        query = draft.get("query")
        query = query if isinstance(query, str) else ""
        if parsed.action == "skip" and query and not parsed.node_id:
            self._signals.answered(env_id, query)  # an unanswered question nobody can answer now
            return {"result_type": "skipped", "action": "skip", "ids": []}
        guard = self._guard()
        root = Path(self.handles.require(env_id).root)
        embedder = self._encoders.get(root) if self._encoders is not None else None
        body = self.handles.with_env(
            env_id,
            lambda env: teach.apply(env, parsed, guard, actor=actor, embedder=embedder),
        )
        if query:
            self._signals.answered(env_id, query)
        event = str(body.get("event") or "")
        if event:
            self.rt.mark_dirty(env_id)
            ids = body.get("ids")
            self.handles.publish(env_id, event, tuple(ids) if isinstance(ids, list) else ())
        return body

    @interactive
    @locked
    def mine_focus(self, env_id: str, text: str, sources: Sequence[str]) -> dict[str, object]:
        """Mine stored sessions with ``text`` as the focus. Counts only; no model call."""
        from koku.mining.focus import mine  # noqa: PLC0415

        def work(env: EnvironmentFile) -> dict[str, object]:
            return mine(MemoryStore(env), self._policy.redactor(), text, list(sources), now_utc())

        body = self.handles.with_env(env_id, work)
        counts = counts_of(body)
        self.handles.publish(
            env_id,
            "pointers.generated",
            counts={key: counts.get(key, 0) for key in ("episodes", "questions")},
        )
        return body

    @locked
    def teach_log(self, env_id: str, node_id: str = "", limit: int = 50) -> dict[str, object]:
        """The audit log, newest first, without the before/after rows (CLI, UI).

        ``answered`` is the count of decisions still in force, for the whole environment.
        """

        def read(env: EnvironmentFile) -> dict[str, object]:
            return {
                "entries": teach.log(env, node_id=node_id, limit=limit),
                "answered": teach.answered_count(env),
            }

        return self.handles.with_env(env_id, read)

    def learn(
        self,
        vault_id: str,
        *,
        summary: str,
        detail: str = "",
        kind: str = "domain_fact",
        sensitivity: str = "internal",
    ) -> dict[str, object]:
        """Proactive synchronous learn on a 3-tier vault (Teaching Loop v2)."""
        if vault_id == "brain":
            with self.rt.registry_lock:
                if self.handles.registry.get_vault("brain") is None:
                    rel = "vaults/brain.duckdb"
                    target = self.handles.data_dir / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    dkey = generate_data_key()
                    created = EnvironmentFile.create(target, dkey)
                    created.close()
                    self.handles.registry.register_vault(
                        vault_id="brain",
                        vault_kind="brain",
                        name="Global Brain",
                        file_name=rel,
                        data_key=dkey,
                    )
        embedder = self._encoders.get(None) if self._encoders is not None else None
        redactor = self._policy.redactor()
        with self.rt.vault_lock(vault_id):
            res = self.handles.with_vault(
                vault_id,
                lambda env: teach.learn(
                    MemoryStore(env),
                    summary=summary,
                    detail=detail,
                    kind=kind,
                    sensitivity=sensitivity,
                    embedder=embedder,
                    redactor=redactor,
                ),
            )
        self.handles.events.publish("node.added", vault_id, ids=(str(res["id"]),))
        return res

    def distill_card(
        self,
        vault_id: str,
        *,
        card_id: str,
        card_kind: str = "doc_digest",
        summary: str,
        source_urns: Sequence[str] = (),
    ) -> dict[str, object]:
        """Distill a compact Context Card into ``vault_id`` (Teaching Loop v2)."""
        redactor = self._policy.redactor()
        with self.rt.vault_lock(vault_id):
            res = self.handles.with_vault(
                vault_id,
                lambda env: teach.distill_context_card(
                    MemoryStore(env),
                    card_id=card_id,
                    card_kind=card_kind,
                    scope_id=vault_id,
                    summary=summary,
                    source_urns=source_urns,
                    redactor=redactor,
                ),
            )
        self.handles.events.publish("card.updated", vault_id, ids=(str(res["card_id"]),))
        return res

    def vault_candidates(
        self, vault_id: str, *, active_project: bool = True
    ) -> list[dict[str, object]]:
        """Teaching Loop v2 candidates for one 3-tier vault."""
        with self.rt.vault_lock(vault_id):
            pack = self.handles.with_vault(
                vault_id,
                lambda env: teaching.candidates(
                    MemoryStore(env),
                    when=now_utc(),
                    active_project=active_project,
                ),
            )
        raw = pack.get("candidates", [])
        return list(raw) if isinstance(raw, list) else []
