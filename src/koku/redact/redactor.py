"""Redact a text span before it is stored (ADR-056, docs/v2/06-security-and-privacy.md §3.2).

``redact(text)`` returns the redacted text, the number of matches per kind and whether personal
data was found (which raises the turn's label to ``personal``, ADR-044). When Presidio is
installed and enabled, its entity spans are redacted too, through ``koku.mining.pii``'s scanner
hook so this module imports no NLP library.

Sensitivity handling: the input is user content. It is processed in memory; the matched values
are discarded and never logged. Only counts per kind leave this module.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from koku.redact.patterns import (
    CREDENTIALS,
    HOME_PATH,
    PERSONAL,
    WINDOWS_HOME,
    Pattern,
    luhn_ok,
    phone_ok,
    secret_key_ok,
)

MAX_CHARS = 8000
_CUT = " [CUT]"
#: Text past ``max_chars`` is dropped anyway; patterns see this much more so a secret that
#: straddles the cut is still matched whole, and no pattern ever scans an unbounded input.
_MARGIN = 1024

#: Returns ``(start, end, kind)`` spans of personal data, e.g. from Presidio. Optional.
SpanFinder = Callable[[str], Iterable[tuple[int, int, str]]]


@dataclass(frozen=True, slots=True)
class Redacted:
    """Redacted text plus what was removed, by kind (never the removed values)."""

    text: str
    counts: Mapping[str, int] = field(default_factory=dict)
    personal: bool = False
    credential: bool = False
    cut: bool = False

    @property
    def total(self) -> int:
        """Number of spans replaced."""
        return sum(self.counts.values())


class Redactor:
    """Applies the credential, personal-data and home-path rules, in that order."""

    def __init__(
        self,
        *,
        extra: SpanFinder | None = None,
        max_chars: int = MAX_CHARS,
        home_names: Iterable[str] = (),
    ) -> None:
        self._extra = extra
        self._max = max_chars
        self._home_names = tuple(name for name in home_names if len(name) >= 3)

    def redact(self, text: str) -> Redacted:
        """Return ``text`` with every match replaced by ``[REDACTED:<kind>]``."""
        counts: Counter[str] = Counter()
        out = text[: self._max + _MARGIN]
        credential = False
        for pattern in CREDENTIALS:
            out, found = _apply(out, pattern)
            if found:
                credential = True
                counts[pattern.kind] += found
        personal = False
        for pattern in PERSONAL:
            out, found = _apply(out, pattern)
            if found:
                personal = True
                counts[pattern.kind] += found
        if self._extra is not None:
            out, extra_counts = _apply_spans(out, self._extra)
            if extra_counts:
                personal = True
                counts.update(extra_counts)
        out, homes = _homes(out, self._home_names)
        if homes:
            counts["home_path"] += homes
        cut = len(out) > self._max or len(text) > self._max + _MARGIN
        if len(out) > self._max:
            out = out[: self._max] + _CUT
        return Redacted(out, dict(counts), personal, credential, cut)


def redact(text: str) -> Redacted:
    """Redact with the default rules (no Presidio)."""
    return _DEFAULT.redact(text)


def _apply(text: str, pattern: Pattern) -> tuple[str, int]:
    if pattern.check == "secret_key":
        return _apply_assigned(text, pattern)
    found = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal found
        whole = match.group(0)
        target = match.group(pattern.group)
        if target is None or "[REDACTED:" in whole:
            return whole
        if pattern.check == "luhn":
            digits = "".join(ch for ch in target if ch.isdigit())
            if not (13 <= len(digits) <= 19 and luhn_ok(digits)):
                return whole
        if pattern.check == "phone" and not phone_ok(target):
            return whole
        found += 1
        tag = f"[REDACTED:{pattern.kind}]"
        if pattern.group == 0:
            return tag
        start = match.start(pattern.group) - match.start(0)
        end = match.end(pattern.group) - match.start(0)
        return whole[:start] + tag + whole[end:]

    return pattern.regex.sub(replace, text), found


def _apply_assigned(text: str, pattern: Pattern) -> tuple[str, int]:
    """``key = value`` matches whose key names a secret; values never overlap or nest."""
    spans: list[tuple[int, int]] = []
    last = -1
    for match in pattern.regex.finditer(text):
        value = match.group("val")
        if value is None or "[REDACTED:" in value or match.start("val") < last:
            continue
        if not secret_key_ok(match.group("key"), value):
            continue
        spans.append((match.start("val"), match.end("val")))
        last = match.end("val")
    if not spans:
        return text, 0
    tag = f"[REDACTED:{pattern.kind}]"
    parts: list[str] = []
    cursor = 0
    for start, end in spans:
        parts.extend((text[cursor:start], tag))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts), len(spans)


def _apply_spans(text: str, finder: SpanFinder) -> tuple[str, Counter[str]]:
    counts: Counter[str] = Counter()
    try:
        spans = sorted(set(finder(text)), key=lambda span: span[0], reverse=True)
    except Exception:  # a failing optional scanner labels nothing, like ADR-044
        return text, counts
    last = len(text) + 1
    for start, end, kind in spans:
        if start < 0 or end > len(text) or start >= end or end > last:
            continue
        if "[REDACTED:" in text[start:end]:
            continue
        name = kind.lower()
        text = text[:start] + f"[REDACTED:{name}]" + text[end:]
        counts[name] += 1
        last = start
    return text, counts


def _homes(text: str, names: tuple[str, ...]) -> tuple[str, int]:
    text, count = HOME_PATH.subn("~", text)
    text, windows = WINDOWS_HOME.subn("~", text)
    count += windows
    for name in names:
        if name in text:
            count += text.count(name)
            text = text.replace(name, "[REDACTED:user_name]")
    return text, count


def for_home(home: Path | None = None) -> Redactor:
    """The redactor that runs before anything is stored (ADR-056; docs/v2/08 §5).

    The one place the stored-text redactor is built. ``home`` is the folder whose name is
    redacted from stored text (default: this user's home); a name under three characters is
    left alone, so a short one does not blank out ordinary words.
    """
    return Redactor(home_names=((home if home is not None else Path.home()).name,))


_DEFAULT = Redactor()
