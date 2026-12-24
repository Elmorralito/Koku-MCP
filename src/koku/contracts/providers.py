"""Core provider plugin contracts (M2 / §4.1).

Zero heavy dependencies (stdlib only — AST-enforced in ``tests/test_services.py``). Every
in-process, subprocess, loopback, or remote provider implements one of these Protocols and is
invoked strictly through :class:`koku.services.membrane.ProviderMembrane`.

Sensitivity handling: types carry schemas and redacted payloads only; nothing logs user content.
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
    LOCAL_LOOPBACK = "local_loopback"  # 127.0.0.1 service (local HTTP MCP)
    REMOTE_NETWORK = "remote_network"  # remote API / remote CLI


@dataclass(frozen=True, slots=True)
class ProviderCaps:
    """Static capability descriptor advertised by every plugin."""

    provider_id: str
    kind: str  # synthesis | embedding | rerank | connector | source
    locality: Locality
    max_input_chars: int = 8000
    supports_structured_json: bool = False
    declares_env_vars: tuple[str, ...] = ()  # forwarded env keys (never logged/stored)


@dataclass(frozen=True, slots=True)
class SynthesisRequest:
    """Structured synthesis request passed to a :class:`SynthesisProvider` after redaction."""

    task: str  # 'extract_pointers' | 'decompose_steps' | 'summarize_handoff'
    prompt: str  # ALREADY redacted by ProviderMembrane
    json_schema: Mapping[str, object]
    max_output_tokens: int = 1024
    timeout_s: float = 45.0


@dataclass(frozen=True, slots=True)
class SynthesisResult:
    """Structured synthesis response plus token counts for budget accounting."""

    data: Mapping[str, object]
    tokens_in: int
    tokens_out: int
    model_id: str


@runtime_checkable
class SynthesisProvider(Protocol):
    """Structured synthesis backend (e.g., user-authenticated CLI provider)."""

    def capabilities(self) -> ProviderCaps:
        """Declare provider identity, locality, and limits."""
        ...

    def is_available(self) -> bool:
        """Return True when the underlying provider can execute."""
        ...

    def complete_structured(self, req: SynthesisRequest) -> SynthesisResult:
        """Run a redacted structured synthesis request."""
        ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Dense embedding backend (always local in-process ONNX or hash)."""

    @property
    def model_id(self) -> str:
        """Stable encoder identifier stored in ``mem_vectors``."""
        ...

    @property
    def dim(self) -> int:
        """Embedding vector dimension."""
        ...

    def capabilities(self) -> ProviderCaps:
        """Declare provider identity and locality."""
        ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Encode ``texts`` into normalized dense float vectors."""
        ...


@runtime_checkable
class RerankProvider(Protocol):
    """Cross-encoder reranking backend (local ONNX FlashRank)."""

    @property
    def model_id(self) -> str:
        """Stable reranker identifier."""
        ...

    def capabilities(self) -> ProviderCaps:
        """Declare provider identity and locality."""
        ...

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        """Score ``passages`` against ``query``, returning probabilities in ``[0, 1]``."""
        ...


@dataclass(frozen=True, slots=True)
class ExternalItem:
    """Normalized external work item / thread / document fetched by a connector."""

    external_uid: str  # immutable ID: 'gh_node:I_kwDO...' | 'jira_id:10492'
    display_uri: str  # mutable URI: 'github://owner/repo#42' | 'jira://KEY-12'
    provider: str
    kind: str  # issue | pr | ticket | thread | doc
    title: str
    body: str  # scrubbed by Redactor before persistence
    status: str
    etag: str
    updated_at_iso: str
    metadata: Mapping[str, object]


@runtime_checkable
class ConnectorProvider(Protocol):
    """External read/sync connector backend (Tier 1 MCP / Tier 2 snapshot / Tier 3 CLI)."""

    def capabilities(self) -> ProviderCaps:
        """Declare provider identity, locality, and env-var requirements."""
        ...

    def fetch_item(self, uri: str) -> ExternalItem:
        """Fetch one external object by URI."""
        ...

    def list_updates(
        self, query: Mapping[str, object], since_iso: str | None = None
    ) -> list[ExternalItem]:
        """List updated external objects matching ``query`` since ``since_iso``."""
        ...
