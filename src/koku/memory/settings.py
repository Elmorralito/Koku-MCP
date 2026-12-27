"""The ``memory`` section of ``.koku/config.yaml`` (docs/v2/05-contracts.md §5).

Opt-in is deliberately **not** read from here (ADR-057): a cloned repository could otherwise turn
transcript ingestion on for whoever opens it. This section only tunes how opted-in memory is
processed. The remote tier's switch is not read from here either (ADR-055 amendment): a
committed file must not be able to send transcript text off the machine. Remote pointer runs
happen only on an explicit ``koku pointers run --remote``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from koku.contracts.budgets import REMOTE_DAY_TOKENS, REMOTE_RUN_TOKENS
from koku.mining.settings import environment_config
from koku.security import policy

#: The shortest maximum age a person may set on their own machine (``koku policy retention``).
#: A committed config may only lengthen the default: retention deletes memory, so a cloned
#: repository must not be able to shorten it (wipe a teammate's memory) or turn it off
#: (ADR-072 D5, legacy-item audit).
MIN_AGE_DAYS = 30

#: ``T0`` rules only; ``claude`` / ``cursor`` / ``copilot`` / ``gemini``: that CLI writes pointers
#: on ``--remote`` runs (ADR-073).
TIERS = ("T0", "claude", "cursor", "copilot", "gemini")
ENCODERS = ("auto", "hash", "bge-m3")


@dataclass(frozen=True, slots=True)
class MemorySettings:
    """Pointer tier and budgets, episode gap, encoder."""

    tier: str = "T0"
    model: str = ""
    budget_run: int = REMOTE_RUN_TOKENS
    budget_day: int = REMOTE_DAY_TOKENS
    idle_gap_minutes: int = 30
    encoder: str = "hash"  # ADR-058 amendment: BGE-M3 is opt-in (live eval 2026-11-12)
    max_age_days: int = policy.MAX_AGE_DAYS  # ADR-072 D5; memory_settings reads it at call time


def memory_settings(root: Path) -> MemorySettings:
    """Settings for the environment at ``root`` over the defaults; invalid values are ignored."""
    found = environment_config(str(root / "x"))
    loaded = found[1] if found is not None else None
    section = loaded.get("memory") if isinstance(loaded, dict) else None
    section = section if isinstance(section, dict) else {}
    pointers = section.get("pointers")
    pointers = pointers if isinstance(pointers, dict) else {}
    episodes = section.get("episodes")
    episodes = episodes if isinstance(episodes, dict) else {}
    retention = section.get("retention")
    retention = retention if isinstance(retention, dict) else {}
    defaults = MemorySettings(max_age_days=policy.MAX_AGE_DAYS)  # read now: tests pin it
    tier = pointers.get("tier")
    encoder = section.get("encoder")
    return MemorySettings(
        tier=tier if tier in TIERS else defaults.tier,
        model=str(pointers.get("model") or ""),
        budget_run=_count(pointers.get("budget_run"), defaults.budget_run),
        budget_day=_count(pointers.get("budget_day"), defaults.budget_day),
        idle_gap_minutes=_count(episodes.get("idle_gap_minutes"), defaults.idle_gap_minutes),
        encoder=encoder if encoder in ENCODERS else defaults.encoder,
        max_age_days=_age(retention.get("max_age_days"), defaults.max_age_days),
    )


def _age(value: object, default: int) -> int:
    """A committed value only lengthens retention; shorter, ``0`` or anything else is ignored."""
    if isinstance(value, bool) or not isinstance(value, int) or default <= 0:
        return default
    return value if value > default else default


def machine_age(value: int | None) -> int | None:
    """A person's own setting (``0`` off, or at least :data:`MIN_AGE_DAYS`), else ``None``."""
    if value is None or value == 0 or value >= MIN_AGE_DAYS:
        return value
    return None


def _count(value: object, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return default
    return value
