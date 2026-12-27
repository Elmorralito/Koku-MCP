"""The local embedding encoder and optional cross-encoder reranker (M1 / D5).

Encoders and rerankers are strictly local (ADR-058): FastEmbed ONNX / FlashRank ONNX loaded
offline, BGE-M3 when cached, or the zero-dependency hashing encoder. None is a generative
model call (ADR-066). One cache per engine, so recall and ingest reuse loaded weights.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from koku.vector.embed import Embedder, HashingEmbedder
from koku.vector.onnx import FastEmbedOnnxEmbedder, FlashRankReranker


class Reranker(Protocol):
    """Minimal reranker interface (implemented by :class:`FlashRankReranker` and test fakes)."""

    def rerank(self, query: str, passages: Sequence[tuple[str, str]]) -> dict[str, float]:
        """Score ``(id, text)`` passages against ``query`` and return ``{id: probability}``."""
        ...


class Encoders:
    """Injected, configured, or auto-chosen local encoders and rerankers, cached by name."""

    def __init__(
        self,
        embedder: Embedder | None = None,
        *,
        reranker: Reranker | None = None,
    ) -> None:
        self._embedder = embedder
        self._reranker = reranker
        self._reranker_loaded = reranker is not None
        self._held: dict[str, Embedder] = {}
        self._lock = threading.Lock()

    def get(self, root: Path | None = None) -> Embedder:
        """The encoder for the environment at ``root``: injected, configured, or ``auto``."""
        if self._embedder is not None:
            return self._embedder
        from koku.engine import brain  # noqa: PLC0415

        name = brain.memory_settings(root).encoder if root is not None else "auto"
        with self._lock:
            held = self._held.get(name)
            if held is None:
                held = _resolve_encoder(name)
                self._held[name] = held
        return held

    def reranker(self) -> Reranker | None:
        """Return the configured or available local FlashRank reranker, else ``None``."""
        if self._reranker_loaded:
            return self._reranker
        with self._lock:
            if not self._reranker_loaded:
                self._reranker = FlashRankReranker() if FlashRankReranker.is_available() else None
                self._reranker_loaded = True
        return self._reranker

    def warm(self, root: Path) -> str:
        """Load the encoder for ``root`` now, so the first query does not wait for its weights.

        Returns the model id. Called at engine start, outside the engine lock.
        """
        encoder = self.get(root)
        load = getattr(encoder, "load", None)
        if callable(load):
            load()
        return encoder.model_id


def _resolve_encoder(name: str) -> Embedder:
    """Resolve ``hash``, ``fastembed``/``onnx``, ``bge-m3``, or ``auto`` without network calls."""
    if name == "hash":
        return HashingEmbedder()
    if name in ("fastembed", "onnx") and FastEmbedOnnxEmbedder.is_available():
        return FastEmbedOnnxEmbedder()
    if name == "auto" and FastEmbedOnnxEmbedder.is_available():
        return FastEmbedOnnxEmbedder()
    from koku.mining.embedder_bge import load_encoder  # noqa: PLC0415

    return load_encoder(name)
