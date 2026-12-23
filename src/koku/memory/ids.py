"""Deterministic ids for memory nodes (docs/v2/03-data-model.md §1).

Ids derive from source identity (source, session, message key), never from content, so a
re-read rewrites the same rows and a redaction-rule change does not mint new nodes.
"""

from __future__ import annotations

import hashlib

PREFIXES = ("SE-", "TU-", "EP-", "PT-", "PF-")


def _h(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:16]


def session_id(source: str, external_id: str) -> str:
    """``SE-`` id of a source conversation."""
    return "SE-" + _h(source, external_id)


def turn_id(source: str, external_id: str, key: str) -> str:
    """``TU-`` id of one message of a session."""
    return "TU-" + _h(source, external_id, key)


def episode_id(session: str, first_seq: int) -> str:
    """``EP-`` id: a session and the sequence number its episode starts at."""
    return "EP-" + _h(session, str(first_seq))


def pointer_id(kind: str, key_hash: str, first_evidence: str) -> str:
    """``PT-`` (or ``PF-`` for preferences) id from the pointer's key and first evidence."""
    prefix = "PF-" if kind == "preference" else "PT-"
    return prefix + _h(kind, key_hash, first_evidence)


def is_memory_id(value: str) -> bool:
    """Whether ``value`` names a memory node."""
    return value.startswith(PREFIXES)
