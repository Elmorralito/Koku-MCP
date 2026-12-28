"""JSON-RPC client for the engine socket. No DuckDB and no mining imports.

Sensitivity handling: params may contain query text. This module does not log the request
or the response. Failures raise :class:`EngineError` with a code only.
"""

from __future__ import annotations

import json
import os
import socket
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

from koku.contracts.methods import API_VERSION
from koku.engine.errors import EngineError

__all__ = ["API_VERSION", "Client", "SocketClient", "decode_message"]


class Client(Protocol):
    """What the shim and the CLI need from an engine, in-process or over the socket."""

    def setup(self, root: Path, domain: str, sensitivity: str) -> str:
        """Register ``root`` and return its environment id."""

    def register(
        self, root: Path, domain: str, sensitivity: str, env_id: str | None = None
    ) -> Mapping[str, object]:
        """Register ``root`` or move an environment to it: ``env_id`` and maybe ``moved_from``."""

    def rotate_master(self) -> Mapping[str, object]:
        """Replace the keychain master and the registry key. No key material."""

    def rotate_key(self, env_id: str) -> Mapping[str, object]:
        """Re-encrypt one environment under a new data key. Ids only."""

    def issue_recovery_key(self, replace: bool = False) -> Mapping[str, object]:
        """Issue the recovery key. The result holds key material: show it once, never log it."""

    def status(self, env_id: str) -> Mapping[str, object]:
        """Counts for ``env_id``. No statement text."""

    def resolve(self, cwd: Path) -> str | None:
        """Environment id whose root contains ``cwd``, or None."""

    def query(
        self,
        env_id: str,
        plan: str,
        params: Mapping[str, str],
        max_tokens: int,
    ) -> Mapping[str, object]:
        """Run a plan. The result contains statement text and must not be logged."""

    def get_statement(self, env_id: str, statement_id: str, level: str) -> Mapping[str, object]:
        """Fetch one statement. The result contains user content and must not be logged."""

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
    ) -> Mapping[str, object]:
        """Store or queue a fact or insight. Arguments are user content and must not be logged.

        ``scope="session"`` keeps a pinned item, decision or open item for the compaction card.
        """

    def session_items(self, env_id: str) -> Mapping[str, object]:
        """Recently recorded session items: ``items`` of ``id``, ``kind``, ``text`` (content)."""

    def session_save(
        self, env_id: str, session_id: str, item_ids: Sequence[str]
    ) -> Mapping[str, object]:
        """Claim session items for a host session (``PreCompact``). Counts only."""

    def session_start(self, env_id: str, session_id: str, source: str) -> Mapping[str, object]:
        """The ``card`` to re-inject after a compaction or resume; empty when there is none."""

    def push_context(
        self, env_id: str, session_id: str, paths: Sequence[str]
    ) -> Mapping[str, object]:
        """The ``text`` to push before ``paths`` are edited, minus what was pushed (ADR-046)."""

    def push_for_prompt(self, env_id: str, session_id: str, prompt: str) -> Mapping[str, object]:
        """The ``text`` for files a prompt names or that were edited lately (ADR-046)."""

    def environment_map(self, env_id: str) -> Mapping[str, object]:
        """The ``ctx://map`` document. Concept names are content; there are no timestamps."""

    def mine_path(self, env_id: str, path: Path) -> int:
        """Mine one file. Returns how many statements the asset now has."""

    def refresh(
        self, env_id: str, paths: Sequence[str] = (), *, folders: Sequence[str] | None = None
    ) -> Mapping[str, object]:
        """Mine the root, or only the named folders. ``folders`` replaces the extra root folders."""

    def mine_progress(
        self, env_id: str, after: int = 0, timeout_s: float = 0.0
    ) -> Mapping[str, object]:
        """How far a mine has got, newer than ``after``. Counts only, no paths."""
        ...

    def purge(self, env_id: str) -> Mapping[str, object]:
        """Delete ``env_id``: its registry entry with the key, and its files. Ids only."""

    def origins(self, env_id: str) -> Mapping[str, object]:
        """Assets with an operating-system download origin on record (ADR-053)."""

    def me_init(self) -> Mapping[str, object]:
        """Create the sealed Me environment (ADR-048)."""

    def me_add(self, text: str) -> Mapping[str, object]:
        """Store a fact about the user. The text is personal data and is not logged."""

    def me_list(self) -> Mapping[str, object]:
        """``enabled`` and the ``facts`` of the Me node (content)."""

    def me_forget(self, statement_id: str) -> Mapping[str, object]:
        """Stop serving one fact."""

    def me_wipe(self) -> Mapping[str, object]:
        """Delete the Me environment and its key."""

    def memory_recall(  # noqa: PLR0917
        self,
        env_id: str,
        query: str,
        budget: int = 1200,
        since: str = "",
        until: str = "",
        kinds: Sequence[str] = (),
        sources: Sequence[str] = (),
    ) -> Mapping[str, object]:
        """Recall memory (ctx_recall). The result holds redacted user content; do not log it."""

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
    ) -> Mapping[str, object]:
        """Federated 3-tier recall (brain_recall). Holds redacted user content; do not log it."""

    def orch_board(
        self,
        env_id: str,
        *,
        view: str = "next_steps",
        limit: int = 5,
        agent_id: str = "default",
    ) -> Mapping[str, object]:
        """Return ready DAG frontier steps or stage progress rollup."""

    def orch_act(
        self,
        env_id: str,
        *,
        agent_id: str = "default",
        params: Mapping[str, object],
    ) -> Mapping[str, object]:
        """Claim, release, update a step, or propose a project plan."""

    def sync_ingest(
        self,
        env_id: str,
        *,
        agent_id: str = "default",
        provider: str,
        items: Sequence[Mapping[str, object]],
    ) -> Mapping[str, object]:
        """Ingest redacted Tier-2 external snapshots."""

    def memory_pointers(
        self,
        env_id: str,
        kind: str = "",
        topic: str = "",
        budget: int = 800,
        include_history: bool = False,
    ) -> Mapping[str, object]:
        """List pointers (ctx_pointers). The result holds redacted user content."""

    def memory_get(self, env_id: str, node_id: str, level: str = "node") -> Mapping[str, object]:
        """One memory node. The result holds redacted user content."""

    def memory_status(self, env_id: str) -> Mapping[str, object]:
        """Memory counts, sources and budget. No text."""

    def memory_sources(
        self, env_id: str, source: str, *, enabled: bool, forget: bool = False
    ) -> Mapping[str, object]:
        """Opt a source in or out (CLI only)."""

    def register_agent(
        self, agent_id: str, *, display_name: str, host_kind: str
    ) -> Mapping[str, object]:
        """Mint a fresh host bearer token (CLI only)."""

    def deck_url(self, port: int = 0) -> Mapping[str, object]:
        """Ensure the loopback Flight Deck UI is running and return its launch URL (CLI only)."""

    def learn(
        self,
        vault: str,
        *,
        summary: str,
        detail: str = "",
        kind: str = "fact",
        sensitivity: str = "internal",
    ) -> Mapping[str, object]:
        """Proactively teach a standing fact or preference (CLI only)."""

    def memory_cycle(
        self, env_id: str, *, source: str = "", pointers: bool = True
    ) -> Mapping[str, object]:
        """Run the memory pipeline now (CLI only). Counts only."""

    def pointers_run(
        self, env_id: str, max_tokens: int = 0, *, remote: bool = False
    ) -> Mapping[str, object]:
        """Run the pointer generator now (CLI only). Counts and tokens only."""

    def memory_forget(self, env_id: str, node_id: str, reason: str = "") -> Mapping[str, object]:
        """Forget a memory node (CLI only)."""

    def memory_verify(self, env_id: str, limit: int = 200) -> Mapping[str, object]:
        """Re-check stored hashes against the sources (CLI only). Counts only."""

    def policy_show(self) -> Mapping[str, object]:
        """The declared policy and the decisions counted so far (ADR-072). No content."""

    def policy_audit(self, days: int = 30) -> Mapping[str, object]:
        """Policy decision counts over the last ``days`` days. Codes and counts only."""

    def boundary(self, env_id: str, op: str = "list", folder: str = "") -> Mapping[str, object]:
        """List, add or remove an extra folder admitted by exact match (ADR-072 D4)."""

    def retention(
        self, env_id: str, days: int | None = None, *, clear: bool = False
    ) -> Mapping[str, object]:
        """Read, set (0 or at least 30 days) or clear this machine's retention (ADR-072 D5)."""

    def events_poll(
        self, after_seq: int = 0, timeout_s: float = 0.0, env_id: str = ""
    ) -> Mapping[str, object]:
        """Events newer than ``after_seq``, waiting up to ``timeout_s`` (ADR-068). No text."""

    def teach_candidates(
        self, env_id: str, limit: int = 5, reasons: Sequence[str] = ()
    ) -> Mapping[str, object]:
        """One topic cluster of teaching questions (ADR-069). User content; do not log."""

    def teach_explain(self, env_id: str, node_id: str) -> Mapping[str, object]:
        """A node's trust parts, chain, history and notes. User content; do not log."""

    def teach_preview(self, env_id: str, draft: Mapping[str, object]) -> Mapping[str, object]:
        """The exact change a draft would make, and its ``base``. Writes nothing."""

    def teach_apply(
        self, env_id: str, draft: Mapping[str, object], actor: str = "mcp"
    ) -> Mapping[str, object]:
        """Apply a draft a person approved. Ids only in the result."""

    def teach_mine(self, env_id: str, text: str, sources: Sequence[str]) -> Mapping[str, object]:
        """Mine stored sessions with ``text`` as the focus. Counts only; no model call."""

    def teach_log(self, env_id: str, node_id: str = "", limit: int = 50) -> Mapping[str, object]:
        """The teaching audit log, newest first (CLI only)."""

    def graph_view(  # noqa: PLR0917
        self,
        env_id: str,
        projection: str = "overview",
        key: str = "",
        filters: Mapping[str, object] | None = None,
        limit: int = 300,
        offset: int = 0,
    ) -> Mapping[str, object]:
        """One projection of the knowledge graph (ADR-071). User content; do not log."""

    def graph_timeline(
        self,
        env_id: str,
        filters: Mapping[str, object] | None = None,
        bucket: str = "week",
        limit: int = 300,
    ) -> Mapping[str, object]:
        """Counts per time bucket, and the items when few. User content; do not log."""

    def graph_neighbors(
        self,
        env_id: str,
        node_id: str,
        filters: Mapping[str, object] | None = None,
        limit: int = 300,
    ) -> Mapping[str, object]:
        """Everything one edge from a node. User content; do not log."""

    def graph_node(self, env_id: str, node_id: str) -> Mapping[str, object]:
        """One node in detail: trust, decay, evidence, chain, links, history. User content."""

    def memory_explain(  # noqa: PLR0917
        self,
        env_id: str,
        query: str,
        budget: int = 1200,
        since: str = "",
        until: str = "",
        kinds: Sequence[str] = (),
        sources: Sequence[str] = (),
    ) -> Mapping[str, object]:
        """Recall with every candidate's ranking factors. User content; do not log."""

    def close(self) -> None:
        """Release whatever the client holds."""


