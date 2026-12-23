"""Bind the model that writes pointers (ADR-055, ADR-064).

The tier is ``claude`` (Claude Code CLI, default model Claude Haiku 5.5), ``cursor`` (Cursor
CLI) or ``copilot`` (GitHub Copilot CLI); the last two use the model named in the config. koku
runs no model itself, so each sends redacted episode text off the machine: it needs
``remote=True``, which only an explicit user command passes (never the background cycle or a
config file), and the gate runs with an empty allow-list, so only ``public`` and ``internal``
episodes can pass.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from koku.memory.settings import MemorySettings
from koku.mining.errors import MiningError
from koku.mining.providers import Provider, make_provider
from koku.model.enums import Sensitivity
from koku.pointers.generator import ModelFor, PointerModel

HAIKU = "claude-haiku-5-5"


@dataclass(slots=True)
class _Bound:
    tier: str
    model_id: str
    provider: Provider

    def complete(self, system: str, user: str, schema: Mapping[str, object]) -> str:
        return self.provider.chat(system, user, schema)


def model_for(
    settings: MemorySettings, audit_path: Path | None = None, *, remote: bool = False
) -> ModelFor | None:
    """A per-label model chooser, or None when the tier is T0 or nothing is reachable."""
    if settings.tier == "T0":
        return None
    cache: dict[str, PointerModel | None] = {}

    def choose(label: str) -> PointerModel | None:
        if label in cache:
            return cache[label]
        try:
            sensitivity = Sensitivity(label)
        except ValueError:
            sensitivity = Sensitivity.PERSONAL
        bound: PointerModel | None = None
        # Cursor has no sensible default model; Claude Code defaults to Haiku 5.5.
        model = settings.model or (HAIKU if settings.tier == "claude" else "")
        try:
            provider = make_provider(
                settings.tier,
                model,
                sensitivity=sensitivity,
                remote_enabled=remote,
                audit_path=audit_path,
            )
            bound = _Bound(settings.tier, provider.model_digest, provider)
        except MiningError:
            bound = None
        cache[label] = bound
        return bound

    return choose
