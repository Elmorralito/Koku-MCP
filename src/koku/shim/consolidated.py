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


def core_tool_descriptors() -> list[dict[str, object]]:
    """Compact MCP ``tools/list`` descriptors matching the 7 consolidated tools."""
    read_ann = {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
    write_ann = {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }
    return [
        {
            "name": "brain_recall",
            "description": (
                "Federated recall across project, workspace, and global brain (L0 default)."
            ),
            "annotations": read_ann,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "project_id": {"type": "string", "default": ""},
                    "include_global": {"type": "boolean", "default": True},
                    "budget": {"type": "integer", "default": 350},
                    "level": {"type": "string", "default": "l0"},
                    "since": {"type": "string", "default": ""},
                    "kinds": {"type": "array", "items": {"type": "string"}},
                    "explain": {"type": "boolean", "default": False},
                },
                "required": ["query"],
            },
        },
        {
            "name": "brain_context",
            "description": (
                "Rules, decisions, conflicts, and advisory file leases for a file or concept."
            ),
            "annotations": read_ann,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "anchor": {"type": "string"},
                    "project_id": {"type": "string", "default": ""},
                    "budget": {"type": "integer", "default": 400},
                },
                "required": ["anchor"],
            },
        },
        {
            "name": "brain_get",
            "description": "Fetch full detail, evidence turns, or lineage for one URN or node id.",
            "annotations": read_ann,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "urn_or_id": {"type": "string"},
                    "level": {"type": "string", "default": "detail"},
                },
                "required": ["urn_or_id"],
            },
        },
        {
            "name": "brain_write",
            "description": "Draft a fact/session note, propose a teaching edit, or promote a node.",
            "annotations": write_ann,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "default": "draft"},
                    "text": {"type": "string", "default": ""},
                    "detail": {"type": "string", "default": ""},
                    "scope": {"type": "string", "default": "project"},
                    "kind": {"type": "string", "default": "fact"},
                    "target_id": {"type": "string", "default": ""},
                    "action": {"type": "string", "default": ""},
                    "why": {"type": "string", "default": ""},
                    "evidence_quote": {"type": "string", "default": ""},
                    "asset_uri": {"type": "string", "default": ""},
                    "base": {"type": "string", "default": ""},
                },
            },
        },
        {
            "name": "orch_board",
            "description": (
                "Return ready DAG steps, blockers, active leases, or stage progress rollup."
            ),
            "annotations": read_ann,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "view": {"type": "string", "default": "next_steps"},
                    "project_id": {"type": "string", "default": ""},
                    "limit": {"type": "integer", "default": 5},
                    "include_context": {"type": "boolean", "default": True},
                    "budget": {"type": "integer", "default": 450},
                },
            },
        },
        {
            "name": "orch_act",
            "description": (
                "Claim, update, release an orchestration step, or propose a new project plan."
            ),
            "annotations": write_ann,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string"},
                    "step_id": {"type": "string", "default": ""},
                    "project_id": {"type": "string", "default": ""},
                    "ttl_minutes": {"type": "integer", "default": 30},
                    "lock_paths": {"type": "array", "items": {"type": "string"}},
                    "outcome": {"type": "string", "default": ""},
                    "summary": {"type": "string", "default": ""},
                    "evidence_refs": {"type": "array", "items": {"type": "string"}},
                    "plan_draft": {"type": "object"},
                },
                "required": ["action"],
            },
        },
        {
            "name": "sync_ingest",
            "description": "Ingest redacted external issue/PR/ticket snapshots by external_uid.",
            "annotations": write_ann,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider": {"type": "string"},
                    "project_id": {"type": "string"},
                    "items": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["provider", "project_id", "items"],
            },
        },
    ]


