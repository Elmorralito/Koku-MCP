"""Cross-platform optional ONNX semantic backends (FastEmbed + FlashRank).

Both libraries are optional extras so base installs stay lightweight and offline across Linux,
macOS, and Windows. When unavailable or uncached, callers fall back cleanly to the built-in
``hash-768-v1`` encoder and RRF scoring.
"""

from __future__ import annotations

import importlib
import importlib.util
import math
from collections.abc import Sequence
from dataclasses import dataclass

DEFAULT_FASTEMBED_MODEL = "BAAI/bge-small-en-v1.5"
DEFAULT_FLASHRANK_MODEL = "ms-marco-MiniLM-L-12-v2"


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
    _model: object | None = None

    @property
    def model_id(self) -> str:
        """Stable identifier stored alongside vectors in ``mem_vectors``."""
        return f"fastembed:{self.model_name}"

    @staticmethod
    def is_available() -> bool:
        """Return True when ``fastembed`` can be imported."""
        return importlib.util.find_spec("fastembed") is not None

    def _load(self) -> object:
        if self._model is not None:
            return self._model
        mod = _import_optional("fastembed")
        cls = getattr(mod, "TextEmbedding")  # noqa: B009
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
        vectors = embed_fn(list(texts))
        return [[float(x) for x in vec] for vec in vectors]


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
