"""Read-only source adapters for behavioral memory (docs/v2/04-architecture.md §2).

Adapters never write to the locations they read: files are opened ``"rb"``, SQLite databases
with ``mode=ro`` and ``PRAGMA query_only`` (ADR-063). They yield raw turns; the redaction stage
runs before anything is stored (ADR-056), and the boundary check runs on every session
(ADR-057).
"""

from koku.sources.base import CursorEntry, RawSession, RawTurn, ScanStats, SessionBatch

__all__ = ["CursorEntry", "RawSession", "RawTurn", "ScanStats", "SessionBatch"]
