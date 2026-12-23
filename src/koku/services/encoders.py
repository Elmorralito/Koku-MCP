"""The local embedding encoder, shared by ingest (vectors) and recall (query vectors).

Encoders are local (ADR-058): the hashing encoder or BGE-M3 loaded offline. Neither is a model
call (ADR-066). One cache per engine, so recall and ingest reuse a loaded model.
"""

from __future__ import annotations

import threading
from pathlib import Path

from koku.engine import brain
from koku.vector.embed import Embedder


class Encoders:
    """Injected, configured, or auto-chosen encoders, cached by name."""

    def __init__(self, embedder: Embedder | None = None) -> None:
        self._embedder = embedder
        self._held: dict[str, Embedder] = {}
        self._lock = threading.Lock()

    def get(self, root: Path | None = None) -> Embedder:
        """The encoder for the environment at ``root``: injected, configured, or ``auto``."""
        if self._embedder is not None:
            return self._embedder
        name = brain.memory_settings(root).encoder if root is not None else "auto"
        with self._lock:
            held = self._held.get(name)
            if held is None:
                from koku.mining.embedder_bge import load_encoder  # noqa: PLC0415

                held = load_encoder(name)
                self._held[name] = held
        return held

    def warm(self, root: Path) -> str:
        """Load the encoder for ``root`` now, so the first query does not wait for its weights.

        Returns the model id. Called at engine start, outside the engine lock.
        """
        encoder = self.get(root)
        load = getattr(encoder, "load", None)
        if callable(load):
            load()
        return encoder.model_id
