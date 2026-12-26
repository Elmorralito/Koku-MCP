"""The engine's typed surface: the IPC method table and the event shape (ADR-068).

Transports (the shim, the CLI, the socket server) and services share this package. It imports
only the standard library, ``koku.model`` and ``koku.engine.errors``, so the shim can load
it without pulling in storage, mining or the services.
"""

from koku.contracts.events import EVENT_TYPES, Event, counts_of
from koku.contracts.methods import API_VERSION, METHODS, Call, MethodSpec, by_wire
from koku.contracts.providers import (
    ConnectorProvider,
    EmbeddingProvider,
    ExternalItem,
    Locality,
    ProviderCaps,
    RerankProvider,
    SynthesisProvider,
    SynthesisRequest,
    SynthesisResult,
)

__all__ = [
    "API_VERSION",
    "EVENT_TYPES",
    "METHODS",
    "Call",
    "ConnectorProvider",
    "EmbeddingProvider",
    "Event",
    "ExternalItem",
    "Locality",
    "MethodSpec",
    "ProviderCaps",
    "RerankProvider",
    "SynthesisProvider",
    "SynthesisRequest",
    "SynthesisResult",
    "by_wire",
    "counts_of",
]
