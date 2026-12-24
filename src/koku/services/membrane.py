"""Security & Governance Membrane for all provider plugin calls (M2 / §4.2).

Every call from domain services into any synthesis or connector plugin passes through
:class:`ProviderMembrane`. It enforces:

1. Active authorization grant in :class:`AuthzService` and connector enablement in
   :class:`PluginService`.
2. Fail-closed ``Locality x Sensitivity`` gating (``CTX-SEC-061``).
3. Pre-flight outbound redaction and inbound ``ExternalItem`` redaction via
   :class:`PolicyService`.
4. Synthesis token budget caps and counts-only policy tally auditing.

Sensitivity handling: prompts and external item bodies are redacted in memory and never logged.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from koku.contracts.providers import (
    ConnectorProvider,
    ExternalItem,
    Locality,
    SynthesisRequest,
    SynthesisResult,
)
from koku.engine.errors import EngineError
from koku.model.enums import Sensitivity
from koku.security import policy as security_policy
from koku.security.policy import Decision
from koku.services.authz import AuthzService
from koku.services.base import Service
from koku.services.handles import EnvironmentHandles
from koku.services.plugins import PluginService
from koku.services.policy import PolicyService
from koku.services.runtime import Runtime

__all__ = ["ExternalItem", "ProviderMembrane", "evaluate_locality_sensitivity"]


def evaluate_locality_sensitivity(
    locality: Locality,
    sensitivity: Sensitivity | str,
    *,
    kind: str = "connector",
    remote_approved: bool = False,
    allow_sealed_local_index: bool = False,
) -> Decision:
    """Delegate ``Locality x Sensitivity`` gating to the single policy module (ADR-072)."""
    return security_policy.plugin_locality(
        sensitivity,
        locality.value,
        kind=kind,
        remote_approved=remote_approved,
        allow_sealed_local_index=allow_sealed_local_index,
    )


class ProviderMembrane(Service):
    """Single policy-enveloped gateway for invoking registered plugins."""

    def __init__(
        self,
        rt: Runtime,
        handles: EnvironmentHandles,
        authz: AuthzService,
        plugins: PluginService,
        policy: PolicyService,
    ) -> None:
        super().__init__(rt, handles)
        self._authz = authz
        self._plugins = plugins
        self._policy = policy

    def invoke_synthesis(
        self,
        *,
        agent_id: str,
        vault_id: str,
        provider_id: str,
        sensitivity: Sensitivity | str,
        req: SynthesisRequest,
        remote_approved: bool = False,
        daily_token_cap: int = 200_000,
        spent_tokens: int = 0,
    ) -> SynthesisResult:
        """Authorize, gate, redact, budget-check, and invoke a registered synthesis provider."""
        if not self._authz.workspace_allows_vault(vault_id):
            raise EngineError("CTX-AUTHZ-WS")
        if (
            self._authz.check_grant(
                agent_id,
                scope_kind="connector",
                scope_id=provider_id,
                capability="synthesis",
            )
            is None
        ):
            raise EngineError("CTX-AUTHZ-001")
        if not self._plugins.is_enabled(provider_id):
            raise EngineError("CTX-PLUG-001")
        provider = self._plugins.get_synthesis(provider_id)
        if provider is None or not provider.is_available():
            raise EngineError("CTX-PLUG-002")

        caps = provider.capabilities()
        decision = evaluate_locality_sensitivity(
            caps.locality,
            sensitivity,
            kind="synthesis",
            remote_approved=remote_approved,
        )
        if not decision.allowed:
            raise EngineError("CTX-SEC-061")

        if spent_tokens + req.max_output_tokens > daily_token_cap:
            raise EngineError("CTX-MEM-BUDGET")

        redactor = self._policy.redactor()
        redacted_prompt = redactor.redact(req.prompt).text[: caps.max_input_chars]
        safe_req = replace(req, prompt=redacted_prompt)
        return provider.complete_structured(safe_req)

    def invoke_connector_fetch(
        self,
        *,
        agent_id: str,
        vault_id: str,
        provider_id: str,
        uri: str,
        sensitivity: Sensitivity | str = Sensitivity.INTERNAL,
        remote_approved: bool = False,
    ) -> ExternalItem:
        """Authorize, gate, fetch one external item, and scrub inbound text before return."""
        provider = self._authorized_connector(
            agent_id=agent_id,
            vault_id=vault_id,
            provider_id=provider_id,
            sensitivity=sensitivity,
            remote_approved=remote_approved,
        )
        redactor = self._policy.redactor()
        safe_uri = redactor.redact(uri).text
        item = provider.fetch_item(safe_uri)
        return self._scrub_item(item)

    def invoke_connector_updates(
        self,
        *,
        agent_id: str,
        vault_id: str,
        provider_id: str,
        query: Mapping[str, object],
        since_iso: str | None = None,
        sensitivity: Sensitivity | str = Sensitivity.INTERNAL,
        remote_approved: bool = False,
    ) -> list[ExternalItem]:
        """Authorize, gate, list external updates, and scrub every inbound item."""
        provider = self._authorized_connector(
            agent_id=agent_id,
            vault_id=vault_id,
            provider_id=provider_id,
            sensitivity=sensitivity,
            remote_approved=remote_approved,
        )
        redactor = self._policy.redactor()
        safe_query = {
            k: redactor.redact(v).text if isinstance(v, str) else v for k, v in query.items()
        }
        items = provider.list_updates(safe_query, since_iso=since_iso)
        self._plugins.mark_synced(provider_id)
        return [self._scrub_item(item) for item in items]

    def _authorized_connector(
        self,
        *,
        agent_id: str,
        vault_id: str,
        provider_id: str,
        sensitivity: Sensitivity | str,
        remote_approved: bool,
    ) -> ConnectorProvider:
        if not self._authz.workspace_allows_vault(vault_id):
            raise EngineError("CTX-AUTHZ-WS")
        if (
            self._authz.check_grant(
                agent_id,
                scope_kind="connector",
                scope_id=provider_id,
                capability="read",
            )
            is None
        ):
            raise EngineError("CTX-AUTHZ-001")
        if not self._plugins.is_enabled(provider_id):
            raise EngineError("CTX-PLUG-001")
        provider = self._plugins.get_connector(provider_id)
        if provider is None:
            raise EngineError("CTX-PLUG-002")
        caps = provider.capabilities()
        decision = evaluate_locality_sensitivity(
            caps.locality,
            sensitivity,
            kind="connector",
            remote_approved=remote_approved,
        )
        if not decision.allowed:
            raise EngineError("CTX-SEC-061")
        return provider

    def _scrub_item(self, item: ExternalItem) -> ExternalItem:
        redactor = self._policy.redactor()
        return replace(
            item,
            title=redactor.redact(item.title).text,
            body=redactor.redact(item.body).text,
        )
