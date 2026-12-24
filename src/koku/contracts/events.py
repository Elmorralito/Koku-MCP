"""Domain events: what changed in the second brain, never what it says (ADR-068 §event feed).

Sensitivity handling: an event carries ids, a type and counts only. No text, no paths, no
query, so the feed passes the same rules as logs (docs/v2/06-security-and-privacy.md).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

#: The event types services publish.
EVENT_TYPES = frozenset(
    {
        "environment.registered",
        "environment.moved",
        "environment.purged",
        "key.rotated",
        "statement.recorded",
        "statement.retyped",
        "session.saved",
        "asset.mined",
        "files.synced",
        "remote.pulled",
        "memory.cycled",
        "memory.source_set",  # a source opted in or out; with --forget its rows are gone
        "pointers.generated",
        "node.forgotten",
        "node.verified",
        # Teaching (ADR-069): one per applied action, ids only.
        "node.corrected",
        "node.confirmed",
        "node.added",
        "node.deactivated",
        "node.reactivated",
        "node.relabeled",
        "nodes.merged",
        "node.annotated",
        "nodes.linked",
        "nodes.unlinked",
        "contradiction.kept",
        "teach.undone",
        # 3-tier vaults, orchestration, interactive authz & telemetry (M1-M3): ids/counts only.
        "vault.registered",
        "vault.workspace_bound",
        "workspace.activated",
        "node.promoted",
        "node.overridden",
        "card.updated",
        "orch.project_created",
        "orch.stage_updated",
        "orch.item_synced",
        "orch.step_updated",
        "orch.step_claimed",
        "orch.lease_expired",
        "orch.handoff_recorded",
        "orch.plan_proposed",
        "authz.requested",
        "authz.resolved",
        "authz.grant_revoked",
        "connector.synced",
        "metrics.updated",
    }
)


@dataclass(frozen=True, slots=True)
class Event:
    """One change, published after the write that caused it committed."""

    seq: int
    ts: datetime
    env_id: str
    type: str
    ids: tuple[str, ...] = ()
    counts: Mapping[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        """The wire form of ``events.poll``."""
        return {
            "seq": self.seq,
            "ts": self.ts.isoformat(),
            "env_id": self.env_id,
            "type": self.type,
            "ids": list(self.ids),
            "counts": dict(self.counts),
        }


def counts_of(body: Mapping[str, object], prefix: str = "") -> dict[str, int]:
    """The integer counts in a result, nested keys joined with dots. Strings are dropped."""
    out: dict[str, int] = {}
    for key, value in body.items():
        name = f"{prefix}{key}"
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            out[name] = value
        elif isinstance(value, Mapping):
            out.update(counts_of(value, f"{name}."))
    return out