def core_resource_descriptors() -> list[dict[str, object]]:
    """MCP ``resources/list`` descriptors for the consolidated hive surface."""
    return [
        {
            "uri": "hive://project/map",
            "name": "project_map",
            "description": "Visible active projects under the current workspace profile.",
            "mimeType": "application/json",
        },
        {
            "uri": "hive://evidence/{urn}",
            "name": "evidence_by_urn",
            "description": "Evidence metadata for one URN or node identifier.",
            "mimeType": "application/json",
        },
    ]


def core_prompt_descriptors() -> list[dict[str, object]]:
    """MCP ``prompts/list`` descriptors for the consolidated hive surface."""
    return [
        {
            "name": "teach",
            "description": (
                "Review pending teaching candidates with the user before applying edits."
            ),
            "arguments": [],
        },
        {
            "name": "sync_external",
            "description": (
                "Fetch updated external tracker items via a host connector and call sync_ingest."
            ),
            "arguments": [
                {"name": "provider", "required": False},
                {"name": "project_id", "required": False},
            ],
        },
    ]


def render_core_prompt(name: str, arguments: Mapping[str, object] | None = None) -> str:
    """Render one consolidated prompt body by name, or raise ``CTX-IPC-002``."""
    args = arguments or {}
    if name == "teach":
        return (
            "Review pending teaching candidates with the user. Confirm, correct, or promote "
            "each item using brain_write(mode='teach'|'promote'). Never apply unapproved edits."
        )
    if name == "sync_external":
        provider = str(args.get("provider") or "github")
        project_id = str(args.get("project_id") or "")
        return (
            f"Fetch updated {provider} issues/PRs/tickets using your host connector, map each "
            "item to {external_uid, display_uri, kind, title, body, status, etag, updated_at}, "
            f"and call sync_ingest(provider='{provider}', project_id='{project_id}', items=[...])."
        )
    raise EngineError("CTX-IPC-002")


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
        return render_core_prompt("teach")

    @server.prompt(name="sync_external")
    def sync_external_prompt(provider: str = "github", project_id: str = "") -> str:
        return render_core_prompt("sync_external", {"provider": provider, "project_id": project_id})

    return server


class SocketConsolidatedBackend(ConsolidatedBackend):
    """Thin shim-safe ``ConsolidatedBackend`` forwarding calls over :class:`Client`."""

    def __init__(
        self,
        client: Client,
        env_resolver: object,
        *,
        agent_id: str = "default",
        agent_token: str = "",
    ) -> None:
        self._client = client
        self._resolve_env = env_resolver
        self._agent_id = agent_id or "default"
        self._agent_token = agent_token

    @property
    def agent_id(self) -> str:
        """Resolved agent identifier from ``--agent`` (defaults to ``default``)."""
        return self._agent_id

    @property
    def has_agent_token(self) -> bool:
        """Whether a bearer token was supplied via ``KOKU_AGENT_TOKEN``."""
        return bool(self._agent_token)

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
        return self._client.federated_recall(
            self._env_id(project_id),
            query,
            budget=budget,
            agent_id=self._agent_id,
            include_global=include_global,
            since=since,
            kinds=kinds,
            explain=explain,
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
        return self._client.orch_board(
            self._env_id(project_id),
            view=view,
            limit=limit,
            agent_id=self._agent_id,
        )

    def orch_act(self, params: Mapping[str, object]) -> Mapping[str, object]:
        return self._client.orch_act(
            self._env_id(str(params.get("project_id") or "")),
            agent_id=self._agent_id,
            params=params,
        )

    def sync_ingest(
        self,
        *,
        provider: str,
        project_id: str,
        items: Sequence[Mapping[str, object]],
    ) -> Mapping[str, object]:
        return self._client.sync_ingest(
            self._env_id(project_id),
            agent_id=self._agent_id,
            provider=provider,
            items=items,
        )

    def project_map(self) -> Mapping[str, object]:
        return self._client.environment_map(self._env_id(""))

    def evidence_by_urn(self, urn: str) -> Mapping[str, object]:
        return self._client.get_statement(self._env_id(""), urn, "evidence")