#: docs/v1/10 §2: query and record time out after 2 s. Mining, moves and key copies run longer.
_TIMEOUT = 2.0
_MINING_TIMEOUT = 3600.0


def _mining_timeout() -> float:
    """Timeout in seconds for long-running mining/ingest IPC calls (``0`` disables timeout)."""
    raw = os.environ.get("KOKU_MINING_TIMEOUT", "").strip()
    if not raw:
        return _MINING_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        return _MINING_TIMEOUT
    return 0.0 if value <= 0 else value


#: A lost connection is tried again. The engine may be restarting, or holding its lock for one file.
_ATTEMPTS = 4
_BACKOFF_S = (0.05, 0.15, 0.4)
#: Safe to send again after a reply was lost. A write is absent: the engine may already be doing it
#: (a record is stored once; a second ``admin.sync`` would mine the same files again).
_RETRY_AFTER_SEND = frozenset(
    {
        "admin.ping",
        "admin.status",
        "env.resolve",
        "env.map",
        "events.poll",
        "mine.progress",
        "query.run",
        "memory.recall",
        "memory.federated",
        "memory.pointers",
        "orch.board",
        "memory.get",
        "memory.explain",
        "memory.status",
        "graph.view",
        "graph.timeline",
        "graph.neighbors",
        "graph.node",
        "teach.candidates",
        "teach.explain",
        "teach.preview",
        "teach.log",
        "session.items",
        "statement.get",
        "origin.list",
        "preserve.list",
    }
)


