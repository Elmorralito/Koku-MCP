"""Embedding encoders (ADR-058).

Model libraries are not imported here (docs/v1/25): the BGE-M3 encoder lives in
``koku.mining.embedder_bge`` and is bound by the engine.

:class:`HashingEmbedder` is the zero-download fallback: signed feature hashing of word unigrams,
word bigrams and character 4-grams, sublinear term frequency, L2-normalised. It is deterministic
across machines and Python versions (it uses BLAKE2b, not ``hash()``), lexical rather than
semantic, and tolerant of inflection and typos through the character n-grams.

Sensitivity handling: texts are encoded in memory; vectors are as sensitive as the text
(docs/v1/12 §1) and are stored only in the encrypted environment file.
"""

from __future__ import annotations

import hashlib
import itertools
import math
from collections import Counter
from collections.abc import Sequence
from typing import Protocol

from koku.memory.text import content_words, fold


class Embedder(Protocol):
    """A local text encoder."""

    @property
    def model_id(self) -> str:
        """Stable id stored with every vector (a change re-embeds)."""

    @property
    def dim(self) -> int:
        """Vector length."""

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        """L2-normalised vectors, one per text."""


class HashingEmbedder:
    """Feature-hashing encoder; see the module docstring."""

    def __init__(self, dim: int = 768) -> None:
        self._dim = dim

    @property
    def model_id(self) -> str:
        """``hash-<dim>-v1``."""
        return f"hash-{self._dim}-v1"

    @property
    def dim(self) -> int:
        """Vector length."""
        return self._dim

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        """Encode each text independently."""
        return [self._one(text) for text in texts]

    def _one(self, text: str) -> list[float]:
        words = content_words(text, min_len=2)
        features: Counter[str] = Counter()
        for word in words:
            features["w:" + word] += 1.0  # type: ignore[assignment]
            padded = f"#{word}#"
            for i in range(max(1, len(padded) - 3)):
                features["c:" + padded[i : i + 4]] += 0.35  # type: ignore[assignment]
        for a, b in itertools.pairwise(words):
            features[f"b:{a}_{b}"] += 0.7  # type: ignore[assignment]
        if not features:
            for i, ch in enumerate(fold(text)[:64]):
                features[f"r:{i}:{ch}"] += 0.1  # type: ignore[assignment]
        vec = [0.0] * self._dim
        for feature, weight in features.items():
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "little") % self._dim
            sign = 1.0 if digest[4] & 1 else -1.0
            vec[index] += sign * (1.0 + math.log(weight)) if weight >= 1 else sign * weight
        return normalize(vec)


def normalize(vec: Sequence[float]) -> list[float]:
    """``vec`` scaled to unit length (zero vectors stay zero)."""
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec] if norm > 0 else list(vec)


def quantize(vec: Sequence[float]) -> list[int]:
    """int8 storage form of a unit vector: ``round(v * 127)`` clipped to [-127, 127]."""
    return [max(-127, min(127, round(x * 127))) for x in vec]
