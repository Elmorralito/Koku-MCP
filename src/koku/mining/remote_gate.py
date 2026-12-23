"""Sensitivity gate and audit log for a remote mining tier (ADR-005, docs/v1/23 CTX-SEC-061).

Nothing is sent until this gate allows it. The default is closed: remote mining is off, and
``confidential``, ``personal`` and ``sealed`` always stay local (``security.policy.LABELS``).
The log records the tier, the label and the decision; never section text, prompts or keys.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from koku.mining.errors import MiningError
from koku.model.enums import Sensitivity
from koku.security import policy


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """One gate decision. ``reason`` is a fixed token, not user content."""

    tier: str
    sensitivity: str
    allowed: bool
    reason: str


class AuditLog:
    """Decisions in memory, and on disk when a path is given. One JSON object per line."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.entries: list[AuditEntry] = []

    def record(self, entry: AuditEntry) -> None:
        """Append ``entry``. A disk failure keeps the in-memory record and does not raise."""
        self.entries.append(entry)
        if self.path is None:
            return
        line = json.dumps(
            {
                "tier": entry.tier,
                "sensitivity": entry.sensitivity,
                "allowed": entry.allowed,
                "reason": entry.reason,
            }
        )
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            return


def authorize_remote(
    sensitivity: Sensitivity,
    *,
    remote_enabled: bool,
    audit: AuditLog,
    tier: str = "T3",
) -> None:
    """Allow a remote call or raise ``CTX-SEC-061`` after writing the audit entry.

    The decision is the declared policy's (``security.policy.remote``): ``public`` and
    ``internal`` only, and only when remote mining is on. There is no per-call escape hatch;
    ``confidential``, ``personal`` and ``sealed`` never leave the machine (ADR-072 D1).
    """
    found = policy.remote(sensitivity, remote_enabled=remote_enabled)
    audit.record(AuditEntry(tier, sensitivity.value, found.allowed, found.code))
    if found.code == "remote_disabled":
        raise MiningError("CTX-SEC-061", "remote tier is not enabled")
    if not found.allowed:
        raise MiningError("CTX-SEC-061", "remote tier requested for a label not allowed")
