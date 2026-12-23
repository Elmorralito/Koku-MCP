"""BGE-M3 dense encoder through sentence-transformers (ADR-058).

It lives in ``mining/`` because it imports an ML library (docs/v1/25).

The weights are never downloaded here: ``HF_HUB_OFFLINE`` is forced on and the model is loaded
only when it is already in the local Hugging Face cache. Without the ``mining`` extra or the
weights, :func:`load_encoder` returns the hashing encoder instead.

Sensitivity handling: texts are encoded in memory on this machine; nothing leaves it.
"""

from __future__ import annotations

import importlib.util
import os
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from koku.vector.embed import Embedder, HashingEmbedder, normalize

MODEL = "BAAI/bge-m3"


def weights_cached(model: str = MODEL) -> bool:
    """Whether the model's files are in the local Hugging Face cache (no network)."""
    home = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface"))
    folder = home / "hub" / ("models--" + model.replace("/", "--")) / "snapshots"
    if not folder.is_dir():
        return False
    return any(
        (snap / name).exists()
        for snap in folder.iterdir()
        for name in ("pytorch_model.bin", "model.safetensors")
    )


def bge_available() -> bool:
    """sentence-transformers is installed and the BGE-M3 weights are cached."""
    return importlib.util.find_spec("sentence_transformers") is not None and weights_cached()


class BgeM3Embedder:
    """BGE-M3 dense vectors (1024-d), normalised; loaded lazily on first use."""

    def __init__(self, device: str | None = None, max_length: int = 512) -> None:
        self._model: Any = None
        self._lock = threading.Lock()
        self._device = device
        self._max_length = max_length

    @property
    def model_id(self) -> str:
        """``bge-m3-v1``."""
        return "bge-m3-v1"

    @property
    def dim(self) -> int:
        """1024."""
        return 1024

    def load(self) -> None:
        """Load the cached weights once; raises when they are not cached.

        Thread-safe: the engine warms the encoder at start while a first query may
        already be waiting for it, and the weights must be loaded only once (about 2 GB).
        """
        if self._model is not None:
            return
        with self._lock:
            if self._model is None:  # another thread may have loaded it while this one waited
                os.environ["HF_HUB_OFFLINE"] = "1"
                os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
                from sentence_transformers import SentenceTransformer  # noqa: PLC0415

                model = SentenceTransformer(MODEL, device=self._device)
                model.max_seq_length = self._max_length
                self._model = model

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        """Encode ``texts`` (batched by the library)."""
        self.load()
        vectors = self._model.encode(
            list(texts), batch_size=16, normalize_embeddings=True, show_progress_bar=False
        )
        return [normalize([float(x) for x in vec]) for vec in vectors]


def load_encoder(name: str = "auto") -> Embedder:
    """``hash``, ``bge-m3``, or ``auto`` (BGE-M3 when available, else hashing)."""
    if (name == "bge-m3" or (name == "auto" and bge_available())) and bge_available():
        return BgeM3Embedder()
    return HashingEmbedder()
