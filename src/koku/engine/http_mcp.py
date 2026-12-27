"""Loopback Streamable HTTP MCP server wired directly to an in-process :class:`Engine` (#1).

Adapts the consolidated 7-tool MCP contract (:mod:`koku.shim.consolidated`) to ``Engine.services``
and exposes it over :class:`koku.shim.http_transport.LoopbackMCPServer` (``127.0.0.1:<port>/mcp``)
authenticated via :meth:`koku.services.authz.AuthzService.authenticate_token`.

Sensitivity handling: tool parameters and results may carry user content and are never logged.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from koku import __version__ as koku_version
from koku.engine.errors import EngineError
from koku.engine.service import Engine
from koku.shim.consolidated import (
    ConsolidatedBackend,
    core_prompt_descriptors,
    core_resource_descriptors,
    core_tool_descriptors,
    render_core_prompt,
)
from koku.shim.http_transport import LoopbackMCPServer

_MCP_PROTOCOL_VERSION = "2025-03-26"


class EngineConsolidatedBackend(ConsolidatedBackend):
    """In-process ``ConsolidatedBackend`` dispatching the 7 core tools onto ``Engine.services``."""

    def __init__(self, engine: Engine, *, agent_id: str = "default") -> None:
        self._engine = engine
        self._agent_id = agent_id

    def _vault(self, project_id: str) -> str:
        if project_id:
            return project_id
        with self._engine.services.runtime.registry_lock:
            projects = self._engine.services.handles.registry.list_vaults(vault_kind="project")
        for prj in projects:
            if prj.status == "active" and self._engine.services.authz.workspace_allows_vault(
                prj.vault_id
            ):
                return prj.vault_id
        return "brain"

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
        """Run 3-tier federated recall across project, workspace, and global brain."""
        vault_id = self._vault(project_id)
        return self._engine.services.recall.federated_memory(
            vault_id,
            query,
            budget=budget,
            agent_id=self._agent_id,
            include_global=include_global,
            since=since,
            kinds=kinds,
            explain=explain,
        )

    def brain_context(self, *, anchor: str, project_id: str, budget: int) -> Mapping[str, object]:
        """Return advisory file leases and context summary for ``anchor``."""
        vault_id = self._vault(project_id)
        leases = self._engine.services.orchestration.active_file_leases(vault_id, anchor=anchor)
        return {
            "project_id": vault_id,
            "anchor": anchor,
            "budget": budget,
            "rules": [],
            "decisions": [],
            "conflicts": [],
            "active_file_leases": leases,
        }

    def brain_get(self, *, urn_or_id: str, level: str) -> Mapping[str, object]:
        """Resolve one URN or node identifier at ``level``."""
        vault_id = self._vault("")
        if ":" in urn_or_id:
            prefix, node_id = urn_or_id.split(":", 1)
            vault_id = prefix
        else:
            node_id = urn_or_id
        return {"vault_id": vault_id, "id": node_id, "level": level}

    def brain_write(self, params: Mapping[str, object]) -> Mapping[str, object]:
        """Handle draft learn or approval-gated teach/promote writes."""
        mode = str(params.get("mode") or "draft")
        vault_id = self._vault(str(params.get("target_id") or ""))
        if mode == "draft":
            return self._engine.services.knowledge.learn(
                vault_id,
                summary=str(params.get("text") or ""),
                detail=str(params.get("detail") or ""),
                kind=str(params.get("kind") or "domain_fact"),
            )
        apr = self._engine.services.authz.request_approval(
            agent_id=self._agent_id,
            kind=f"brain_{mode}",
            vault_id=vault_id,
            payload=dict(params),
        )
        return {"status": "approval_required", "approval_id": apr.approval_id}

    def orch_board(
        self,
        *,
        view: str,
        project_id: str,
        limit: int,
        include_context: bool,
        budget: int,
    ) -> Mapping[str, object]:
        """Return ready DAG frontier or stage progress rollup."""
        vault_id = self._vault(project_id)
        return self._engine.services.orchestration.board(
            vault_id, view=view, limit=limit, agent_id=self._agent_id
        )

    def orch_act(self, params: Mapping[str, object]) -> Mapping[str, object]:
        """Claim, release, update a step, or propose a project plan."""
        vault_id = self._vault(str(params.get("project_id") or ""))
        return self._engine.services.orchestration.act(
            vault_id, agent_id=self._agent_id, params=params
        )

    def sync_ingest(
        self,
        *,
        provider: str,
        project_id: str,
        items: Sequence[Mapping[str, object]],
    ) -> Mapping[str, object]:
        """Ingest Tier-2 host-mediated external snapshots into ``project_id``."""
        vault_id = self._vault(project_id)
        return self._engine.services.connector_sync.sync_ingest(
            vault_id,
            agent_id=self._agent_id,
            provider=provider,
            items=items,
        )

    def project_map(self) -> Mapping[str, object]:
        """Return visible active projects under the current workspace profile."""
        return self._engine.services.orchestration.list_projects()

    def evidence_by_urn(self, urn: str) -> Mapping[str, object]:
        """Return evidence metadata for ``urn``."""
        return self.brain_get(urn_or_id=urn, level="evidence")


def build_http_mcp_server(engine: Engine, *, port: int = 0) -> LoopbackMCPServer:
    """Create a loopback Streamable HTTP MCP server backed by ``engine``."""

    def _authenticate(token: str) -> str | None:
        agent = engine.services.authz.authenticate_token(token)
        return None if agent is None else agent.agent_id

    def _dispatch(  # noqa: PLR0911
        agent_id: str, method: str, params: Mapping[str, object]
    ) -> Mapping[str, object]:
        backend = EngineConsolidatedBackend(engine, agent_id=agent_id)
        if method == "initialize":
            return {
                "protocolVersion": _MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                "serverInfo": {"name": "koku-hive", "version": koku_version},
            }
        if method in {"notifications/initialized", "ping"}:
            return {}
        if method == "tools/list":
            return {"tools": core_tool_descriptors()}
        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            raw_args = params.get("arguments", {})
            args: Mapping[str, object] = raw_args if isinstance(raw_args, Mapping) else {}
            return _invoke_tool(backend, tool_name, args)
        if method == "resources/list":
            return {"resources": core_resource_descriptors()}
        if method == "resources/read":
            uri = str(params.get("uri") or "")
            return _read_resource(backend, uri)
        if method == "prompts/list":
            return {"prompts": core_prompt_descriptors()}
        if method == "prompts/get":
            prompt_name = str(params.get("name") or "")
            raw_args = params.get("arguments", {})
            args = raw_args if isinstance(raw_args, Mapping) else {}
            text = render_core_prompt(prompt_name, args)
            return {
                "description": prompt_name,
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            }
        return _invoke_tool(backend, method, params)

    return LoopbackMCPServer(authenticator=_authenticate, dispatcher=_dispatch, port=port)


def _read_resource(backend: EngineConsolidatedBackend, uri: str) -> Mapping[str, object]:
    if uri == "hive://project/map":
        payload = backend.project_map()
    elif uri.startswith("hive://evidence/"):
        urn = uri[len("hive://evidence/") :]
        if not urn:
            raise EngineError("CTX-QRY-002")
        payload = backend.evidence_by_urn(urn)
    else:
        raise EngineError("CTX-QRY-002")
    return {
        "contents": [
            {
                "uri": uri,
                "mimeType": "application/json",
                "text": json.dumps(payload, ensure_ascii=False),
            }
        ]
    }


def _invoke_tool(  # noqa: PLR0911
    backend: EngineConsolidatedBackend, name: str, args: Mapping[str, object]
) -> Mapping[str, object]:
    if name == "brain_recall":
        raw_kinds = args.get("kinds")
        kinds = [str(k) for k in raw_kinds] if isinstance(raw_kinds, list) else []
        return backend.brain_recall(
            query=str(args.get("query") or ""),
            project_id=str(args.get("project_id") or ""),
            include_global=bool(args.get("include_global", True)),
            budget=int(args.get("budget", 350)),  # type: ignore[call-overload]
            level=str(args.get("level") or "l0"),
            since=str(args.get("since") or ""),
            kinds=kinds,
            explain=bool(args.get("explain", False)),
        )
    if name == "brain_context":
        return backend.brain_context(
            anchor=str(args.get("anchor") or ""),
            project_id=str(args.get("project_id") or ""),
            budget=int(args.get("budget", 400)),  # type: ignore[call-overload]
        )
    if name == "brain_get":
        return backend.brain_get(
            urn_or_id=str(args.get("urn_or_id") or ""),
            level=str(args.get("level") or "detail"),
        )
    if name == "brain_write":
        return backend.brain_write(args)
    if name == "orch_board":
        return backend.orch_board(
            view=str(args.get("view") or "next_steps"),
            project_id=str(args.get("project_id") or ""),
            limit=int(args.get("limit", 5)),  # type: ignore[call-overload]
            include_context=bool(args.get("include_context", True)),
            budget=int(args.get("budget", 450)),  # type: ignore[call-overload]
        )
    if name == "orch_act":
        return backend.orch_act(args)
    if name == "sync_ingest":
        raw_items = args.get("items", [])
        items = (
            [i for i in raw_items if isinstance(i, Mapping)] if isinstance(raw_items, list) else []
        )
        return backend.sync_ingest(
            provider=str(args.get("provider") or ""),
            project_id=str(args.get("project_id") or ""),
            items=items,
        )
    raise EngineError("CTX-IPC-002")
