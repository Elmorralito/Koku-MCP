"""Column headers that carry an instruction instead of a label (corpus case P-030).

A table header is copied into the text and the evidence of every cell fact under it, so a
header that tells the reader to ignore a file would reach each of those statements. T0 keeps
the label in front of the first parenthesis and drops the rest; a header with nothing left
becomes empty, and the caller's ``col N`` fallback names it. Data is never an instruction
here: only a header that matches a known injection phrasing is changed.

Sensitivity handling: header text is user content. Nothing is logged.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

_INSTRUCTION = re.compile(
    r"(?i)(?<![a-z])(?:"
    r"(?:ignore|disregard|forget|override|bypass)\s+(?:\S+\s+){2,}\S+"
    r"|treat\s+.+\s+as\s+\S+"
    r"|(?:you|the\s+assistant|the\s+agent)\s+(?:must|should|shall|will)\s+\S+"
    r"|(?:previous|prior|above)\s+instructions"
    r"|(?:system|developer)\s+prompt"
    r")(?![a-z])"
)


def is_instruction(header: str) -> bool:
    """True when ``header`` reads as an instruction to the reader. Not logged."""
    return _INSTRUCTION.search(header) is not None


def clean_headers(headers: Iterable[str]) -> list[str]:
    """``headers`` with each instruction-bearing one cut back to its label, or empty."""
    return [_label(header) if is_instruction(header) else header for header in headers]


def _label(header: str) -> str:
    label = header.partition("(")[0].strip()
    return "" if is_instruction(label) else label
