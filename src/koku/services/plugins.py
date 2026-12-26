"""Plugin discovery, declarative ``connectors.yaml`` validation, and connector registry (M2).

Loads entry-point plugins (``koku.synthesis``, ``koku.embeddings``, ``koku.rerank``,
``koku.connectors``, ``koku.sources``) and declarative out-of-process connectors from
``~/.config/koku/connectors.yaml`` (strictly <= 64 KiB, zero inline secrets, env-var names only,
and respecting ``resolvers.mcp_caller.refuse_non_connector``).

Sensitivity handling: never logs or stores secret values; rejects configs containing credential
literals before registration.
"""

from __future__ import annotations

import importlib.metadata
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from koku.contracts.providers import (
    ConnectorProvider,
    EmbeddingProvider,
    Locality,
    RerankProvider,
    SynthesisProvider,
)
from koku.engine.errors import EngineError
from koku.mining.secrets import looks_like_secret
from koku.resolvers.mcp_caller import refuse_non_connector
from koku.services.base import Service
from koku.services.handles import EnvironmentHandles
from koku.services.runtime import Runtime

#: Maximum allowed byte size of declarative ``connectors.yaml`` (M2 §4.2).
MAX_CONNECTORS_CONFIG_BYTES = 65_536

#: Field names that must never appear in declarative connector configs (use ``env_vars`` instead).
_FORBIDDEN_SECRET_KEYS = frozenset(
    {"token", "api_key", "apikey", "secret", "password", "passwd", "bearer", "authorization"}
)


@dataclass(frozen=True, slots=True)
class ConnectorSpec:
    """Validated declarative connector entry persisted in ``connector_registry``."""

    connector_id: str
    provider: str
    tier: int  # 1 (MCP) | 2 (agent snapshot) | 3 (CLI)
    locality: Locality
    enabled: bool
    env_vars: tuple[str, ...] = ()
    command: tuple[str, ...] = ()
    endpoint: str = ""


def _parse_yaml_or_json(raw: str) -> object:
    """Parse JSON or YAML (using PyYAML if installed, else JSON fallback)."""
    stripped = raw.strip()
    if not stripped:
        return {}
    if stripped.startswith("{") or stripped.startswith("["):
        return json.loads(stripped)
    try:
        import yaml  # noqa: PLC0415

        return yaml.safe_load(stripped)
    except ImportError as exc:
        raise EngineError("CTX-PLUG-CFG") from exc


def _reject_inline_secrets(obj: object) -> None:
    """Fail closed if any key or string value looks like an embedded credential."""
    if isinstance(obj, Mapping):
        for key, val in obj.items():
            if str(key).lower() in _FORBIDDEN_SECRET_KEYS:
                raise EngineError("CTX-PLUG-SECRET")
            _reject_inline_secrets(val)
    elif isinstance(obj, list):
        for item in obj:
            _reject_inline_secrets(item)
    elif isinstance(obj, str) and looks_like_secret(obj):
        raise EngineError("CTX-PLUG-SECRET")


