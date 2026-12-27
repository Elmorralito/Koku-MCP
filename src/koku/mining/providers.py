"""Pick the model that answers extraction and pointer calls (ADR-015, ADR-032, ADR-064).

koku runs no model itself. ``claude`` drives the Claude Code CLI, ``cursor`` the Cursor CLI
and ``copilot`` the GitHub Copilot CLI (plus ``gemini``), using whatever account and models the
user already has.
All four are remote: they refuse unless the caller turned remote calls on, and refuse a sensitivity
label the environment has not allowed (ADR-020). The model identity goes into every statement's
provenance and into the cache key.

Sensitivity handling: nothing here sees section text; it returns a function that does.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from koku.mining.cli_provider import (
    ClaudeCliClient,
    CopilotCliClient,
    CursorCliClient,
    GeminiCliClient,
)
from koku.mining.errors import MiningError
from koku.mining.remote_gate import AuditLog, authorize_remote
from koku.model.enums import Sensitivity

#: Built-in CLI model providers (ADR-073): each one is a vendor CLI run with the user's account.
PROVIDERS = ("claude", "cursor", "copilot", "gemini")
#: ``(system, user, schema) -> raw model output``.
ChatFn = Callable[[str, str, Mapping[str, object]], str]


@dataclass(frozen=True, slots=True)
class Provider:
    """A bound model: ``chat`` and the identity recorded in provenance."""

    chat: ChatFn
    model_digest: str
    remote: bool


def make_provider(
    name: str,
    model: str,
    *,
    sensitivity: Sensitivity,
    remote_enabled: bool = False,
    audit_path: Path | None = None,
) -> Provider:
    """Bind ``model`` on provider ``name``.

    Raises ``CTX-MIN-041`` for an unknown provider or empty model and ``CTX-MIN-040`` when the
    model cannot be reached or pinned. A remote provider's gate runs inside each call.
    """
    if name not in PROVIDERS or not model.strip():
        raise MiningError("CTX-MIN-041", "unknown provider or empty model")
    audit = AuditLog(audit_path)
    authorize_remote(sensitivity, remote_enabled=remote_enabled, audit=audit)
    if name == "claude":
        claude = ClaudeCliClient()
        pin = claude.pin(model)

        def remote_claude(system: str, user: str, schema: Mapping[str, object]) -> str:
            return claude.chat(
                pin,
                system,
                user,
                schema,
                sensitivity=sensitivity,
                remote_enabled=remote_enabled,
                audit=audit,
            )

        return Provider(remote_claude, f"claude:{pin.name}@{pin.cli_version}", remote=True)
    if name == "copilot":
        copilot = CopilotCliClient()
        copilot_pin = copilot.pin(model)

        def remote_copilot(system: str, user: str, schema: Mapping[str, object]) -> str:
            return copilot.chat(
                copilot_pin,
                system,
                user,
                schema,
                sensitivity=sensitivity,
                remote_enabled=remote_enabled,
                audit=audit,
            )

        return Provider(
            remote_copilot, f"copilot:{copilot_pin.name}@{copilot_pin.cli_version}", remote=True
        )
    if name == "gemini":
        gemini = GeminiCliClient()
        gemini_pin = gemini.pin(model)

        def remote_gemini(system: str, user: str, schema: Mapping[str, object]) -> str:
            return gemini.chat(
                gemini_pin,
                system,
                user,
                schema,
                sensitivity=sensitivity,
                remote_enabled=remote_enabled,
                audit=audit,
            )

        return Provider(
            remote_gemini, f"gemini:{gemini_pin.name}@{gemini_pin.cli_version}", remote=True
        )
    cursor = CursorCliClient(api_key=os.environ.get("CURSOR_API_KEY"))
    cursor_pin = cursor.pin(model)

    def remote_cursor(system: str, user: str, schema: Mapping[str, object]) -> str:
        return cursor.chat(
            cursor_pin,
            system,
            user,
            schema,
            sensitivity=sensitivity,
            remote_enabled=remote_enabled,
            audit=audit,
        )

    return Provider(
        remote_cursor, f"cursor:{cursor_pin.name}@{cursor_pin.cli_version}", remote=True
    )
