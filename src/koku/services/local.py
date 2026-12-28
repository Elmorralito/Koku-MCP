"""The service container and the in-process ``Client``: the CLI's engine when no daemon runs.

:class:`LocalClient` keeps the :class:`koku.engine.client.Client` method names, so a command
works the same over the socket or in process. Each method is one call on one service.

Sensitivity handling: arguments and results pass through unchanged; see each service.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from koku.services.authz import AuthzService
from koku.services.connector_sync import ConnectorSyncService
from koku.services.encoders import Encoders
from koku.services.environment import EnvironmentService
from koku.services.events import EventBus
from koku.services.graph import GraphService
from koku.services.handles import EnvironmentHandles
from koku.services.ingest import IngestService
from koku.services.keys import KeyService
from koku.services.knowledge import KnowledgeService
from koku.services.me import MeService
from koku.services.membrane import ProviderMembrane
from koku.services.orchestration import OrchestrationService
from koku.services.plugins import PluginService
from koku.services.pointer import PointerService
from koku.services.policy import PolicyService
from koku.services.recall import RecallService
from koku.services.runtime import Runtime
from koku.services.scheduler import SchedulerService
from koku.services.session import SessionService


@dataclass(frozen=True, slots=True)
class Services:
    """Every service of one engine. ``contracts.METHODS`` names them by these attributes."""

    runtime: Runtime
    handles: EnvironmentHandles
    events: EventBus
    policy: PolicyService
    encoders: Encoders
    environment: EnvironmentService
    keys: KeyService
    me: MeService
    session: SessionService
    knowledge: KnowledgeService
    recall: RecallService
    graph: GraphService
    ingest: IngestService
    pointer: PointerService
    scheduler: SchedulerService
    authz: AuthzService
    plugins: PluginService
    membrane: ProviderMembrane
    orchestration: OrchestrationService
    connector_sync: ConnectorSyncService


class LocalClient:
    """The ``Client`` protocol over in-process services."""

    services: Services

    def __init__(self, services: Services) -> None:
        self.services = services

    # -- environment -------------------------------------------------------------------------

    def setup(self, root: Path, domain: str, sensitivity: str) -> str:
        """:meth:`register` for callers that need only the environment id."""
        return str(self.register(root, domain, sensitivity)["env_id"])

    def register(
        self, root: Path, domain: str, sensitivity: str, env_id: str | None = None
    ) -> dict[str, object]:
        """Register ``root`` or move an environment to it (ADR-025)."""
        return self.services.environment.register(root, domain, sensitivity, env_id)

    def purge(self, env_id: str) -> dict[str, object]:
        """Delete ``env_id``: its registry entry with the key, and its files."""
        return self.services.environment.purge(env_id)

    def resolve(self, cwd: Path) -> str | None:
        """The environment whose root contains ``cwd``, preferring the longest root."""
        return self.services.environment.resolve(cwd)

    def status(self, env_id: str) -> dict[str, object]:
        """Counts and schema version. No statement text."""
        return self.services.environment.status(env_id)

    def environments(self) -> list[str]:
        """Registered environment ids, in id order."""
        return self.services.environment.environments()

    def release(self, env_id: str) -> None:
        """Close ``env_id``'s file if it is open; the next call reopens it."""
        self.services.environment.release(env_id)

    # -- keys --------------------------------------------------------------------------------

    def rotate_master(self) -> dict[str, object]:
        """Replace the keychain master and the registry key. No key material."""
        return self.services.keys.rotate_master()

    def rotate_key(self, env_id: str) -> dict[str, object]:
        """Re-encrypt one environment under a new data key. Ids only."""
        return self.services.keys.rotate(env_id)

    def issue_recovery_key(self, replace: bool = False) -> dict[str, object]:
        """Issue the recovery key. The result holds key material: show it once, never log it."""
        return self.services.keys.issue_recovery(replace)

    # -- Me node -----------------------------------------------------------------------------

    def me_init(self) -> dict[str, object]:
        """Create the sealed Me environment (ADR-048)."""
        return self.services.me.init()

    def me_add(self, text: str) -> dict[str, object]:
        """Store a fact about the user. Personal data; not logged."""
        return self.services.me.add(text)

    def me_list(self) -> dict[str, object]:
        """``enabled`` and the ``facts`` of the Me node (content)."""
        return self.services.me.facts()

    def me_forget(self, statement_id: str) -> dict[str, object]:
        """Stop serving one fact."""
        return self.services.me.forget(statement_id)

    def me_wipe(self) -> dict[str, object]:
        """Delete the Me environment and its key."""
        return self.services.me.wipe()

    # -- recall ------------------------------------------------------------------------------

    def query(
        self, env_id: str, plan: str, params: Mapping[str, str], max_tokens: int
    ) -> dict[str, object]:
        """Run a plan. The result contains statement text; do not log it."""
        return self.services.recall.query(env_id, plan, params, max_tokens)

    def memory_recall(  # noqa: PLR0917
        self,
        env_id: str,
        query: str,
        budget: int = 1200,
        since: str = "",
        until: str = "",
        kinds: Sequence[str] = (),
        sources: Sequence[str] = (),
    ) -> dict[str, object]:
        """``ctx_recall``. The result holds redacted user content; do not log it."""
        return self.services.recall.memory(env_id, query, budget, since, until, kinds, sources)

    def federated_recall(
        self,
        env_id: str,
        query: str,
        *,
        budget: int = 350,
        agent_id: str = "default",
        include_global: bool = True,
        since: str = "",
        until: str = "",
        kinds: Sequence[str] = (),
        sources: Sequence[str] = (),
        explain: bool = False,
    ) -> dict[str, object]:
        """Federated 3-tier recall (``brain_recall``). Redacted user content; do not log it."""
        return self.services.recall.federated_memory(
            env_id,
            query,
            budget=budget,
            agent_id=agent_id,
            include_global=include_global,
            since=since,
            until=until,
            kinds=kinds,
            sources=sources,
            explain=explain,
        )

    def orch_board(
        self,
        env_id: str,
        *,
        view: str = "next_steps",
        limit: int = 5,
        agent_id: str = "default",
    ) -> dict[str, object]:
        """Return ready DAG frontier steps or stage progress rollup."""
        return self.services.orchestration.board(env_id, view=view, limit=limit, agent_id=agent_id)

    def orch_act(
        self,
        env_id: str,
        *,
        agent_id: str = "default",
        params: Mapping[str, object],
    ) -> dict[str, object]:
        """Claim, release, update a step, or propose a project plan."""
        return self.services.orchestration.act(env_id, agent_id=agent_id, params=params)

    def sync_ingest(
        self,
        env_id: str,
        *,
        agent_id: str = "default",
        provider: str,
        items: Sequence[Mapping[str, object]],
    ) -> dict[str, object]:
        """Ingest redacted Tier-2 external snapshots."""
        return self.services.connector_sync.sync_ingest(
            env_id, agent_id=agent_id, provider=provider, items=items
        )

    def memory_pointers(
        self,
        env_id: str,
        kind: str = "",
        topic: str = "",
        budget: int = 800,
        include_history: bool = False,
    ) -> dict[str, object]:
        """``ctx_pointers``. The result holds redacted user content; do not log it."""
        return self.services.recall.pointers(env_id, kind, topic, budget, include_history)

    # -- knowledge ---------------------------------------------------------------------------

    def get_statement(self, env_id: str, statement_id: str, level: str) -> dict[str, object]:
        """One statement at ``level``. User content; do not log it."""
        return self.services.knowledge.statement(env_id, statement_id, level)

    def memory_get(self, env_id: str, node_id: str, level: str = "node") -> dict[str, object]:
        """``ctx_get`` for memory ids. Redacted user content."""
        return self.services.knowledge.node(env_id, node_id, level)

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
        """Store or reject a fact or insight, or keep a session item. Content; not logged."""
        return self.services.knowledge.record(
            env_id, text, evidence_quote, asset_uri, scope, kind=kind, session_id=session_id
        )

    def environment_map(self, env_id: str) -> dict[str, object]:
        """The ``ctx://map`` document."""
        return self.services.knowledge.map(env_id)

    def origins(self, env_id: str) -> dict[str, object]:
        """Assets with an operating-system download origin on record (ADR-053)."""
        return self.services.knowledge.origins(env_id)

    def memory_forget(self, env_id: str, node_id: str, reason: str = "") -> dict[str, object]:
        """Forget a memory node (CLI only, ADR-059)."""
        return self.services.knowledge.forget(env_id, node_id, reason)

    def memory_verify(self, env_id: str, limit: int = 200) -> dict[str, object]:
        """Re-check stored hashes against the sources. Counts only."""
        return self.services.knowledge.verify(env_id, limit)

    def policy_show(self) -> dict[str, object]:
        """The declared policy and the decisions counted so far (ADR-072). No content."""
        return self.services.policy.show()

    def policy_audit(self, days: int = 30) -> dict[str, object]:
        """Policy decision counts over the last ``days`` days. Codes and counts only."""
        return self.services.policy.audit(days)

    def boundary(self, env_id: str, op: str = "list", folder: str = "") -> dict[str, object]:
        """The environment's extra folders (ADR-072 D4). Paths only."""
        return self.services.environment.boundary(env_id, op, folder)

    def retention(
        self, env_id: str, days: int | None = None, *, clear: bool = False
    ) -> dict[str, object]:
        """This machine's retention for the environment (ADR-072 D5). Numbers only."""
        return self.services.environment.retention(env_id, days, clear=clear)

    def teach_candidates(
        self, env_id: str, limit: int = 5, reasons: Sequence[str] = ()
    ) -> dict[str, object]:
        """Teaching candidates (ADR-069). User content; not logged."""
        return self.services.knowledge.candidates(env_id, limit, reasons)

    def teach_explain(self, env_id: str, node_id: str) -> dict[str, object]:
        """Explain one node. User content; not logged."""
        return self.services.knowledge.explain(env_id, node_id)

    def teach_preview(self, env_id: str, draft: Mapping[str, object]) -> dict[str, object]:
        """Preview a teaching draft; writes nothing."""
        return self.services.knowledge.teach_preview(env_id, draft)

    def teach_apply(
        self, env_id: str, draft: Mapping[str, object], actor: str = "mcp"
    ) -> dict[str, object]:
        """Apply an approved teaching draft."""
        return self.services.knowledge.teach_apply(env_id, draft, actor)

    def teach_mine(self, env_id: str, text: str, sources: Sequence[str]) -> dict[str, object]:
        """Mine stored sessions with an insight as the focus. Counts only."""
        return self.services.knowledge.mine_focus(env_id, text, sources)

    def teach_log(self, env_id: str, node_id: str = "", limit: int = 50) -> dict[str, object]:
        """The teaching audit log."""
        return self.services.knowledge.teach_log(env_id, node_id, limit)

    # -- graph explorer (ADR-071) ------------------------------------------------------------

    def graph_view(  # noqa: PLR0917
        self,
        env_id: str,
        projection: str = "overview",
        key: str = "",
        filters: Mapping[str, object] | None = None,
        limit: int = 300,
        offset: int = 0,
    ) -> dict[str, object]:
        """One projection of the knowledge graph. User content; not logged."""
        return self.services.graph.view(env_id, projection, key, filters, limit, offset)

    def graph_timeline(
        self,
        env_id: str,
        filters: Mapping[str, object] | None = None,
        bucket: str = "week",
        limit: int = 300,
    ) -> dict[str, object]:
        """Counts per time bucket. User content; not logged."""
        return self.services.graph.timeline(env_id, filters, bucket, limit)

    def graph_neighbors(
        self,
        env_id: str,
        node_id: str,
        filters: Mapping[str, object] | None = None,
        limit: int = 300,
    ) -> dict[str, object]:
        """Everything one edge from a node. User content; not logged."""
        return self.services.graph.neighbors(env_id, node_id, filters, limit)

    def graph_node(self, env_id: str, node_id: str) -> dict[str, object]:
        """One node in detail. User content; not logged."""
        return self.services.graph.detail(env_id, node_id)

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
        """Recall with its ranking factors. User content; not logged."""
        return self.services.recall.memory_explain(
            env_id, query, budget, since, until, kinds, sources
        )

    # -- session -----------------------------------------------------------------------------

    def session_items(self, env_id: str) -> dict[str, object]:
        """Recently recorded session items (content)."""
        return self.services.session.items(env_id)

    def session_save(
        self, env_id: str, session_id: str, item_ids: Sequence[str]
    ) -> dict[str, object]:
        """Claim session items for a host session. Counts only."""
        return self.services.session.save(env_id, session_id, item_ids)

    def session_start(self, env_id: str, session_id: str, source: str) -> dict[str, object]:
        """The ``card`` to re-inject after a compaction or resume."""
        return self.services.session.start(env_id, session_id, source)

    def push_context(
        self, env_id: str, session_id: str, paths: Sequence[str], *, touch: bool = True
    ) -> dict[str, object]:
        """The ``text`` to push before ``paths`` are edited, minus what was pushed (ADR-046)."""
        return self.services.session.push_context(env_id, session_id, paths, touch=touch)

    def push_for_prompt(self, env_id: str, session_id: str, prompt: str) -> dict[str, object]:
        """The ``text`` for files a prompt names or that were edited lately (ADR-046)."""
        return self.services.session.push_for_prompt(env_id, session_id, prompt)

    # -- ingest, pointers, scheduler ---------------------------------------------------------

    def mine_path(self, env_id: str, path: Path) -> int:
        """Mine one file. Returns how many statements the asset now has."""
        return self.services.ingest.mine(env_id, path)

    def sync(
        self,
        env_id: str,
        yield_to: Callable[[], bool] | None = None,
        *,
        folders: Sequence[str] | None = None,
    ) -> dict[str, int]:
        """Mine new and changed files under the root. Counts only."""
        return self.services.ingest.sync(env_id, yield_to, folders=folders)

    def refresh(
        self, env_id: str, paths: Sequence[str] = (), *, folders: Sequence[str] | None = None
    ) -> dict[str, object]:
        """``sync`` then ``maintain``. ``paths`` limits the sync to those folders. Counts only."""
        return self.services.scheduler.refresh(env_id, paths, folders=folders)

    def mine_progress(
        self, env_id: str, after: int = 0, timeout_s: float = 0.0
    ) -> dict[str, object]:
        """How far a mine has got. Counts only, and it does not take the writer lock."""
        return self.services.runtime.mine_progress(env_id, after, timeout_s)

    def maintain(self, env_id: str) -> dict[str, object]:
        """Reorder statements, rebuild the search index, expire copies. Counts only."""
        return self.services.scheduler.maintain(env_id)

    def memory_sources(
        self, env_id: str, source: str, *, enabled: bool, forget: bool = False
    ) -> dict[str, object]:
        """Opt a source in or out (CLI only, ADR-057)."""
        return self.services.ingest.set_source(env_id, source, enabled=enabled, forget=forget)

    def register_agent(
        self, agent_id: str, *, display_name: str, host_kind: str
    ) -> dict[str, object]:
        """Mint a fresh host bearer token (CLI only)."""
        rec, raw_token = self.services.authz.register_agent(
            agent_id, display_name=display_name, host_kind=host_kind
        )
        return {"agent_id": rec.agent_id, "token": raw_token}

    def deck_url(self, port: int = 0) -> dict[str, object]:
        """Ensure the loopback Flight Deck UI is running and return its launch URL (CLI only)."""
        return self.services.runtime.deck_url(port)

    def learn(
        self,
        vault: str,
        *,
        summary: str,
        detail: str = "",
        kind: str = "fact",
        sensitivity: str = "internal",
    ) -> dict[str, object]:
        """Proactively teach a standing fact or preference (CLI only)."""
        return self.services.knowledge.learn(
            vault, summary=summary, detail=detail, kind=kind, sensitivity=sensitivity
        )

    def memory_cycle(
        self,
        env_id: str,
        *,
        source: str = "",
        pointers: bool = True,
        should_stop: Callable[[], bool] | None = None,
        on_stage: Callable[[str], None] | None = None,
        on_embed_progress: Callable[[int, int], None] | None = None,
    ) -> dict[str, object]:
        """Run the memory pipeline now. Counts only."""
        return self.services.ingest.cycle(
            env_id,
            source=source,
            pointers=pointers,
            should_stop=should_stop,
            on_stage=on_stage,
            on_embed_progress=on_embed_progress,
        )

    def memory_status(self, env_id: str) -> dict[str, object]:
        """Memory counts, sources and budget, and recall use since the engine started. No text."""
        body = self.services.ingest.memory_status(env_id)
        # Engine-wide counts: calls, repeated questions, tokens delivered, INSUFFICIENT answers.
        body["recall"] = dict(self.services.recall.stats)
        body["push"] = dict(self.services.session.stats)  # hooks: what was pushed, not pulled
        return body

    def pointers_run(
        self, env_id: str, max_tokens: int = 0, *, remote: bool = False
    ) -> dict[str, object]:
        """Run the pointer generator now. Counts and tokens only."""
        return self.services.pointer.run(env_id, max_tokens, remote=remote)

    # -- events ------------------------------------------------------------------------------

    def events_poll(
        self, after_seq: int = 0, timeout_s: float = 0.0, env_id: str = ""
    ) -> dict[str, object]:
        """Events newer than ``after_seq`` (ids, types, counts; no text)."""
        return self.services.events.poll(after_seq, timeout_s, env_id)

    def close(self) -> None:
        """Wake pollers, stop connectors, close the open files and the registry."""
        with self.services.runtime.lock:
            self.services.policy.flush()  # never raises: it keeps the counts and returns 0
            self.services.events.close()
            self.services.handles.close()
