"""Interactive local authorization checks and R2-04 non-interactive confirmation guard.

Stage 1 uses zero Authentication (local-only single user) and explicit Authorization grants
shareable across local AI agents (``agent`` or ``trust_group`` subject).
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

ScopeKind = Literal["global_brain", "workspace", "project", "connector"]
Capability = Literal["read", "draft", "orch_write", "teach_promote", "connector_sync"]
GrantedBy = Literal["ui", "tty", "elicitation"]


class ConfirmationRequiredError(PermissionError):
    """Raised when a destructive or grant-elevating action lacks interactive user confirmation."""


def require_interactive_confirmation(
    *,
    is_tty: bool,
    yes_flag: bool,
    caller_is_agent: bool,
) -> None:
    """R2-04 guard: forbid silent ``--yes`` bypass from non-interactive or agent contexts."""
    if caller_is_agent:
        raise ConfirmationRequiredError("agents may not self-approve privileged actions")
    if yes_flag and not is_tty:
        raise ConfirmationRequiredError("--yes requires an interactive TTY confirmation")
    if not is_tty:
        raise ConfirmationRequiredError("interactive TTY required for this action")


def new_agent_token() -> tuple[str, str]:
    """Generate a per-agent bearer token and its SHA-256 hex digest (store only the digest)."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_token(raw)


def hash_token(token: str) -> str:
    """Return the SHA-256 hex digest of a bearer token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class Grant:
    """One local capability grant."""

    grant_id: str
    subject_kind: Literal["agent", "trust_group"]
    subject_id: str
    scope_kind: ScopeKind
    scope_id: str
    capability: Capability
    granted_by: GrantedBy
    granted_at: datetime
    expires_at: datetime | None = None
    revoked_at: datetime | None = None

    def is_active(self, now: datetime | None = None) -> bool:
        """Whether this grant is currently active (not revoked and not expired)."""
        ts = datetime.now(tz=UTC) if now is None else now
        if self.revoked_at is not None:
            return False
        return self.expires_at is None or self.expires_at > ts
