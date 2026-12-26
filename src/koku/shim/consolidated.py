"""Consolidated 7-tool, 2-resource, 2-prompt MCP surface (M3 §5.1 / Audit R3 & R4).

Designed to minimize always-on prompt token overhead (``T_overhead <= 1,100`` tokens) while
exposing the full federated second-brain, project orchestration DAG, and Tier-2 sync contract.

Zero storage/service/mining imports: safe for the shim boundary test.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Protocol

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from koku.engine.client import Client
from koku.engine.errors import EngineError

_READ = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_WRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)

CORE_TOOL_NAMES: tuple[str, ...] = (
    "brain_recall",
    "brain_context",
    "brain_get",
    "brain_write",
    "orch_board",
    "orch_act",
    "sync_ingest",
)
CORE_RESOURCE_URIS: tuple[str, ...] = (
    "hive://project/map",
    "hive://evidence/{urn}",
)
CORE_PROMPT_NAMES: tuple[str, ...] = (
    "teach",
    "sync_external",
)


class ConsolidatedBackend(Protocol):
    """Minimal transport-agnostic backend for the consolidated 7-tool MCP server."""

    def brain_recall(
        self,
        *,
        query: str,
        project_id: str,
        include_global: bool,
        budget: int,
        level: str,
        since: str,
        kinds: Sequence[str],
        explain: bool,
    ) -> Mapping[str, object]: ...

    def brain_context(
        self, *, anchor: str, project_id: str, budget: int
    ) -> Mapping[str, object]: ...

    def brain_get(self, *, urn_or_id: str, level: str) -> Mapping[str, object]: ...

    def brain_write(self, params: Mapping[str, object]) -> Mapping[str, object]: ...

    def orch_board(
        self,
        *,
        view: str,
        project_id: str,
        limit: int,
        include_context: bool,
        budget: int,
    ) -> Mapping[str, object]: ...

    def orch_act(self, params: Mapping[str, object]) -> Mapping[str, object]: ...

    def sync_ingest(
        self,
        *,
        provider: str,
        project_id: str,
        items: Sequence[Mapping[str, object]],
    ) -> Mapping[str, object]: ...

    def project_map(self) -> Mapping[str, object]: ...

    def evidence_by_urn(self, urn: str) -> Mapping[str, object]: ...


def _dump(body: Mapping[str, object]) -> str:
    return json.dumps(body, ensure_ascii=False)


def build_consolidated_server(backend: ConsolidatedBackend) -> MCPServer:
    """Build the 7-tool, 2-resource, 2-prompt MCPServer (M3 §5.1)."""
    server = MCPServer("koku-hive")

    @server.tool(
        name="brain_recall",
        description="Federated recall across project, workspace, and global brain (L0 default).",
        annotations=_READ,
    )
    def brain_recall(  # noqa: PLR0917
        query: str,
        project_id: str = "",
        include_global: bool = True,
        budget: int = 350,
        level: str = "l0",
        since: str = "",
        kinds: list[str] | None = None,
        explain: bool = False,
    ) -> str:
        try:
            return _dump(
                backend.brain_recall(
                    query=query,
                    project_id=project_id,
                    include_global=include_global,
                    budget=budget,
                    level=level,
                    since=since,
                    kinds=kinds or (),
                    explain=explain,
                )
            )
        except EngineError as exc:
            raise ToolError(exc.code) from None

    @server.tool(
        name="brain_context",
        description="Rules, decisions, conflicts, and advisory file leases for a file or concept.",
        annotations=_READ,
    )
    def brain_context(anchor: str, project_id: str = "", budget: int = 400) -> str:
        try:
            return _dump(backend.brain_context(anchor=anchor, project_id=project_id, budget=budget))
        except EngineError as exc:
            raise ToolError(exc.code) from None

    @server.tool(
        name="brain_get",
        description="Fetch full detail, evidence turns, or lineage for one URN or node id.",
        annotations=_READ,
    )
    def brain_get(urn_or_id: str, level: str = "detail") -> str:
        try:
            return _dump(backend.brain_get(urn_or_id=urn_or_id, level=level))
        except EngineError as exc:
            raise ToolError(exc.code) from None

    @server.tool(
        name="brain_write",
        description="Draft a fact/session note, propose a teaching edit, or promote a node.",
        annotations=_WRITE,
    )
    def brain_write(  # noqa: PLR0917
        mode: str = "draft",
        text: str = "",
        detail: str = "",
        scope: str = "project",
        kind: str = "fact",
        target_id: str = "",
        action: str = "",
        why: str = "",
        evidence_quote: str = "",
        asset_uri: str = "",
        base: str = "",
    ) -> str:
        try:
            return _dump(
                backend.brain_write(
                    {
                        "mode": mode,
                        "text": text,
                        "detail": detail,
                        "scope": scope,
                        "kind": kind,
                        "target_id": target_id,
                        "action": action,
                        "why": why,
                        "evidence_quote": evidence_quote,
                        "asset_uri": asset_uri,
                        "base": base,
                    }
                )
            )
        except EngineError as exc:
            raise ToolError(exc.code) from None

    @server.tool(
        name="orch_board",
        description="Return ready DAG steps, blockers, active leases, or stage progress rollup.",
        annotations=_READ,
    )
    def orch_board(
        view: str = "next_steps",
        project_id: str = "",
        limit: int = 5,
        include_context: bool = True,
        budget: int = 450,
    ) -> str:
        try:
            return _dump(
                backend.orch_board(
                    view=view,
                    project_id=project_id,
                    limit=limit,
                    include_context=include_context,
                    budget=budget,
                )
            )
        except EngineError as exc:
            raise ToolError(exc.code) from None

    @server.tool(
        name="orch_act",
        description="Claim, update, release an orchestration step, or propose a new project plan.",
        annotations=_WRITE,
    )
    def orch_act(  # noqa: PLR0917
        action: str,
        step_id: str = "",
        project_id: str = "",
        ttl_minutes: int = 30,
        lock_paths: list[str] | None = None,
        outcome: str = "",
        summary: str = "",
        evidence_refs: list[str] | None = None,
        plan_draft: dict[str, object] | None = None,
    ) -> str:
        try:
            return _dump(
                backend.orch_act(
                    {
                        "action": action,
                        "step_id": step_id,
                        "project_id": project_id,
                        "ttl_minutes": ttl_minutes,
                        "lock_paths": lock_paths or [],
                        "outcome": outcome,
                        "summary": summary,
                        "evidence_refs": evidence_refs or [],
                        "plan_draft": plan_draft,
                    }
                )
            )
        except EngineError as exc:
            raise ToolError(exc.code) from None

    @server.tool(
        name="sync_ingest",
        description="Ingest redacted external issue/PR/ticket snapshots by external_uid.",
        annotations=_WRITE,
    )
    def sync_ingest(
        provider: str,
        project_id: str,
        items: list[dict[str, object]],
    ) -> str:
        try:
            return _dump(backend.sync_ingest(provider=provider, project_id=project_id, items=items))
        except EngineError as exc:
            raise ToolError(exc.code) from None

    @server.resource("hive://project/map")
    def project_map() -> str:
        return _dump(backend.project_map())

    @server.resource("hive://evidence/{urn}")
    def evidence_resource(urn: str) -> str:
        return _dump(backend.evidence_by_urn(urn))

    @server.prompt(name="teach")
    def teach_prompt() -> str:
        return (
            "Review pending teaching candidates with the user. Confirm, correct, or promote "
            "each item using brain_write(mode='teach'|'promote'). Never apply unapproved edits."
        )

    @server.prompt(name="sync_external")
    def sync_external_prompt(provider: str = "github", project_id: str = "") -> str:
        return (
            f"Fetch updated {provider} issues/PRs/tickets using your host connector, map each "
            "item to {external_uid, display_uri, kind, title, body, status, etag, updated_at}, "
            f"and call sync_ingest(provider='{provider}', project_id='{project_id}', items=[...])."
        )

    return server


class SocketConsolidatedBackend(ConsolidatedBackend):
    """Thin shim-safe ``ConsolidatedBackend`` forwarding calls over :class:`Client`."""

    def __init__(self, client: Client, env_resolver: object) -> None:
        self._client = client
        self._resolve_env = env_resolver

    def _env_id(self, project_id: str) -> str:
        if project_id:
            return project_id
        if callable(self._resolve_env):
            return str(self._resolve_env(self._client))
        raise EngineError("CTX-ENV-001")

    def brain_recall(
        self,
        *,
        query: str,
        project_id: str,
        include_global: bool,
        budget: int,
        level: str,
        since: str,
        kinds: Sequence[str],
        explain: bool,
    ) -> Mapping[str, object]:
        return self._client.memory_recall(
            self._env_id(project_id),
            query,
            budget=budget,
            since=since,
            kinds=kinds,
        )

    def brain_context(self, *, anchor: str, project_id: str, budget: int) -> Mapping[str, object]:
        return self._client.query(
            self._env_id(project_id), "modify", {"anchor": anchor}, max_tokens=budget
        )

    def brain_get(self, *, urn_or_id: str, level: str) -> Mapping[str, object]:
        return self._client.get_statement(self._env_id(""), urn_or_id, level)

    def brain_write(self, params: Mapping[str, object]) -> Mapping[str, object]:
        return self._client.record(
            self._env_id(str(params.get("target_id") or "")),
            str(params.get("text") or ""),
            str(params.get("evidence_quote") or ""),
            str(params.get("asset_uri") or ""),
            str(params.get("scope") or "project"),
            kind=str(params.get("kind") or "fact"),
        )

    def orch_board(
        self,
        *,
        view: str,
        project_id: str,
        limit: int,
        include_context: bool,
        budget: int,
    ) -> Mapping[str, object]:
        return {
            "project_id": self._env_id(project_id),
            "view": view,
            "ready_steps": [],
            "hint": "Use loopback HTTP MCP (`koku engine --http-port 41900`) for live DAG ops.",
        }

    def orch_act(self, params: Mapping[str, object]) -> Mapping[str, object]:
        raise EngineError("CTX-IPC-002")

    def sync_ingest(
        self,
        *,
        provider: str,
        project_id: str,
        items: Sequence[Mapping[str, object]],
    ) -> Mapping[str, object]:
        raise EngineError("CTX-IPC-002")

    def project_map(self) -> Mapping[str, object]:
        return self._client.environment_map(self._env_id(""))

    def evidence_by_urn(self, urn: str) -> Mapping[str, object]:
        return self._client.get_statement(self._env_id(""), urn, "evidence")
