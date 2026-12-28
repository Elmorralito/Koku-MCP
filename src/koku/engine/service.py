"""The user-level engine: the composition root of the service layer (ADR-068).

This process is the only writer (ADR-060). The shim reaches it over the socket (see ``ipc``)
and does not open these files itself. :class:`Engine` builds one :class:`Runtime`, one set of
open environment files and one instance of each service, and wires them by constructor
injection. It is also the in-process ``Client`` (through :class:`LocalClient`) and the
scheduler's entry point.

Sensitivity handling: query text, statement text and data keys pass through the services. They
are returned to the caller or stored in an encrypted file. They are not logged, and errors
carry codes only. A new recovery key is returned once to the caller and never stored.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from koku.engine.keys import KeyStore, MemoryKeyStore
from koku.services.authz import AuthzService
from koku.services.connector_sync import ConnectorSyncService
from koku.services.encoders import Encoders
from koku.services.environment import EnvironmentService
from koku.services.events import EventBus
from koku.services.graph import GraphService
from koku.services.handles import OPEN_FILES, EnvironmentHandles
from koku.services.ingest import IngestService
from koku.services.keys import KeyService
from koku.services.knowledge import KnowledgeService
from koku.services.local import LocalClient, Services
from koku.services.me import MeService
from koku.services.membrane import ProviderMembrane
from koku.services.orchestration import OrchestrationService
from koku.services.plugins import PluginService
from koku.services.pointer import PointerService
from koku.services.policy import PolicyService
from koku.services.recall import RecallService
from koku.services.runtime import Runtime
from koku.services.scheduler import IDLE_SECONDS, SchedulerService
from koku.services.session import SessionService
from koku.services.signals import RecallSignals
from koku.sources.base import Adapter as SourceAdapter
from koku.vector.embed import Embedder

__all__ = ["IDLE_SECONDS", "OPEN_FILES", "Engine"]


def build_services(
    data_dir: Path,
    keys: KeyStore,
    *,
    sources: Mapping[str, SourceAdapter] | None = None,
    embedder: Embedder | None = None,
) -> Services:
    """Build every service of one engine. Only :class:`Engine` calls this (single writer)."""
    rt = Runtime()
    events = EventBus()
    handles = EnvironmentHandles(data_dir, keys, events)
    policy = PolicyService(data_dir)
    encoders = Encoders(embedder)
    signals = RecallSignals()
    environment = EnvironmentService(rt, handles)
    me_node = MeService(rt, handles, environment)
    session = SessionService(rt, handles, policy)
    ingest = IngestService(rt, handles, encoders, sources)
    authz = AuthzService(rt, handles)
    plugins = PluginService(rt, handles)
    membrane = ProviderMembrane(rt, handles, authz, plugins, policy)
    orchestration = OrchestrationService(rt, handles, authz, policy)
    connector_sync = ConnectorSyncService(
        rt,
        handles,
        authz=authz,
        plugins=plugins,
        membrane=membrane,
        orchestration=orchestration,
        policy=policy,
    )
    return Services(
        runtime=rt,
        handles=handles,
        events=events,
        policy=policy,
        encoders=encoders,
        environment=environment,
        keys=KeyService(rt, handles),
        me=me_node,
        session=session,
        knowledge=KnowledgeService(rt, handles, session, policy, encoders, signals),
        recall=RecallService(rt, handles, encoders, me_node, signals),
        graph=GraphService(rt, handles, me_node),
        ingest=ingest,
        pointer=PointerService(rt, handles, policy),
        scheduler=SchedulerService(rt, handles, ingest, orchestration),
        authz=authz,
        plugins=plugins,
        membrane=membrane,
        orchestration=orchestration,
        connector_sync=connector_sync,
    )


class Engine(LocalClient):
    """One data directory: a registry plus one encrypted file per environment."""

    def __init__(
        self,
        data_dir: Path,
        keys: KeyStore | None = None,
        *,
        sources: Mapping[str, SourceAdapter] | None = None,
        embedder: Embedder | None = None,
    ) -> None:
        super().__init__(
            build_services(
                Path(data_dir),
                keys if keys is not None else MemoryKeyStore(),
                sources=sources,
                embedder=embedder,
            )
        )
        self._deck_lock = threading.Lock()
        self._deck_server: Any = None
        self.services.runtime.set_deck_hooks(self._ensure_deck_url, self._close_deck)

    def _ensure_deck_url(self, port: int = 0) -> dict[str, object]:
        with self._deck_lock:
            if self._deck_server is None:
                from koku.cli.ui_server import FlightDeckServer  # noqa: PLC0415

                srv = FlightDeckServer(self, port=port)
                srv.start()
                self._deck_server = srv
                return {"url": srv.launch_url, "port": srv.port}
            url = self._deck_server.reissue_launch_url()
            return {"url": url, "port": self._deck_server.port}

    def _close_deck(self) -> None:
        with self._deck_lock:
            srv = self._deck_server
            self._deck_server = None
        if srv is not None:
            srv.close()

    def close(self) -> None:
        """Close any lazy Flight Deck server and release engine resources."""
        self.services.runtime.close_deck()
        super().close()

    @property
    def handles(self) -> EnvironmentHandles:
        """The registry and the open environment files."""
        return self.services.handles

    def encoder(self, root: Path | None = None) -> Embedder:
        """The local embedding encoder (ADR-058): injected, configured, or auto-chosen."""
        return self.services.encoders.get(root)

    # -- scheduler (docs/v1/04 §6) -------------------------------------------------------------

    def idle_for(self) -> float:
        """Seconds since the last interactive request."""
        return self.services.runtime.idle_for()

    def interactive(self) -> AbstractContextManager[None]:
        """Hold background work off while a request waits for or runs on the engine.

        The socket server wraps every request but the background ones (``admin.ping``,
        ``events.poll``) in this.
        """
        return self.services.runtime.interactive()

    def tick(
        self, idle_seconds: float = IDLE_SECONDS, should_stop: Callable[[], bool] | None = None
    ) -> int:
        """One scheduler step: when idle, sync every environment and maintain dirty ones.

        The policy decisions counted since the last step go to the audit file (ADR-072).
        """
        synced = self.services.scheduler.tick(idle_seconds, should_stop)
        self.services.policy.flush(force=False)
        return synced

    def warm(self, should_stop: Callable[[], bool] | None = None) -> int:
        """Open every environment and fill its unmined cache before a request needs it."""
        return self.services.scheduler.warm(should_stop)
