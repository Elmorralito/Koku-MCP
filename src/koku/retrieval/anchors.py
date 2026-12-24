"""Concepts a code anchor names, found from its identifiers (ADR-033).

A function called ``approve_purchase_order`` states the concept *Purchase Order* in its name, in
any language the code is written in. ``modify`` uses that to reach the rules about the concept
before an ``implemented_in`` edge exists (extension group 4). Nothing here reads code bodies
or statement text; it compares identifier words with the names and aliases of the stored
concepts.

Sensitivity handling: paths, identifiers and concept names are compared in memory and are not
logged.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from pathlib import PurePosixPath

from koku.model.records import Concept

#: A concept term shorter than this (folded characters) never matches by name.
_MIN_TERM = 3
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_WORDS = re.compile(r"[^\W_]+", re.UNICODE)


def identifier_words(name: str) -> list[str]:
    """The folded words of an identifier: ``approvePurchaseOrders`` is approve, purchase, order."""
    words: list[str] = []
    for chunk in _WORDS.findall(name):
        for part in _CAMEL.split(chunk):
            folded = _fold(part)
            if folded:
                words.append(_stem(folded))
    return words


def anchor_concepts(
    concepts: Sequence[Concept], path: str, symbol: str, *, members: Sequence[str] = ()
) -> list[Concept]:
    """Concepts whose name or alias occurs as consecutive words in the anchor's identifiers.

    The words come from the file name and from each ``.``-separated part of ``symbol``; for an
    anchor on a whole file, ``members`` are the names of the symbols the file defines (ADR-046). A
    concept whose matched words are inside a longer matched concept's words is dropped, so
    *Purchase Order* wins over *Order*. Root concepts never match. Longest match first.
    """
    sources = [identifier_words(PurePosixPath(path).stem)]
    sources += [identifier_words(part) for part in symbol.split(".") if part]
    sources += [identifier_words(name) for name in members]
    found: list[tuple[Concept, tuple[str, ...]]] = []
    for concept in concepts:
        if concept.is_root:
            continue
        best = _best_match(concept, sources)
        if best:
            found.append((concept, best))
    kept = [
        (concept, words)
        for concept, words in found
        if not any(len(other) > len(words) and _within(words, other) for _c, other in found)
    ]
    kept.sort(key=lambda item: (-len(item[1]), item[0].name.casefold(), item[0].id))
    return [concept for concept, _words in kept]


def _best_match(concept: Concept, sources: Sequence[Sequence[str]]) -> tuple[str, ...]:
    best: tuple[str, ...] = ()
    terms = [concept.name, *(alias for aliases in concept.aliases.values() for alias in aliases)]
    for term in terms:
        if len(_fold(term)) < _MIN_TERM:
            continue
        words = tuple(identifier_words(term))
        if len(words) > len(best) and any(_within(words, source) for source in sources):
            best = words
    return best


def _within(words: Sequence[str], source: Sequence[str]) -> bool:
    size = len(words)
    return size > 0 and any(
        tuple(source[start : start + size]) == tuple(words)
        for start in range(len(source) - size + 1)
    )


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()


def _stem(word: str) -> str:
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word
