"""Stable identifiers (``docs/v1/03-data-model.md`` §2, §3, §11).

* Asset ids derive from URI identity so they survive content changes.
* Statement ids are random and never a hash: edges must survive edits (§3), so identity
  resolution (§11) updates an existing statement in place instead of minting a new id.
* Concept ids derive from the canonical name; aliases map onto them.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import unicodedata

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SLUG_STRIP = re.compile(r"[^a-z0-9]+")


def looks_like_hash(value: str) -> bool:
    """True when ``value`` is a bare SHA-256 hex digest; such values are rejected as ids."""
    return bool(_HEX64.match(value))


def asset_id(uri: str) -> str:
    """Stable id for an asset from its canonical URI (``A-`` + 16 hex of SHA-256)."""
    digest = hashlib.sha256(uri.strip().encode("utf-8")).hexdigest()
    return f"A-{digest[:16]}"


def new_statement_id() -> str:
    """Fresh statement id (``S-`` + 12 base32 characters); never derived from content."""
    raw = secrets.token_bytes(8)
    # Crockford-ish base32 without padding, lowercase for stable sorting.
    alphabet = "0123456789abcdefghjkmnpqrstvwxyz"
    n = int.from_bytes(raw, "big")
    out = []
    for _ in range(12):
        out.append(alphabet[n & 31])
        n >>= 5
    return "S-" + "".join(reversed(out))


def concept_id(name: str) -> str:
    """Deterministic concept id from the canonical name (``C-`` + ASCII slug).

    Accent-folded so ``aprobación`` and ``aprobacion`` share a hub; senses (ext. 3) are a
    separate field, not part of the id.
    """
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = _SLUG_STRIP.sub("-", folded.lower()).strip("-")
    if not slug:
        msg = "concept name must contain at least one alphanumeric character"
        raise ValueError(msg)
    return f"C-{slug}"


def sense_id(parent: str, label: str) -> str:
    """Id of one meaning of the concept ``parent``: ``<parent>~<label slug>`` (ADR-049)."""
    folded = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode("ascii")
    slug = _SLUG_STRIP.sub("-", folded.lower()).strip("-")
    if not slug:
        msg = "a sense label must contain at least one alphanumeric character"
        raise ValueError(msg)
    return f"{parent}~{slug}"


def sense_label(identifier: str) -> str:
    """The words of a sense id, for a form: ``C-run~a-race`` gives ``a race``."""
    return identifier.partition("~")[2].replace("-", " ")
