"""Lookups by words and the record-and-replay query log (ADR-034, ADR-054).

The BM25 index itself is built and checked by the file engine
(``EnvironmentFile.rebuild_fts``, ``fts_current``); this module only reads it.

Sensitivity handling: queries, needles and statement text are user content. They are bound as
parameters and never logged. The query log stores plans, ids and digests, not query text.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from typing import Any

from koku.model.enums import StatementStatus, StatementType
from koku.model.hashing import normalize_text
from koku.storage.codec import from_db_time, join_ids, json_text, to_db_time
from koku.storage.repos.base import Repository
from koku.storage.repos.statements import StatementRepo
from koku.storage.types import StatementKey


class SearchRepo(Repository):
    """BM25 and text lookups over ``statements``, and the ``query_log`` table."""

    __slots__ = ()

    def fts_search(self, query: str, limit: int) -> list[str] | None:
        """Statement ids ranked by BM25 for ``query``, or ``None`` without a current index.

        Equal scores are ordered by text and not by the random id, so the same corpus gives the
        same order on every run, however it was mined (ADR-054). An index
        another DuckDB version built is not used (:meth:`fts_current`). ``query`` is
        user content: it is bound as a parameter and not logged.
        """
        if not self.env.fts_current() or not self.env.fts_available():
            return None
        rows = self.env.execute(
            """
            SELECT id FROM (
                SELECT id, text, fts_main_statements.match_bm25(id, ?) AS score
                FROM statements WHERE session_id IS NULL
            ) WHERE score IS NOT NULL ORDER BY score DESC, text, id LIMIT ?
            """,
            [query, limit],
        ).fetchall()
        return [str(row[0]) for row in rows]

    def scan_texts(
        self, needles: Sequence[str], *, status: StatementStatus, batch: int = 5000
    ) -> Iterator[tuple[str, str]]:
        """``(id, text)`` of statements whose text may hold one of ``needles``, in batches.

        ``needles`` are folded (accents removed, lower case). DuckDB filters on its folded text,
        so a statement that cannot match is never read into Python and no :class:`Statement` is
        built. The result can hold statements that only contain a needle inside a longer word;
        the caller checks tokens. A fold that SQL ``lower`` does not share (``ß`` and ``ss``) can
        be missed here.
        """
        if not needles:
            return
        match = " OR ".join("contains(strip_accents(lower(text)), ?)" for _ in needles)
        sql = (
            "SELECT id, text FROM statements "  # noqa: S608 - only `?` markers are interpolated
            f"WHERE status = ? AND session_id IS NULL AND ({match})"
        )
        cursor = self.env.execute(sql, [status.value, *needles])
        while rows := cursor.fetchmany(batch):
            yield from ((row[0], row[1]) for row in rows)

    def statement_ids_mentioning(self, needle: str, types: Iterable[StatementType]) -> list[str]:
        """Ids of active statements of ``types`` whose text holds ``needle``, in id order.

        The needle is user content (a file name): it is bound as a parameter and not logged.
        """
        rows = self.env.execute(
            "SELECT id FROM statements WHERE status = 'active' AND contains(text, ?) "
            "AND type IN (SELECT unnest(string_split(?, chr(31)))) ORDER BY id",
            [needle, join_ids([item.value for item in types])],
        ).fetchall()
        return [row[0] for row in rows]

    def text_groups(self, texts: Iterable[str]) -> dict[str, list[StatementKey]]:
        """Active statements whose normalized text is each of ``texts`` (normalized), by id.

        Layer-3 matching and the trust refresh compare a statement with every active statement
        of the same normalized text. The first call on a handle reads and normalizes every
        active statement once; statements this handle writes later are added as they are
        written. Members are re-read on every call, so one that left the active set or changed
        its text drops out. Text stays in memory and is not logged.
        """
        if self.env.text_index is None:
            index: dict[str, set[str]] = {}
            for key in StatementRepo(self.env).statement_keys():
                index.setdefault(normalize_text(key.text), set()).add(key.id)
            self.env.text_index = index
        wanted = {text: self.env.text_index.get(text, set()) for text in dict.fromkeys(texts)}
        statements = StatementRepo(self.env)
        members = {
            key.id: key for key in statements.statement_keys_for(set().union(*wanted.values()))
        }
        return {
            text: [
                members[sid]
                for sid in sorted(ids)
                if sid in members and normalize_text(members[sid].text) == text
            ]
            for text, ids in wanted.items()
        }

    # -- record-and-replay (ADR-054) -----------------------------------------------------------

    def log_query(self, entry: Mapping[str, object], when: datetime, keep: int) -> None:
        """Append one logged query and drop the oldest beyond ``keep``."""
        row = self.env.execute("SELECT coalesce(max(seq), 0) + 1 FROM query_log").fetchone()
        seq = int(row[0]) if row else 1
        self.env.execute(
            "INSERT INTO query_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                seq,
                to_db_time(when),
                entry["plan"],
                json_text(entry["params"]),
                entry["max_tokens"],
                entry["verdict"],
                entry["digest"],
                json_text(entry["nodes"]),
                json_text(entry["versions"]),
                json_text(entry["sources"]),
            ],
        )
        self.env.execute("DELETE FROM query_log WHERE seq <= ?", [seq - max(1, keep)])

    def logged_queries(self, limit: int = 0) -> list[dict[str, Any]]:
        """Logged queries, oldest first; ``limit`` keeps the newest that many (0 is all)."""
        rows = self.env.execute(
            "SELECT seq, logged_at, plan, params, max_tokens, verdict, digest, nodes, versions, "
            "sources FROM query_log ORDER BY seq"
        ).fetchall()
        if limit > 0:
            rows = rows[-limit:]
        return [
            {
                "seq": int(r[0]),
                "logged_at": from_db_time(r[1]),
                "plan": str(r[2]),
                "params": json.loads(r[3]),
                "max_tokens": int(r[4]),
                "verdict": str(r[5]),
                "digest": str(r[6]),
                "nodes": json.loads(r[7]),
                "versions": json.loads(r[8]),
                "sources": json.loads(r[9]),
            }
            for r in rows
        ]

    def clear_query_log(self) -> int:
        """Delete every logged query. Returns how many."""
        row = self.env.execute("SELECT count(*) FROM query_log").fetchone()
        self.env.execute("DELETE FROM query_log")
        return int(row[0]) if row else 0
