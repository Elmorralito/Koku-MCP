"""Verbatim quote matching (docs/v1/17 §5 rule 3).

A quote matches when it occurs in the text after NFC normalization and whitespace folding, so a
quote copied across a line wrap still matches. Nothing else is repaired: case, punctuation and
markup must be as written. Shared by the extraction checks and ``ctx_record``.

Sensitivity handling: both arguments are user content. They are compared in memory and never
logged.
"""

from __future__ import annotations

import re
import unicodedata

_SPACE = re.compile(r"\s+")


def fold(text: str) -> str:
    """NFC plus whitespace folding: the comparison form for quotes."""
    return _SPACE.sub(" ", unicodedata.normalize("NFC", text)).strip()


def plain(text: str) -> str:
    """Case, accents and curly apostrophes folded away: the form names and cues are compared in."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _SPACE.sub(" ", stripped.replace("\u2019", "'")).strip()


def quote_occurs(quote: str, text: str) -> bool:
    """True when a non-empty ``quote`` occurs in ``text`` after folding both."""
    needle = fold(quote)
    return bool(needle) and needle in fold(text)
