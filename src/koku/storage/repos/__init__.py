"""Per-aggregate repositories over one environment file (ADR-068, PR 13).

:class:`~koku.storage.environment.EnvironmentFile` is the engine of the file: it opens,
migrates, copies and checkpoints it, and runs its ``transaction()``. Reads and writes of the v1
tables live here, one class per aggregate, in the shape of
:class:`koku.memory.store.MemoryStore`: a repository takes an open ``EnvironmentFile`` and
joins its transactions. A repository holds no state of its own, so making one per call is free.
"""

from koku.storage.repos.assets import AssetRepo
from koku.storage.repos.concepts import ConceptRepo
from koku.storage.repos.edges import EdgeRepo
from koku.storage.repos.search import SearchRepo
from koku.storage.repos.sessions import SessionRepo
from koku.storage.repos.statements import StatementRepo

__all__ = ["AssetRepo", "ConceptRepo", "EdgeRepo", "SearchRepo", "SessionRepo", "StatementRepo"]
