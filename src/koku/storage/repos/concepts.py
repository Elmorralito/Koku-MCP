"""Concept hubs (docs/v1/03 §6).

Sensitivity handling: concept names and aliases come from user content; nothing here logs them.
"""

from __future__ import annotations

from koku.model.records import Concept
from koku.storage.codec import concept_from_row, json_text
from koku.storage.repos.base import Repository
from koku.storage.sql import CONCEPT_SELECT


class ConceptRepo(Repository):
    """The ``concepts`` table."""

    __slots__ = ()

    def upsert_concept(self, concept: Concept) -> None:
        """Insert or replace a concept hub."""
        aliases = {lang: list(names) for lang, names in concept.aliases.items()}
        self.env.execute(
            """
            INSERT OR REPLACE INTO concepts (id, name, aliases, is_root, sense_of)
            VALUES (?, ?, ?::JSON::VARIANT, ?, ?)
            """,
            [concept.id, concept.name, json_text(aliases), concept.is_root, concept.sense_of],
        )

    def get_concept(self, concept_id: str) -> Concept | None:
        """Fetch a concept by id."""
        row = self.env.execute(f"{CONCEPT_SELECT} WHERE id = ?", [concept_id]).fetchone()
        return None if row is None else concept_from_row(row)

    def root_concept_ids(self) -> frozenset[str]:
        """Concepts with ``is_root = true`` are never traversed (docs/v1/03 §6)."""
        rows = self.env.execute("SELECT id FROM concepts WHERE is_root").fetchall()
        return frozenset(r[0] for r in rows)

    def list_concepts(self) -> list[Concept]:
        """Every concept hub, in id order."""
        rows = self.env.execute(f"{CONCEPT_SELECT} ORDER BY id").fetchall()
        return [concept_from_row(row) for row in rows]
