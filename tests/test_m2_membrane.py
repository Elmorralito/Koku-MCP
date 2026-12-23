from __future__ import annotations

import pytest

from koku.contracts.providers import Locality, ProviderCaps, SynthesisProvider
from koku.model.enums import Sensitivity
from koku.security.membrane import BudgetGuard, MembraneError, ProviderMembrane


class _FakeSynth:
    def __init__(self, locality: Locality) -> None:
        self.caps = ProviderCaps(provider_id=f"fake-{locality.value}", locality=locality)
        self.last_prompt = ""

    def synthesize(self, prompt: str, *, max_tokens: int = 512) -> str:
        self.last_prompt = prompt
        return f"ok:{max_tokens}"


def test_membrane_enforces_locality_sensitivity_and_remote_flag() -> None:
    remote = _FakeSynth(Locality.REMOTE_NETWORK)
    assert isinstance(remote, SynthesisProvider)
    membrane = ProviderMembrane(redact=lambda s: s.replace("SECRET", "[REDACTED]"))

    # Remote requires explicit --remote
    with pytest.raises(MembraneError, match="KOKU-MEM-002"):
        membrane.invoke_synthesis(remote, "hi", sensitivity=Sensitivity.PUBLIC)

    # Confidential/personal/sealed never cross REMOTE_NETWORK
    for label in (Sensitivity.CONFIDENTIAL, Sensitivity.PERSONAL, Sensitivity.SEALED):
        with pytest.raises(MembraneError, match="KOKU-MEM-001"):
            membrane.invoke_synthesis(remote, "hi", sensitivity=label, remote_enabled=True)

    # Allowed sensitivity passes with redaction
    out = membrane.invoke_synthesis(
        remote, "token=SECRET", sensitivity=Sensitivity.INTERNAL, remote_enabled=True, max_tokens=64
    )
    assert out == "ok:64"
    assert remote.last_prompt == "token=[REDACTED]"


def test_membrane_blocks_sealed_even_locally_and_enforces_budget_and_grant() -> None:
    local = _FakeSynth(Locality.LOCAL_IN_PROCESS)
    membrane = ProviderMembrane(
        grant_check=lambda caps: caps.provider_id == "allowed",
        budget=BudgetGuard(max_tokens=100),
    )
    with pytest.raises(MembraneError, match="KOKU-MEM-001"):
        membrane.invoke_synthesis(local, "hi", sensitivity=Sensitivity.SEALED)
    with pytest.raises(MembraneError, match="KOKU-MEM-004"):
        membrane.invoke_synthesis(local, "hi", sensitivity=Sensitivity.INTERNAL)

    local.caps = ProviderCaps(provider_id="allowed", locality=Locality.LOCAL_IN_PROCESS)
    with pytest.raises(MembraneError, match="KOKU-MEM-003"):
        membrane.invoke_synthesis(local, "hi", sensitivity=Sensitivity.INTERNAL, max_tokens=200)
    assert membrane.invoke_synthesis(local, "hi", sensitivity=Sensitivity.INTERNAL, max_tokens=50)
