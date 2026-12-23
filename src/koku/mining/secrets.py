"""Credential-shaped text is counted and dropped. The text itself is never logged."""

from __future__ import annotations

import re

from koku.security import policy

_SECRET = re.compile(
    r"(?i)(?<![a-z0-9])(?:[a-z0-9]+[_.-])*"
    r"(?:api[_-]?key|token|password|passwd|secret|credential)s?"
    r"(?:[_.-][a-z0-9]+)*\s*[:=]\s*\S+"
)


_REFUSED = policy.Decision(allowed=False, code="credential_shaped")


def looks_like_secret(text: str) -> bool:
    """True when ``text`` looks like a credential assignment.

    ``text`` is user content. This function does not log it or retain it.
    """
    found = _SECRET.search(text) is not None
    # The store gate (ADR-072 D1): every caller of this check decides whether text is kept.
    policy.count(policy.Gate.STORE, _REFUSED if found else policy.ALLOWED)
    return found
