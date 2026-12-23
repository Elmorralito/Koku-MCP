"""Policy-enveloped execution membrane for all pluggable providers (ADR-073).

Security stays in core, never in plugins. Before any provider executes, the membrane checks:
1. Locality x Sensitivity (``confidential``, ``personal``, and ``sealed`` never cross
   ``REMOTE_NETWORK``; ``sealed`` never leaves local storage).
2. Explicit local authorization grant (when a ``grant_check`` callback is wired).
3. Token budget cap.
4. Redaction before egress.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from koku.contracts.providers import Locality, ProviderCaps, SynthesisProvider
from koku.model.enums import Sensitivity

_REMOTE_ALLOWED: frozenset[Sensitivity] = frozenset({Sensitivity.PUBLIC, Sensitivity.INTERNAL})


class MembraneError(PermissionError):
    """Raised when a provider invocation is refused by the governance membrane."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True, slots=True)
class BudgetGuard:
    """Hard per-call token ceiling enforced before calling a synthesis provider."""

    max_tokens: int = 1024

    def check(self, requested: int) -> None:
        """Raise :class:`MembraneError` if ``requested`` exceeds ``max_tokens``."""
        if requested > self.max_tokens:
            raise MembraneError("KOKU-MEM-003", f"requested {requested} > cap {self.max_tokens}")


def check_locality(caps: ProviderCaps, sensitivity: Sensitivity, *, remote_enabled: bool) -> None:
    """Enforce ``Locality x Sensitivity`` before invoking any plugin."""
    if sensitivity is Sensitivity.SEALED:
        raise MembraneError("KOKU-MEM-001", "sealed content may never enter a provider")
    if caps.locality is Locality.REMOTE_NETWORK:
        if not remote_enabled:
            raise MembraneError("KOKU-MEM-002", "remote provider calls require explicit --remote")
        if sensitivity not in _REMOTE_ALLOWED:
            raise MembraneError(
                "KOKU-MEM-001",
                f"sensitivity={sensitivity.value} cannot cross REMOTE_NETWORK boundary",
            )


@dataclass(slots=True)
class ProviderMembrane:
    """Wraps plugin invocations with locality, authz, budget, and redaction enforcement."""

    redact: Callable[[str], str] = lambda text: text
    grant_check: Callable[[ProviderCaps], bool] | None = None
    budget: BudgetGuard = BudgetGuard()

    def invoke_synthesis(
        self,
        provider: SynthesisProvider,
        prompt: str,
        *,
        sensitivity: Sensitivity,
        remote_enabled: bool = False,
        max_tokens: int = 512,
    ) -> str:
        """Authorize, redact, budget-check, and invoke ``provider.synthesize``."""
        check_locality(provider.caps, sensitivity, remote_enabled=remote_enabled)
        if self.grant_check is not None and not self.grant_check(provider.caps):
            raise MembraneError("KOKU-MEM-004", f"missing grant for {provider.caps.provider_id}")
        self.budget.check(max_tokens)
        scrubbed = self.redact(prompt)
        return provider.synthesize(scrubbed, max_tokens=max_tokens)
