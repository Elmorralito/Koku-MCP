"""Core capability contracts for pluggable Koku providers (ADR-073).

Zero heavy dependencies: standard library only. Security enforcement lives outside plugins
inside :mod:`koku.security.membrane`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable


class Locality(StrEnum):
    """Where user data travels when a plugin executes."""

    LOCAL_IN_PROCESS = "local_in_process"  # ONNX / pure Python in daemon RAM
    LOCAL_SUBPROCESS = "local_subprocess"  # local CLI / stdio MCP (no cloud model)
    LOCAL_LOOPBACK = "local_loopback"  # 127.0.0.1 service (e.g. Ollama, local HTTP MCP)
    REMOTE_NETWORK = "remote_network"  # cloud LLM / remote API / remote CLI


@dataclass(frozen=True, slots=True)
class ProviderCaps:
    """Declared capabilities and locality boundary of one registered provider."""

    provider_id: str
    locality: Locality
    supports_structured_output: bool = False
    supports_streaming: bool = False
    max_input_tokens: int = 8192


@runtime_checkable
class SynthesisProvider(Protocol):
    """Optional structured extraction, decomposition, or summarization (never on read path)."""

    caps: ProviderCaps

    def synthesize(self, prompt: str, *, max_tokens: int = 512) -> str:
        """Generate text from ``prompt`` within ``max_tokens``."""


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Local vector encoder for semantic recall."""

    caps: ProviderCaps

    @property
    def model_id(self) -> str:
        """Stable identifier stored alongside vectors in ``mem_vectors``."""

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Encode ``texts`` into normalized float vectors."""


@runtime_checkable
class RerankProvider(Protocol):
    """Local cross-encoder reranker."""

    caps: ProviderCaps

    def rerank(self, query: str, passages: Sequence[tuple[str, str]]) -> dict[str, float]:
        """Return ``{id: probability}`` for ``(id, text)`` pairs scored against ``query``."""


@runtime_checkable
class ConnectorProvider(Protocol):
    """External work/knowledge tracker adapter across Tiers 1-3."""

    caps: ProviderCaps

    def fetch_updates(self, *, since_cursor: str = "") -> Sequence[Mapping[str, object]]:
        """Fetch redacted external item updates newer than ``since_cursor``."""