class SocketClient:
    """Speaks newline-delimited JSON-RPC 2.0 to a Unix socket.

    Calls time out after 2 seconds; mining, setup and key calls after 1 hour by default
    (overridable via ``KOKU_MINING_TIMEOUT``, ``0`` for no timeout).
    """

    def __init__(self, path: Path, *, timeout: float = _TIMEOUT) -> None:
        self._path = path
        self._timeout = timeout

    def ping(self) -> bool:
        """True when an engine with a matching API version answers on the socket."""
        try:
            result = self._call("admin.ping", {})
        except EngineError:
            return False
        return result.get("api_version") == API_VERSION

    def setup(self, root: Path, domain: str, sensitivity: str) -> str:
        """Ask the engine to register ``root``."""
        env_id = self.register(root, domain, sensitivity).get("env_id")
        if not isinstance(env_id, str):
            raise EngineError("CTX-IPC-001")
        return env_id

    def register(
        self, root: Path, domain: str, sensitivity: str, env_id: str | None = None
    ) -> Mapping[str, object]:
        """Ask the engine to register ``root``; moving an environment rewrites its file."""
        params: dict[str, object] = {
            "root": _absolute(root),
            "domain": domain,
            "sensitivity": sensitivity,
        }
        if env_id is not None:
            params["env_id"] = env_id
        return self._call("admin.setup", params, timeout=_mining_timeout())

    def rotate_master(self) -> Mapping[str, object]:
        """Ask the engine to replace the master and the registry key."""
        return self._call("admin.rotate_master", {}, timeout=_mining_timeout())

    def rotate_key(self, env_id: str) -> Mapping[str, object]:
        """Ask the engine to copy one environment under a new data key."""
        return self._call("admin.rotate_key", {"env_id": env_id}, timeout=_mining_timeout())

    def issue_recovery_key(self, replace: bool = False) -> Mapping[str, object]:
        """Ask the engine for a recovery key. The result holds key material; do not log it."""
        return self._call("admin.recovery_key", {"replace": replace}, timeout=_mining_timeout())

    def status(self, env_id: str) -> Mapping[str, object]:
        """Counts for ``env_id``."""
        return self._call("admin.status", {"env_id": env_id})

    def resolve(self, cwd: Path) -> str | None:
        """Environment id for ``cwd``, or None when the engine has no match."""
        try:
            result = self._call("env.resolve", {"cwd": _absolute(cwd)})
        except EngineError as exc:
            if exc.code == "CTX-ENV-001":
                return None
            raise
        env_id = result.get("env_id")
        return env_id if isinstance(env_id, str) else None

    def query(
        self,
        env_id: str,
        plan: str,
        params: Mapping[str, str],
        max_tokens: int,
    ) -> Mapping[str, object]:
        """Run a plan. The result contains statement text; do not log it."""
        return self._call(
            "query.run",
            {"env_id": env_id, "plan": plan, "params": dict(params), "max_tokens": max_tokens},
        )

    def get_statement(self, env_id: str, statement_id: str, level: str) -> Mapping[str, object]:
        """Fetch one statement. The result contains user content; do not log it."""
        return self._call(
            "statement.get",
            {"env_id": env_id, "id": statement_id, "level": level},
        )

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
    ) -> Mapping[str, object]:
        """Record a fact or insight. The arguments are user content and are not logged."""
        return self._call(
            "statement.record",
            {
                "env_id": env_id,
                "text": text,
                "evidence_quote": evidence_quote,
                "asset_uri": asset_uri,
                "scope": scope,
                "kind": kind,
                "session_id": session_id,
            },
        )

    def session_items(self, env_id: str) -> Mapping[str, object]:
        """Recently recorded session items. Content; do not log."""
        return self._call("session.items", {"env_id": env_id})

    def session_save(
        self, env_id: str, session_id: str, item_ids: Sequence[str]
    ) -> Mapping[str, object]:
        """Claim session items for a host session."""
        return self._call(
            "session.save", {"env_id": env_id, "session_id": session_id, "ids": list(item_ids)}
        )

    def session_start(self, env_id: str, session_id: str, source: str) -> Mapping[str, object]:
        """The card to re-inject. Content; do not log."""
        return self._call(
            "session.start", {"env_id": env_id, "session_id": session_id, "source": source}
        )

    def push_context(
        self, env_id: str, session_id: str, paths: Sequence[str]
    ) -> Mapping[str, object]:
        """Context to push before an edit. Content; do not log."""
        return self._call(
            "push.context",
            {"env_id": env_id, "session_id": session_id, "paths": list(paths)},
            timeout=self._timeout,
        )

    def push_for_prompt(self, env_id: str, session_id: str, prompt: str) -> Mapping[str, object]:
        """Context for a prompt. Content; do not log."""
        return self._call(
            "push.prompt",
            {"env_id": env_id, "session_id": session_id, "prompt": prompt},
            timeout=self._timeout,
        )

    def environment_map(self, env_id: str) -> Mapping[str, object]:
        """The ``ctx://map`` document."""
        return self._call("env.map", {"env_id": env_id})

    def mine_path(self, env_id: str, path: Path) -> int:
        """Ask the engine to mine one file."""
        result = self._call(
            "admin.mine", {"env_id": env_id, "path": _absolute(path)}, timeout=_mining_timeout()
        )
        count = result.get("statements")
        if not isinstance(count, int):
            raise EngineError("CTX-IPC-001")
        return count

    def refresh(
        self, env_id: str, paths: Sequence[str] = (), *, folders: Sequence[str] | None = None
    ) -> Mapping[str, object]:
        """Ask the engine to mine the root, or only the named folders, and run maintenance.

        ``folders`` replaces the extra root folders. ``None`` keeps ``docs`` and ``.agents/skills``.
        """
        params: dict[str, object] = {"env_id": env_id}
        if paths:
            params["paths"] = [_absolute(Path(item)) for item in paths]
        if folders is not None:
            params["folders"] = list(folders)
        return self._call("admin.sync", params, timeout=_mining_timeout())

    def mine_progress(
        self, env_id: str, after: int = 0, timeout_s: float = 0.0
    ) -> Mapping[str, object]:
        """Ask how far a mine has got. Counts only; the socket waits with the poll."""
        return self._call(
            "mine.progress",
            {"env_id": env_id, "after": after, "timeout_s": timeout_s},
            timeout=self._timeout + max(0.0, timeout_s),
        )

    def origins(self, env_id: str) -> Mapping[str, object]:
        """Ask the engine which files have a recorded download origin."""
        return self._call("origin.list", {"env_id": env_id})

    def me_init(self) -> Mapping[str, object]:
        """Ask the engine to create the Me environment."""
        return self._call("me.init", {}, timeout=_mining_timeout())

    def me_add(self, text: str) -> Mapping[str, object]:
        """Store a fact about the user. Personal data; do not log."""
        return self._call("me.add", {"text": text})

    def me_list(self) -> Mapping[str, object]:
        """The Me node's facts. Personal data; do not log."""
        return self._call("me.list", {})

    def me_forget(self, statement_id: str) -> Mapping[str, object]:
        """Stop serving one fact."""
        return self._call("me.forget", {"id": statement_id})

    def me_wipe(self) -> Mapping[str, object]:
        """Delete the Me environment."""
        return self._call("me.wipe", {}, timeout=_mining_timeout())

    def purge(self, env_id: str) -> Mapping[str, object]:
        """Ask the engine to delete one environment."""
        return self._call("admin.purge", {"env_id": env_id}, timeout=_mining_timeout())

    def memory_recall(  # noqa: PLR0917
        self,
        env_id: str,
        query: str,
        budget: int = 1200,
        since: str = "",
        until: str = "",
        kinds: Sequence[str] = (),
        sources: Sequence[str] = (),
    ) -> Mapping[str, object]:
        """Recall memory. The result holds redacted user content; do not log it."""
        return self._call(
            "memory.recall",
            {
                "env_id": env_id,
                "query": query,
                "budget": budget,
                "since": since,
                "until": until,
                "kinds": list(kinds),
                "sources": list(sources),
            },
        )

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
    ) -> Mapping[str, object]:
        """Federated 3-tier recall over IPC. Holds redacted user content; do not log it."""
        return self._call(
            "memory.federated",
            {
                "env_id": env_id,
                "query": query,
                "budget": budget,
                "agent_id": agent_id,
                "include_global": include_global,
                "since": since,
                "until": until,
                "kinds": list(kinds),
                "sources": list(sources),
                "explain": explain,
            },
        )

    def orch_board(
        self,
        env_id: str,
        *,
        view: str = "next_steps",
        limit: int = 5,
        agent_id: str = "default",
    ) -> Mapping[str, object]:
        """Return ready DAG frontier steps or stage progress rollup over IPC."""
        return self._call(
            "orch.board",
            {"env_id": env_id, "view": view, "limit": limit, "agent_id": agent_id},
        )

    def orch_act(
        self,
        env_id: str,
        *,
        agent_id: str = "default",
        params: Mapping[str, object],
    ) -> Mapping[str, object]:
        """Claim, release, update a step, or propose a project plan over IPC."""
        return self._call(
            "orch.act",
            {"env_id": env_id, "agent_id": agent_id, "params": dict(params)},
        )

    def sync_ingest(
        self,
        env_id: str,
        *,
        agent_id: str = "default",
        provider: str,
        items: Sequence[Mapping[str, object]],
    ) -> Mapping[str, object]:
        """Ingest redacted Tier-2 external snapshots over IPC."""
        return self._call(
            "sync.ingest",
            {
                "env_id": env_id,
                "agent_id": agent_id,
                "provider": provider,
                "items": [dict(item) for item in items],
            },
        )

    def memory_pointers(
        self,
        env_id: str,
        kind: str = "",
        topic: str = "",
        budget: int = 800,
        include_history: bool = False,
    ) -> Mapping[str, object]:
        """List pointers. The result holds redacted user content."""
        return self._call(
            "memory.pointers",
            {
                "env_id": env_id,
                "kind": kind,
                "topic": topic,
                "budget": budget,
                "include_history": include_history,
            },
        )

    def memory_get(self, env_id: str, node_id: str, level: str = "node") -> Mapping[str, object]:
        """One memory node. The result holds redacted user content."""
        return self._call("memory.get", {"env_id": env_id, "id": node_id, "level": level})

    def memory_status(self, env_id: str) -> Mapping[str, object]:
        """Memory counts, sources and budget. No text."""
        return self._call("memory.status", {"env_id": env_id})

    def memory_sources(
        self, env_id: str, source: str, *, enabled: bool, forget: bool = False
    ) -> Mapping[str, object]:
        """Opt a source in or out."""
        return self._call(
            "admin.sources",
            {"env_id": env_id, "source": source, "enabled": enabled, "forget": forget},
        )

    def register_agent(
        self, agent_id: str, *, display_name: str, host_kind: str
    ) -> Mapping[str, object]:
        """Mint a fresh host bearer token (CLI only)."""
        return self._call(
            "admin.register_agent",
            {"agent_id": agent_id, "display_name": display_name, "host_kind": host_kind},
        )

    def deck_url(self, port: int = 0) -> Mapping[str, object]:
        """Ensure the loopback Flight Deck UI is running and return its launch URL (CLI only)."""
        return self._call("admin.deck_url", {"port": port})

    def learn(
        self,
        vault: str,
        *,
        summary: str,
        detail: str = "",
        kind: str = "fact",
        sensitivity: str = "internal",
    ) -> Mapping[str, object]:
        """Proactively teach a standing fact or preference (CLI only)."""
        return self._call(
            "admin.learn",
            {
                "vault": vault,
                "summary": summary,
                "detail": detail,
                "kind": kind,
                "sensitivity": sensitivity,
            },
            timeout=_mining_timeout(),
        )

    def memory_cycle(
        self, env_id: str, *, source: str = "", pointers: bool = True
    ) -> Mapping[str, object]:
        """Run the memory pipeline now. Counts only."""
        return self._call(
            "admin.ingest",
            {"env_id": env_id, "source": source, "pointers": pointers},
            timeout=_mining_timeout(),
        )

    def pointers_run(
        self, env_id: str, max_tokens: int = 0, *, remote: bool = False
    ) -> Mapping[str, object]:
        """Run the pointer generator now. Counts and tokens only."""
        return self._call(
            "admin.pointers_run",
            {"env_id": env_id, "max_tokens": max_tokens, "remote": remote},
            timeout=_mining_timeout(),
        )

    def memory_forget(self, env_id: str, node_id: str, reason: str = "") -> Mapping[str, object]:
        """Forget a memory node."""
        return self._call("admin.forget", {"env_id": env_id, "id": node_id, "reason": reason})

    def memory_verify(self, env_id: str, limit: int = 200) -> Mapping[str, object]:
        """Re-check stored hashes. Counts only."""
        return self._call(
            "admin.memory_verify", {"env_id": env_id, "limit": limit}, timeout=_mining_timeout()
        )

    def policy_show(self) -> Mapping[str, object]:
        """The declared policy and the decisions counted so far. No content."""
        return self._call("admin.policy", {})

    def policy_audit(self, days: int = 30) -> Mapping[str, object]:
        """Policy decision counts. Codes and counts only."""
        return self._call("admin.policy_audit", {"days": days})

    def boundary(self, env_id: str, op: str = "list", folder: str = "") -> Mapping[str, object]:
        """The environment's extra folders. Paths only."""
        return self._call("admin.boundary", {"env_id": env_id, "op": op, "folder": folder})

    def retention(
        self, env_id: str, days: int | None = None, *, clear: bool = False
    ) -> Mapping[str, object]:
        """This machine's retention for the environment. Numbers only."""
        return self._call("admin.retention", {"env_id": env_id, "days": days, "clear": clear})

    def events_poll(
        self, after_seq: int = 0, timeout_s: float = 0.0, env_id: str = ""
    ) -> Mapping[str, object]:
        """Events newer than ``after_seq``; the socket waits as long as the poll may."""
        return self._call(
            "events.poll",
            {"after_seq": after_seq, "timeout_s": timeout_s, "env_id": env_id},
            timeout=self._timeout + max(0.0, timeout_s),
        )

    def close(self) -> None:
        """Nothing to close: each call opens its own connection."""

    def teach_candidates(
        self, env_id: str, limit: int = 5, reasons: Sequence[str] = ()
    ) -> Mapping[str, object]:
        """Teaching candidates. User content; not logged."""
        return self._call(
            "teach.candidates", {"env_id": env_id, "limit": limit, "reasons": list(reasons)}
        )

    def teach_explain(self, env_id: str, node_id: str) -> Mapping[str, object]:
        """Explain one node. User content; not logged."""
        return self._call("teach.explain", {"env_id": env_id, "id": node_id})

    def teach_preview(self, env_id: str, draft: Mapping[str, object]) -> Mapping[str, object]:
        """Preview a teaching draft. User content; not logged."""
        return self._call("teach.preview", {"env_id": env_id, "draft": dict(draft)})

    def teach_apply(
        self, env_id: str, draft: Mapping[str, object], actor: str = "mcp"
    ) -> Mapping[str, object]:
        """Apply an approved teaching draft."""
        return self._call(
            "teach.apply",
            {"env_id": env_id, "draft": dict(draft), "actor": actor},
            timeout=_mining_timeout(),
        )

    def teach_mine(self, env_id: str, text: str, sources: Sequence[str]) -> Mapping[str, object]:
        """Mine stored sessions with an insight as the focus. Counts only; no model call."""
        return self._call(
            "teach.mine",
            {"env_id": env_id, "text": text, "sources": list(sources)},
            timeout=_mining_timeout(),
        )

    def teach_log(self, env_id: str, node_id: str = "", limit: int = 50) -> Mapping[str, object]:
        """The teaching audit log."""
        return self._call("teach.log", {"env_id": env_id, "id": node_id, "limit": limit})

    def graph_view(  # noqa: PLR0917
        self,
        env_id: str,
        projection: str = "overview",
        key: str = "",
        filters: Mapping[str, object] | None = None,
        limit: int = 300,
        offset: int = 0,
    ) -> Mapping[str, object]:
        """One projection of the knowledge graph. User content; not logged."""
        return self._call(
            "graph.view",
            {
                "env_id": env_id,
                "projection": projection,
                "key": key,
                "filters": dict(filters or {}),
                "limit": limit,
                "offset": offset,
            },
        )

    def graph_timeline(
        self,
        env_id: str,
        filters: Mapping[str, object] | None = None,
        bucket: str = "week",
        limit: int = 300,
    ) -> Mapping[str, object]:
        """Counts per time bucket. User content; not logged."""
        return self._call(
            "graph.timeline",
            {"env_id": env_id, "filters": dict(filters or {}), "bucket": bucket, "limit": limit},
        )

    def graph_neighbors(
        self,
        env_id: str,
        node_id: str,
        filters: Mapping[str, object] | None = None,
        limit: int = 300,
    ) -> Mapping[str, object]:
        """Everything one edge from a node. User content; not logged."""
        return self._call(
            "graph.neighbors",
            {"env_id": env_id, "id": node_id, "filters": dict(filters or {}), "limit": limit},
        )

    def graph_node(self, env_id: str, node_id: str) -> Mapping[str, object]:
        """One node in detail. User content; not logged."""
        return self._call("graph.node", {"env_id": env_id, "id": node_id})

    def memory_explain(  # noqa: PLR0917
        self,
        env_id: str,
        query: str,
        budget: int = 1200,
        since: str = "",
        until: str = "",
        kinds: Sequence[str] = (),
        sources: Sequence[str] = (),
    ) -> Mapping[str, object]:
        """Recall with its ranking factors. User content; not logged."""
        return self._call(
            "memory.explain",
            {
                "env_id": env_id,
                "query": query,
                "budget": budget,
                "since": since,
                "until": until,
                "kinds": list(kinds),
                "sources": list(sources),
            },
        )

    def _call(
        self, method: str, params: Mapping[str, object], *, timeout: float | None = None
    ) -> dict[str, object]:
        effective = self._timeout if timeout is None else timeout
        sock_timeout = None if effective <= 0 else effective
        body = dict(params)
        body["api_version"] = API_VERSION
        request: dict[str, object] = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": body,
        }
        use_loopback = self._path.suffix == ".json" or not hasattr(socket, "AF_UNIX")
        for attempt in range(_ATTEMPTS):
            sent = False
            try:
                if use_loopback:
                    desc = _read_loopback_descriptor(self._path)
                    frame = {**request, "ipc_token": desc[1]}
                    payload = json.dumps(frame).encode("utf-8") + b"\n"
                    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                        sock.settimeout(sock_timeout)
                        sock.connect(("127.0.0.1", desc[0]))
                        sock.sendall(payload)
                        sent = True
                        raw = _read_line(sock)
                else:
                    payload = json.dumps(request).encode("utf-8") + b"\n"
                    with socket.socket(getattr(socket, "AF_UNIX"), socket.SOCK_STREAM) as sock:  # noqa: B009
                        sock.settimeout(sock_timeout)
                        sock.connect(str(self._path))
                        sock.sendall(payload)
                        sent = True
                        raw = _read_line(sock)
                return _result(decode_message(raw))
            except OSError:
                error = EngineError("CTX-IPC-001")
            except EngineError as exc:
                error = exc
            if error.code != "CTX-IPC-001" or not _retryable(method, sent, attempt):
                raise error
            time.sleep(_BACKOFF_S[min(attempt, len(_BACKOFF_S) - 1)])
        raise EngineError("CTX-IPC-001")


