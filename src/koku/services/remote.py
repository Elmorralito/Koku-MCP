"""Remote resolvers: Jira, Confluence and Slack through the user's own connectors (ADR-051).

Kept as its own service so the keep/cut decision (ADR-068 D2) removes exactly one service.
A connector is never a model or an agent (ADR-066, ``PolicyService.check_connector``).

Sensitivity handling: remote text is mined into the encrypted environment and never logged.
Results carry counts only.
"""

from __future__ import annotations

from datetime import UTC, datetime

from koku.engine.errors import EngineError
from koku.engine.remote import Remotes
from koku.model.enums import Sensitivity
from koku.resolvers import remote
from koku.resolvers.adapter import RemoteError
from koku.resolvers.spec import parse_anchor
from koku.services.base import Service, locked
from koku.services.handles import EnvironmentHandles
from koku.services.runtime import Runtime
from koku.storage.environment import EnvironmentFile


class RemoteService(Service):
    """Pull one remote object; re-check every remote asset by change signal."""

    def __init__(self, rt: Runtime, handles: EnvironmentHandles, remotes: Remotes) -> None:
        super().__init__(rt, handles)
        self._remotes = remotes

    @locked
    def pull(self, env_id: str, uri: str) -> dict[str, object]:
        """Read one remote object (``jira://KEY``, ``confluence://ID``, ``slack://CH/TS``).

        ``CTX-RES-053`` when the uri is not an anchor or no connector serves its scheme;
        ``CTX-RES-050`` when the connector cannot answer. Returns the statement count.
        """
        record = self.handles.require(env_id)
        anchor = parse_anchor(uri)
        adapter = None if anchor is None else self._remotes.adapters().get(anchor.scheme)
        if anchor is None or adapter is None:
            raise EngineError("CTX-RES-053")
        level = Sensitivity(record.sensitivity)
        when = datetime.now(tz=UTC)

        def write(env: EnvironmentFile) -> dict[str, object]:
            try:
                count = remote.pull(
                    env, adapter, anchor, domain=record.domain, sensitivity=level, when=when
                )
            except RemoteError as exc:
                raise EngineError(exc.code) from None
            self.rt.mark_dirty(env_id)
            self.handles.publish(env_id, "remote.pulled", counts={"statements": count}, env=env)
            return {"statements": count, "calls": adapter.api_calls_used}

        return self.handles.with_env(env_id, write)

    @locked
    def recheck(self, env_id: str, *, pull_changed: bool = False) -> dict[str, object]:
        """Re-check every remote asset by change signal; no model is called (ADR-051)."""
        self.handles.require(env_id)
        adapters = self._remotes.adapters()
        when = datetime.now(tz=UTC)

        def write(env: EnvironmentFile) -> dict[str, object]:
            report = remote.recheck(env, adapters, when=when, pull_changed=pull_changed)
            if report.changed or report.unreachable or report.unchanged:
                self.rt.mark_dirty(env_id)
            return dict(report.to_dict())

        return self.handles.with_env(env_id, write)

    def close(self) -> None:
        """Stop every connector this engine started."""
        self._remotes.close()
