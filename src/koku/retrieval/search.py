"""Free-text candidates for ``ctx_search(query=…)`` (docs/v1/04 §2.3, ADR-013).

Phase 1 candidates come from the ``fts`` BM25 index when the engine has built it, and from a
token scan over active statements otherwise. The scan lets DuckDB drop statements that cannot
match and reads the rest in batches, so a large environment is not loaded into memory. There is
no vector stage (ADR-013) and no model call on this path.

Sensitivity handling: the query and statement text are user content. They are compared in
memory and not logged.
"""

from __future__ import annotations

import re
import unicodedata

from koku.model.enums import StatementStatus
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import SearchRepo, StatementRepo

_TOKEN = re.compile(r"\w{3,}|\d{1,2}")


def search_statements(env: EnvironmentFile, query: str, *, limit: int = 10) -> list[str]:
    """Active statement ids that match ``query``, best first."""
    text = query.strip()
    if not text:
        return []
    ranked = SearchRepo(env).fts_search(text, limit * 4)
    if ranked is not None:
        found = StatementRepo(env).get_statements(ranked)
        active = [
            statement_id
            for statement_id in ranked
            if statement_id in found and found[statement_id].status is StatementStatus.ACTIVE
        ][:limit]
        if active:
            return active
    return _scan(env, text, limit)


def _scan(env: EnvironmentFile, query: str, limit: int) -> list[str]:
    needles = set(_tokens(query))
    if not needles:
        return []
    scored: list[tuple[int, str, str]] = []
    for statement_id, text in SearchRepo(env).scan_texts(
        sorted(needles), status=StatementStatus.ACTIVE
    ):
        hits = len(needles & set(_tokens(text)))
        if hits:
            scored.append((-hits, text, statement_id))
    # Equal scores go by text, not by the random id, so a scan is as repeatable as the index.
    scored.sort()
    return [statement_id for _hits, _text, statement_id in scored[:limit]]


def _tokens(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", text)
    folded = "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()
    return _TOKEN.findall(folded)