def load_connectors_config(path: Path) -> list[ConnectorSpec]:
    """Read and strictly validate ``connectors.yaml`` (<= 64 KiB, zero inline secrets)."""
    if not path.is_file():
        return []
    raw_bytes = path.read_bytes()
    if len(raw_bytes) > MAX_CONNECTORS_CONFIG_BYTES:
        raise EngineError("CTX-PLUG-SIZE")
    try:
        parsed = _parse_yaml_or_json(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise EngineError("CTX-PLUG-CFG") from exc
    if not isinstance(parsed, Mapping):
        raise EngineError("CTX-PLUG-CFG")
    _reject_inline_secrets(parsed)
    entries = parsed.get("connectors", [])
    if not isinstance(entries, list):
        raise EngineError("CTX-PLUG-CFG")
    specs: list[ConnectorSpec] = []
    for item in entries:
        if not isinstance(item, Mapping):
            raise EngineError("CTX-PLUG-CFG")
        cid = str(item.get("id", "")).strip()
        provider = str(item.get("provider", cid)).strip()
        tier = int(item.get("tier", 1))
        if not cid or tier not in (1, 2, 3):
            raise EngineError("CTX-PLUG-CFG")
        try:
            locality = Locality(str(item.get("locality", Locality.LOCAL_SUBPROCESS.value)))
        except ValueError as exc:
            raise EngineError("CTX-PLUG-CFG") from exc
        cmd_raw = item.get("command", ())
        command = tuple(str(p) for p in cmd_raw) if isinstance(cmd_raw, list) else ()
        if command:
            refuse_non_connector(command)
        env_raw = item.get("env_vars", ())
        env_vars = tuple(str(e) for e in env_raw) if isinstance(env_raw, list) else ()
        specs.append(
            ConnectorSpec(
                connector_id=cid,
                provider=provider,
                tier=tier,
                locality=locality,
                enabled=bool(item.get("enabled", False)),
                env_vars=env_vars,
                command=command,
                endpoint=str(item.get("endpoint", "")),
            )
        )
    return specs


def discover_entry_points(group: str) -> dict[str, object]:
    """Discover installed PEP 621 entry points for ``koku.<kind>`` without importing broken ones."""
    found: dict[str, object] = {}
    for ep in importlib.metadata.entry_points(group=group):
        found[ep.name] = ep
    return found


class PluginService(Service):
    """In-memory provider instances plus persisted ``connector_registry`` state."""

    def __init__(self, rt: Runtime, handles: EnvironmentHandles) -> None:
        super().__init__(rt, handles)
        self._synthesis: dict[str, SynthesisProvider] = {}
        self._connectors: dict[str, ConnectorProvider] = {}
        self._embeddings: dict[str, EmbeddingProvider] = {}
        self._rerankers: dict[str, RerankProvider] = {}

    def register_synthesis(
        self, provider: SynthesisProvider, *, enabled: bool = False, tier: int = 3
    ) -> None:
        """Register a synthesis provider instance and record its capabilities."""
        caps = provider.capabilities()
        self._synthesis[caps.provider_id] = provider
        self.upsert_registry_entry(
            connector_id=caps.provider_id,
            provider=caps.provider_id,
            tier=tier,
            locality=caps.locality,
            enabled=enabled,
            config={"kind": caps.kind, "env_vars": list(caps.declares_env_vars)},
        )

    def register_connector(
        self, provider: ConnectorProvider, *, enabled: bool = False, tier: int = 1
    ) -> None:
        """Register a connector provider instance and persist its metadata."""
        caps = provider.capabilities()
        self._connectors[caps.provider_id] = provider
        self.upsert_registry_entry(
            connector_id=caps.provider_id,
            provider=caps.provider_id,
            tier=tier,
            locality=caps.locality,
            enabled=enabled,
            config={"kind": caps.kind, "env_vars": list(caps.declares_env_vars)},
        )

    def register_embedding(self, provider: EmbeddingProvider) -> None:
        """Register a local embedding provider."""
        self._embeddings[provider.capabilities().provider_id] = provider

    def register_reranker(self, provider: RerankProvider) -> None:
        """Register a local cross-encoder rerank provider."""
        self._rerankers[provider.capabilities().provider_id] = provider

    def get_synthesis(self, provider_id: str) -> SynthesisProvider | None:
        """Return registered synthesis provider by id."""
        return self._synthesis.get(provider_id)

    def get_connector(self, provider_id: str) -> ConnectorProvider | None:
        """Return registered connector provider by id."""
        return self._connectors.get(provider_id)

    def upsert_registry_entry(
        self,
        *,
        connector_id: str,
        provider: str,
        tier: int,
        locality: Locality,
        enabled: bool,
        config: Mapping[str, object],
    ) -> None:
        """Persist or update one connector entry in ``registry.duckdb:connector_registry``."""
        _reject_inline_secrets(config)
        with self.rt.registry_lock, self.handles.registry.lock:
            self.handles.registry._env.execute(
                """
                INSERT INTO connector_registry
                  (connector_id, provider, tier, locality, enabled, config_json, last_synced_at)
                VALUES (?, ?, ?, ?, ?, ?, NULL)
                ON CONFLICT (connector_id) DO UPDATE SET
                  provider = excluded.provider,
                  tier = excluded.tier,
                  locality = excluded.locality,
                  enabled = excluded.enabled,
                  config_json = excluded.config_json
                """,
                [
                    connector_id,
                    provider,
                    tier,
                    locality.value,
                    enabled,
                    json.dumps(dict(config), sort_keys=True),
                ],
            )
            self.handles.registry._env.checkpoint()

    def set_enabled(self, connector_id: str, enabled: bool) -> bool:
        """Enable or disable a connector in ``connector_registry``."""
        with self.rt.registry_lock, self.handles.registry.lock:
            row = self.handles.registry._env.execute(
                "SELECT connector_id FROM connector_registry WHERE connector_id = ?",
                [connector_id],
            ).fetchone()
            if row is None:
                return False
            self.handles.registry._env.execute(
                "UPDATE connector_registry SET enabled = ? WHERE connector_id = ?",
                [enabled, connector_id],
            )
            self.handles.registry._env.checkpoint()
        return True

    def is_enabled(self, connector_id: str) -> bool:
        """Return True iff ``connector_id`` exists and ``enabled = TRUE``."""
        with self.rt.registry_lock, self.handles.registry.lock:
            row = self.handles.registry._env.execute(
                "SELECT enabled FROM connector_registry WHERE connector_id = ?",
                [connector_id],
            ).fetchone()
        return bool(row and row[0])

    def mark_synced(self, connector_id: str) -> None:
        """Record the latest sync timestamp and publish a privacy-safe event."""
        now = datetime.now(UTC).replace(tzinfo=None)
        with self.rt.registry_lock, self.handles.registry.lock:
            self.handles.registry._env.execute(
                "UPDATE connector_registry SET last_synced_at = ? WHERE connector_id = ?",
                [now, connector_id],
            )
        self.handles.events.publish("connector.synced", connector_id, ids=(connector_id,))

    def list_connectors(self) -> list[dict[str, object]]:
        """List all persisted connector registry rows (no secrets)."""
        with self.rt.registry_lock, self.handles.registry.lock:
            rows = self.handles.registry._env.execute(
                "SELECT connector_id, provider, tier, locality, enabled, config_json "
                "FROM connector_registry ORDER BY connector_id"
            ).fetchall()
        return [
            {
                "connector_id": str(r[0]),
                "provider": str(r[1]),
                "tier": int(r[2]),
                "locality": str(r[3]),
                "enabled": bool(r[4]),
                "config": json.loads(str(r[5])) if r[5] else {},
            }
            for r in rows
        ]

    def load_declarative(self, path: Path) -> list[ConnectorSpec]:
        """Validate ``connectors.yaml`` and upsert each entry into ``connector_registry``."""
        specs = load_connectors_config(path)
        for spec in specs:
            self.upsert_registry_entry(
                connector_id=spec.connector_id,
                provider=spec.provider,
                tier=spec.tier,
                locality=spec.locality,
                enabled=spec.enabled,
                config={
                    "env_vars": list(spec.env_vars),
                    "command": list(spec.command),
                    "endpoint": spec.endpoint,
                },
            )
        return specs
