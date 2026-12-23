"""Consolidated 7-tool MCP contract surface (Audit R3/R4 + Token Economy D8)."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Compact MCP tool descriptor for schema registration and prompt-tax accounting."""

    name: str
    read_only: bool
    description: str
    params: tuple[str, ...]


TOOLS_V2: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="brain_recall",
        read_only=True,
        description="Federated L0 brief (<=350 tok) with session dedup and adaptive cutoff.",
        params=("query", "project_id", "include_global", "budget", "level", "since", "kinds"),
    ),
    ToolSpec(
        name="brain_context",
        read_only=True,
        description="Anchor-scoped rules, decisions, conflicts, and active file leases.",
        params=("anchor", "project_id", "budget"),
    ),
    ToolSpec(
        name="brain_get",
        read_only=True,
        description="Fetch unclipped detail, evidence turns, or lineage for a URN/ID.",
        params=("urn_or_id", "level"),
    ),
    ToolSpec(
        name="brain_write",
        read_only=False,
        description="Draft insight, teach correction, or promote node across vaults.",
        params=("mode", "text", "detail", "scope", "kind", "target_id", "action", "why"),
    ),
    ToolSpec(
        name="orch_board",
        read_only=True,
        description="Get ready DAG frontier steps, active leases, and stage progress.",
        params=("view", "project_id", "limit", "include_context", "budget"),
    ),
    ToolSpec(
        name="orch_act",
        read_only=False,
        description="Claim, update, release, or propose an orchestration step/plan.",
        params=("action", "step_id", "project_id", "ttl_minutes", "lock_paths", "outcome"),
    ),
    ToolSpec(
        name="sync_ingest",
        read_only=False,
        description="Ingest redacted external tracker items under field-level Source of Truth.",
        params=("provider", "project_id", "items"),
    ),
)

RESOURCES_V2: tuple[str, ...] = ("koku://project/map", "koku://evidence/{urn}")
PROMPTS_V2: tuple[str, ...] = ("teach", "sync_external")
PROMPT_TAX_CAP_TOKENS = 1100


def estimate_prompt_tax_tokens() -> int:
    """Estimate total always-on token tax of the 7 consolidated MCP tool schemas."""
    payload = [
        {"name": t.name, "readOnly": t.read_only, "desc": t.description, "params": t.params}
        for t in TOOLS_V2
    ]
    return math.ceil(len(json.dumps(payload)) / 4)