def _read_loopback_descriptor(path: Path) -> tuple[int, str]:
    """Read and validate a loopback ``ipc.json`` descriptor (strictly ``127.0.0.1``)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EngineError("CTX-IPC-001") from exc
    if not isinstance(data, dict) or data.get("host") != "127.0.0.1":
        raise EngineError("CTX-IPC-001")
    port = data.get("port")
    token = data.get("token")
    if not isinstance(port, int) or not (1 <= port <= 65535) or not isinstance(token, str):
        raise EngineError("CTX-IPC-001")
    return port, token


def _retryable(method: str, sent: bool, attempt: int) -> bool:
    """Whether another try can still help. A sent write is never repeated."""
    if attempt + 1 >= _ATTEMPTS:
        return False
    return not sent or method in _RETRY_AFTER_SEND


def _result(parsed: Mapping[str, object]) -> dict[str, object]:
    """The result object, or the engine's error code when the reply is an error."""
    if "error" in parsed:
        error = parsed["error"]
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message:
                raise EngineError(message)
        raise EngineError("CTX-IPC-001")
    result = parsed.get("result")
    if not isinstance(result, dict):
        raise EngineError("CTX-IPC-001")
    return {str(key): value for key, value in result.items()}


def _absolute(path: Path) -> str:
    # The engine runs in its own working directory (``/`` under launchd), so a relative path
    # means nothing there.
    return str(path.resolve())


def _read_line(sock: socket.socket) -> bytes:
    buf = b""
    while b"\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            break
        buf += chunk
        if len(buf) > 8_000_000:
            raise EngineError("CTX-IPC-001")
    if b"\n" not in buf:
        raise EngineError("CTX-IPC-001")
    return buf.split(b"\n", 1)[0]


def decode_message(raw: bytes) -> dict[str, object]:
    """Parse one JSON object. The payload is not logged."""
    try:
        parsed: object = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise EngineError("CTX-IPC-001") from None
    if not isinstance(parsed, dict):
        raise EngineError("CTX-IPC-001")
    return {str(key): value for key, value in parsed.items()}
