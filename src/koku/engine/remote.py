"""The engine's connectors: the user's own MCP servers for Jira, Confluence and Slack (ADR-051).

``connectors.yaml`` in the data directory names, per scheme, the command that starts a
connector. Nothing is started until a pull or a recheck needs it, and every connector is stopped
when the engine closes. Tests and embedders can pass ready-made adapters instead.

Sensitivity handling: this module holds commands and adapters, never remote text.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from koku.engine.errors import EngineError
from koku.resolvers.adapter import Adapter, Caller
from koku.resolvers.mcp_caller import McpCaller
from koku.resolvers.spec import ConnectorError, load_connectors

FILE = "connectors.yaml"


class Remotes:
    """Adapters by scheme: given, or built from ``connectors.yaml`` on first use."""

    def __init__(self, data_dir: Path, adapters: Mapping[str, Adapter] | None = None) -> None:
        self._file = data_dir / FILE
        self._adapters: dict[str, Adapter] | None = None if adapters is None else dict(adapters)
        self._callers: list[Caller] = []

    def adapters(self) -> Mapping[str, Adapter]:
        """The adapters by scheme. ``CTX-RES-052`` when the file cannot be used."""
        if self._adapters is None:
            try:
                found = load_connectors(self._file)
            except ConnectorError as exc:
                raise EngineError(exc.code) from None
            built: dict[str, Adapter] = {}
            for scheme, connector in found.items():
                caller = McpCaller(connector.command, connector.env)
                self._callers.append(caller)
                built[scheme] = Adapter(connector.spec, caller, connector.extra)
            self._adapters = built
        return self._adapters

    def close(self) -> None:
        """Stop every connector this object started."""
        for caller in self._callers:
            caller.close()
        self._callers.clear()
        self._adapters = None
