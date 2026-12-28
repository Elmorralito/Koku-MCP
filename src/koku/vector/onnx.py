"""Cross-platform optional ONNX semantic backends (FastEmbed + FlashRank).

Both libraries are optional extras so base installs stay lightweight and offline across Linux,
macOS, and Windows. When unavailable or uncached, callers fall back cleanly to the built-in
``hash-768-v1`` encoder and RRF scoring.
"""

from __future__ import annotations

import importlib
import importlib.util
import math
import os
from collections.abc import Sequence
from dataclasses import dataclass

from koku.vector.embed import normalize

DEFAULT_FASTEMBED_MODEL = "BAAI/bge-small-en-v1.5"
DEFAULT_FLASHRANK_MODEL = "ms-marco-MiniLM-L-12-v2"
#: 512-token models (e.g. bge-small-en-v1.5) truncate past ~512 tokens (~1,800-2,000 chars);
#: capping input length avoids wasted CPU tokenization with zero semantic loss.
DEFAULT_MAX_CHARS = 2000
_MODEL_DIMS: dict[str, int] = {
    "BAAI/bge-small-en-v1.5": 384,
    "intfloat/multilingual-e5-small": 384,
    "BAAI/bge-base-en-v1.5": 768,
}


class SemanticBackendUnavailableError(RuntimeError):
    """Raised when an optional ONNX backend is not installed."""


def _import_optional(module_name: str) -> object:
    try:
        return importlib.import_module(module_name)
    except ImportError as exc:
        raise SemanticBackendUnavailableError(f"{module_name} is not installed") from exc


@dataclass(slots=True)
class FastEmbedOnnxEmbedder:
    """Lazy wrapper around ``fastembed.TextEmbedding`` (CPU ONNX, cross-platform)."""

    model_name: str = DEFAULT_FASTEMBED_MODEL
    local_files_only: bool = True
    max_chars: int = DEFAULT_MAX_CHARS
    threads: int | None = None
    _dim: int | None = None
    _model: object | None = None

    @property
    def model_id(self) -> str:
        """Stable identifier stored alongside vectors in ``mem_vectors``."""
        return f"fastembed:{self.model_name}"

    @property
    def dim(self) -> int:
        """Embedding vector dimension (defaults from known models, updated on encode)."""
        if self._dim is not None:
            return self._dim
        return _MODEL_DIMS.get(self.model_name, 384)

    @staticmethod
    def is_available() -> bool:
        """Return True when ``fastembed`` can be imported."""
        return importlib.util.find_spec("fastembed") is not None

    def load(self) -> None:
        """Load the local ONNX model eagerly (safe to call outside vault locks)."""
        self._load()

    def _load(self) -> object:
        if self._model is not None:
            return self._model
        mod = _import_optional("fastembed")
        cls = getattr(mod, "TextEmbedding")  # noqa: B009
        threads = self.threads if self.threads is not None else os.cpu_count()
        try:
            self._model = cls(
                model_name=self.model_name,
                local_files_only=self.local_files_only,
                threads=threads,
            )
        except TypeError:
            self._model = cls(
                model_name=self.model_name,
                local_files_only=self.local_files_only,
            )
        return self._model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Encode ``texts`` into normalized dense float vectors."""
        if not texts:
            return []
        model = self._load()
        embed_fn = getattr(model, "embed")  # noqa: B009
        clipped = [t[: self.max_chars] if self.max_chars > 0 else t for t in texts]
        vectors = embed_fn(clipped)
        out = [normalize([float(x) for x in vec]) for vec in vectors]
        if out:
            self._dim = len(out[0])
        return out

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        """Alias of :meth:`embed` implementing the :class:`koku.vector.embed.Embedder` protocol."""
        return self.embed(texts)


@dataclass(slots=True)
class FlashRankReranker:
    """Lazy wrapper around ``flashrank.Ranker`` (CPU ONNX cross-encoder reranker)."""

    model_name: str = DEFAULT_FLASHRANK_MODEL
    _ranker: object | None = None

    @staticmethod
    def is_available() -> bool:
        """Return True when ``flashrank`` can be imported."""
        return importlib.util.find_spec("flashrank") is not None

    def _load(self) -> object:
        if self._ranker is not None:
            return self._ranker
        mod = _import_optional("flashrank")
        cls = getattr(mod, "Ranker")  # noqa: B009
        self._ranker = cls(model_name=self.model_name)
        return self._ranker

    def rerank(self, query: str, passages: Sequence[tuple[str, str]]) -> dict[str, float]:
        """Return ``{id: probability}`` for ``(id, text)`` pairs scored against ``query``."""
        if not passages:
            return {}
        mod = _import_optional("flashrank")
        req_cls = getattr(mod, "RerankRequest")  # noqa: B009
        ranker = self._load()
        request = req_cls(
            query=query,
            passages=[{"id": pid, "text": text} for pid, text in passages],
        )
        rerank_fn = getattr(ranker, "rerank")  # noqa: B009
        results = rerank_fn(request)
        scores: dict[str, float] = {}
        for item in results:
            pid = str(item["id"])
            raw = float(item["score"])
            scores[pid] = raw if 0.0 <= raw <= 1.0 else 1.0 / (1.0 + math.exp(-raw))
        return scores
