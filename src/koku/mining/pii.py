"""Raise an asset's label when it holds personal data (docs/v1/12, ADR-044).

An environment has one label from setup. A file in it can hold more than the label says: a
contact list, an identity document number, a payment card. Presidio finds those spans, and the
asset is then stored as ``personal`` so remote models never read it (ADR-020) and the "more
sensitive side" rules of docs/v1/03 §6 apply to its edges. A label is only ever raised.

Presidio is an optional dependency (``pip install koku[presidio]``) and needs a spaCy model for
the language. Without either, labels stay as setup assigned them. The rule is conservative on
purpose: a name alone does not make a file personal (a business document is full of them); an
identifier does, and so do many contact details.

Sensitivity handling: text is read in memory and scanned; only entity type names and counts are
kept, never the matched text. Nothing is logged.
"""

from __future__ import annotations

import importlib
import importlib.util
import threading
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any, cast

from koku.model.enums import Sensitivity

#: One of these is enough: it identifies a person or pays for something.
IDENTIFIERS = frozenset(
    {
        "CREDIT_CARD",
        "IBAN_CODE",
        "US_SSN",
        "US_PASSPORT",
        "US_ITIN",
        "US_DRIVER_LICENSE",
        "ES_NIF",
        "ES_NIE",
        "UK_NHS",
        "UK_NINO",
        "MEDICAL_LICENSE",
        "CRYPTO",
    }
)
#: Contact details: a file with this many is a contact list, not a person mentioned once.
CONTACTS = frozenset({"EMAIL_ADDRESS", "PHONE_NUMBER"})
CONTACT_THRESHOLD = 3
_MIN_SCORE = 0.6
_MAX_CHARS = 200_000

#: Returns the entity type of every span found in ``text`` for ``language``.
Scanner = Callable[[str, str], list[str]]
_scanner: Scanner | None = None
_engine: object | None = None
#: Guards building ``_engine``, so a preload and a scan never build two analyzers.
_engine_lock = threading.Lock()


def pii_available() -> bool:
    """Whether a scanner is set or Presidio is installed."""
    return _scanner is not None or importlib.util.find_spec("presidio_analyzer") is not None


def preload() -> bool:
    """Build the Presidio analyzer now, so the first scan does not (docs/v2/08 §0).

    Building it imports spaCy, transformers and torch: seconds, once per process. The engine
    calls this outside its lock; otherwise the first file it mines pays that cost while every
    request waits. Safe from any thread and idempotent. True when a scanner is ready; False when
    none is installed or the analyzer cannot be built (the next scan retries, as before).
    """
    if _scanner is not None or _engine is not None:
        return True
    if not pii_available():
        return False
    try:
        _analyzer()
    except Exception:
        return False
    return True


def entity_counts(text: str, locale: str = "en-US") -> Mapping[str, int]:
    """Entity types found in ``text`` and how many of each; empty when nothing can scan."""
    if not text.strip():
        return {}
    language = (locale or "en").replace("_", "-").split("-")[0].casefold() or "en"
    try:
        found = (_scanner or _presidio)(text[:_MAX_CHARS], language)
    except Exception:
        return {}
    return Counter(found)


def is_personal(counts: Mapping[str, int]) -> bool:
    """Whether the entity counts make a file personal data."""
    if any(counts.get(name, 0) for name in IDENTIFIERS):
        return True
    return sum(counts.get(name, 0) for name in CONTACTS) >= CONTACT_THRESHOLD


def raise_label(text: str, current: Sensitivity, locale: str = "en-US") -> Sensitivity:
    """``current``, or ``personal`` when ``text`` holds personal data and ``current`` is lower."""
    if current.rank >= Sensitivity.PERSONAL.rank or not pii_available():
        return current
    return Sensitivity.PERSONAL if is_personal(entity_counts(text, locale)) else current


def _presidio(text: str, language: str) -> list[str]:
    results = cast("Any", _analyzer()).analyze(text=text, language=language)
    return [str(item.entity_type) for item in results if item.score >= _MIN_SCORE]


def _analyzer() -> object:
    """The process's one analyzer, built on first use."""
    global _engine  # noqa: PLW0603
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                _engine = _build_analyzer()
    return _engine


def _build_analyzer() -> object:
    module = importlib.import_module("presidio_analyzer")
    return cast("object", module.AnalyzerEngine())
