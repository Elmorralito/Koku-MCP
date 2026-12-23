"""Deterministic text helpers: tokens, content words, sentences.

Shared by consolidation, pointers, recall and the eval. No model, no NLP library.
"""

from __future__ import annotations

import re
import unicodedata

_WORD = re.compile(r"[a-z0-9][a-z0-9_\-\.]*[a-z0-9]|[a-z0-9]")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_CODE_BLOCK = re.compile(r"```.*?(```|\Z)", re.DOTALL)

STOPWORDS = frozenset(
    [
        "a",
        "about",
        "above",
        "after",
        "again",
        "against",
        "all",
        "also",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "being",
        "below",
        "between",
        "both",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "doing",
        "done",
        "don't",
        "down",
        "during",
        "each",
        "else",
        "few",
        "for",
        "from",
        "further",
        "get",
        "got",
        "had",
        "has",
        "have",
        "having",
        "he",
        "her",
        "here",
        "hers",
        "him",
        "his",
        "how",
        "i",
        "i'm",
        "if",
        "in",
        "into",
        "is",
        "it",
        "it's",
        "its",
        "itself",
        "just",
        "let",
        "let's",
        "like",
        "make",
        "me",
        "more",
        "most",
        "my",
        "myself",
        "need",
        "no",
        "nor",
        "not",
        "now",
        "of",
        "off",
        "ok",
        "okay",
        "on",
        "once",
        "only",
        "or",
        "other",
        "our",
        "ours",
        "out",
        "over",
        "own",
        "please",
        "same",
        "she",
        "should",
        "so",
        "some",
        "such",
        "sure",
        "than",
        "that",
        "that's",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "too",
        "under",
        "until",
        "up",
        "use",
        "used",
        "using",
        "very",
        "want",
        "was",
        "we",
        "we'll",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "would",
        "yes",
        "you",
        "your",
        "yours",
        "also",
        "thing",
        "things",
        "one",
        "two",
        "way",
        "still",
        "really",
        "yeah",
        "hmm",
        "right",
        "el",
        "la",
        "los",
        "las",
        "un",
        "una",
        "unos",
        "unas",
        "de",
        "del",
        "y",
        "o",
        "que",
        "en",
        "por",
        "para",
        "con",
        "sin",
        "es",
        "son",
        "ser",
        "esta",
        "este",
        "esto",
        "eso",
        "esa",
        "ese",
        "al",
        "lo",
        "le",
        "les",
        "se",
        "su",
        "sus",
        "mi",
        "mis",
        "tu",
        "tus",
        "yo",
        "pero",
        "como",
        "mas",
        "muy",
        "ya",
        "si",
        "no",
    ]
)


def fold(text: str) -> str:
    """Lowercase and strip accents."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def tokens(text: str) -> list[str]:
    """Folded word tokens (dots and dashes kept inside words: ``uv.lock``, ``ctx-search``)."""
    return _WORD.findall(fold(text))


def content_words(text: str, *, min_len: int = 3) -> list[str]:
    """Tokens that are not stopwords, redaction tags or pure numbers."""
    out: list[str] = []
    for token in tokens(text):
        if len(token) < min_len or token in STOPWORDS or token.isdigit():
            continue
        if token.startswith("redacted"):
            continue
        out.append(token)
    return out


def sentences(text: str) -> list[str]:
    """Sentences of ``text`` outside fenced code blocks, stripped, without empty ones."""
    prose = _CODE_BLOCK.sub(" ", text)
    return [part.strip(" -*>\t") for part in _SENTENCE.split(prose) if part.strip(" -*>\t")]


def clip(text: str, limit: int) -> str:
    """``text`` on one line, cut at a word boundary to at most ``limit`` characters."""
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    cut = flat[: limit - 1].rsplit(" ", 1)[0]
    return cut + "…"


def estimate_tokens(text: str) -> int:
    """v1 token heuristic: characters / 3.5 (docs/v1/04 §15)."""
    return max(1, int(len(text) / 3.5 + 0.999))
