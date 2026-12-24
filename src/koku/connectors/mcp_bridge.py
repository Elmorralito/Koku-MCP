"""Tier-1 MCP Bridge Connector (stdio + Streamable HTTP, M3 §5.2).

Wraps stdio or Streamable HTTP MCP connectors behind ``ConnectorProvider``
while enforcing ``refuse_non_connector`` (ADR-066) for stdio commands and normalizing results
into immutable-UID :class:`ExternalItem` records.

Sensitivity handling: raw items are returned to ``ProviderMembrane`` which scrubs titles and
bodies via ``Redactor`` before any storage or logging.
"""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urlparse

from koku.contracts.providers import ExternalItem, Locality, ProviderCaps
from koku.engine.errors import EngineError
from koku.resolvers.mcp_caller import refuse_non_connector

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so an upstream server cannot redirect to internal metadata IPs."""

    def redirect_request(  # noqa: PLR0917
        self, req: object, fp: object, code: int, msg: str, headers: object, newurl: str
    ) -> None:
        close = getattr(fp, "close", None)
        if callable(close):
            close()
        raise EngineError("CTX-CONN-URL")


def _validate_http_endpoint(url: str) -> str:
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if not host or parsed.username or parsed.password:
        raise EngineError("CTX-CONN-URL")
    if parsed.scheme == "http":
        if host not in _LOOPBACK_HOSTS:
            raise EngineError("CTX-CONN-URL")
        return url.strip()
    if parsed.scheme == "https":
        return url.strip()
    raise EngineError("CTX-CONN-URL")


#: Default connector templates shipped for common external work systems (M3 §5.2).
DEFAULT_CONNECTOR_TEMPLATES: dict[str, dict[str, object]] = {
    "github": {
        "scheme": "github://",
        "fetch_tool": "get_issue",
        "list_tool": "list_issues",
        "env_vars": ["GITHUB_PERSONAL_ACCESS_TOKEN"],
    },
    "jira": {
        "scheme": "jira://",
        "fetch_tool": "jira_get_issue",
        "list_tool": "jira_search",
        "env_vars": ["JIRA_URL", "JIRA_API_TOKEN"],
    },
    "linear": {
        "scheme": "linear://",
        "fetch_tool": "get_issue",
        "list_tool": "list_issues",
        "env_vars": ["LINEAR_API_KEY"],
    },
    "confluence": {
        "scheme": "confluence://",
        "fetch_tool": "confluence_get_page",
        "list_tool": "confluence_search",
        "env_vars": ["CONFLUENCE_URL", "CONFLUENCE_API_TOKEN"],
    },
    "slack": {
        "scheme": "slack://",
        "fetch_tool": "get_thread",
        "list_tool": "search_messages",
        "env_vars": ["SLACK_BOT_TOKEN"],
    },
}

ToolCaller = Callable[[str, Mapping[str, object]], Mapping[str, object]]


def _normalize_item(
    raw: Mapping[str, object], provider: str, fallback_uri: str = ""
) -> ExternalItem:
    uid = str(raw.get("external_uid") or raw.get("node_id") or raw.get("id") or "").strip()
    display_uri = str(raw.get("display_uri") or raw.get("url") or fallback_uri).strip()
    if not uid:
        uid = f"{provider}:{display_uri}"
    meta_raw = raw.get("metadata")
    metadata: Mapping[str, object] = dict(meta_raw) if isinstance(meta_raw, Mapping) else {}
    return ExternalItem(
        external_uid=uid,
        display_uri=display_uri,
        provider=provider,
        kind=str(raw.get("kind", "issue")),
        title=str(raw.get("title", "")),
        body=str(raw.get("body", "")),
        status=str(raw.get("status", "open")),
        etag=str(raw.get("etag", "")),
        updated_at_iso=str(raw.get("updated_at") or raw.get("updated_at_iso") or ""),
        metadata=metadata,
    )


@dataclass(slots=True)
class McpBridgeConnector:
    """Tier-1 stdio or Streamable HTTP MCP bridge implementing ``ConnectorProvider``."""

    provider_id: str
    provider_name: str
    transport: str = "stdio"  # 'stdio' | 'http'
    command: tuple[str, ...] = ()
    endpoint: str = ""
    fetch_tool: str = "get_item"
    list_tool: str = "list_items"
    env_vars: tuple[str, ...] = ()
    locality: Locality = Locality.LOCAL_SUBPROCESS
    bearer_token: str = ""
    tool_caller: ToolCaller | None = None

    def __post_init__(self) -> None:
        if self.transport == "stdio" and self.command:
            refuse_non_connector(self.command)

    def capabilities(self) -> ProviderCaps:
        """Declare bridge capabilities and locality."""
        return ProviderCaps(
            provider_id=self.provider_id,
            kind="connector",
            locality=self.locality,
            supports_structured_json=True,
            declares_env_vars=self.env_vars,
        )

    def _call_tool(self, tool_name: str, arguments: Mapping[str, object]) -> Mapping[str, object]:
        if self.tool_caller is not None:
            return self.tool_caller(tool_name, arguments)
        if self.transport == "http":
            return self._call_http_mcp(tool_name, arguments)
        raise EngineError("CTX-CONN-TRANSPORT")

    def _call_http_mcp(
        self, tool_name: str, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        endpoint = _validate_http_endpoint(self.endpoint)
        payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": dict(arguments)},
            }
        ).encode("utf-8")
        headers = {"Content-Type": "application/json", "Connection": "close"}
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"
        req = urllib.request.Request(  # noqa: S310
            endpoint,
            data=payload,
            headers=headers,
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
        try:
            with opener.open(req, timeout=15) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
        except (OSError, ValueError) as exc:
            raise EngineError("CTX-RES-050") from exc
        if not isinstance(parsed, dict) or "error" in parsed:
            raise EngineError("CTX-RES-050")
        result = parsed.get("result")
        return result if isinstance(result, Mapping) else {}

    def fetch_item(self, uri: str) -> ExternalItem:
        """Fetch one normalized external object via the bridged MCP tool."""
        raw = self._call_tool(self.fetch_tool, {"uri": uri})
        return _normalize_item(raw, self.provider_name, fallback_uri=uri)

    def list_updates(
        self, query: Mapping[str, object], since_iso: str | None = None
    ) -> list[ExternalItem]:
        """List updated external objects via the bridged MCP tool."""
        args: dict[str, object] = dict(query)
        if since_iso:
            args["since"] = since_iso
        raw = self._call_tool(self.list_tool, args)
        items_raw = raw.get("items", [])
        if not isinstance(items_raw, list):
            return []
        return [
            _normalize_item(entry, self.provider_name)
            for entry in items_raw
            if isinstance(entry, Mapping)
        ]
