"""Statements, their evidence and their extension fields (docs/v1/03 §3-4, docs/v1/04 §2).

This is the only code path that writes statements. It enforces the core invariants the schema
cannot: no statement without evidence, and no evidence on an asset that does not exist.

Sensitivity handling: statement and evidence text pass through here on their way to an encrypted
file. Nothing here logs content; exceptions carry ids only.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC
from typing import Any

from koku.model.enums import StatementStatus, StatementType
from koku.model.hashing import normalize_text, statement_hash
from koku.model.records import ModelInvariantError, Statement
from koku.storage.codec import (
    from_db_time,
    join_ids,
    json_text,
    load_json,
    statement_from_row,
    statement_params,
    to_db_time,
)
from koku.storage.errors import StatementNotFoundError
from koku.storage.repos.base import Repository
from koku.storage.sql import (
    EVIDENCE_ROW,
    INSERT_EVIDENCE,
    INSERT_ROWS,
    INSERT_STATEMENTS,
    STATEMENT_ROW,
    STATEMENT_SELECT,
)
from koku.storage.types import CellFact, StatementKey

#: The array element a config leaf's path sits in: ``messages[1]`` of ``messages[1].text``.
_ELEMENT = re.compile(r"^(.*\[\d+\])\.")


def _row_of(locator: str | None) -> tuple[object, object]:
    """The (table, row) a cell's locator names."""
    loaded = load_json(locator) or {}
    return loaded.get("table_index"), loaded.get("row")


class StatementRepo(Repository):
    """The ``statements``, ``evidence`` and ``scenarios`` tables."""

    __slots__ = ()

    def insert_statement(self, stmt: Statement) -> None:
        """Insert a statement and its evidence spans atomically.

        Enforces: at least one evidence span (already a dataclass invariant), every span's
        asset exists, and the id is unused. A failure leaves the file untouched.
        """
        self.insert_statements([stmt])

    def insert_statements(self, statements: Sequence[Statement]) -> None:
        """Insert statements and their evidence in one transaction, a few queries per batch.

        The invariants of :meth:`insert_statement` hold for every statement, and assets are
        checked for the whole batch before anything is written. A failure leaves the file
        untouched.
        """
        if not statements:
            return
        for stmt in statements:
            if not stmt.evidence:
                raise ModelInvariantError("no statement without evidence")
        needed = {span.asset_id for stmt in statements for span in stmt.evidence}
        known = {
            row[0]
            for row in self.env.execute(
                "SELECT id FROM assets WHERE id IN (SELECT unnest(string_split(?, chr(31))))",
                [join_ids(sorted(needed))],
            ).fetchall()
        }
        for stmt in statements:
            for span in stmt.evidence:
                if span.asset_id not in known:
                    raise StatementNotFoundError(
                        f"evidence of {stmt.id} references unknown asset {span.asset_id}"
                    )
        spans = [
            (
                stmt.id,
                i,
                span.role.value,
                span.asset_id,
                json_text(dict(span.locator)),
                span.hash,
                span.text,
            )
            for stmt in statements
            for i, span in enumerate(stmt.evidence)
        ]
        with self.env.transaction():
            for start in range(0, len(statements), INSERT_ROWS):
                chunk = statements[start : start + INSERT_ROWS]
                self.env.execute(
                    INSERT_STATEMENTS + ", ".join([STATEMENT_ROW] * len(chunk)),
                    [value for stmt in chunk for value in statement_params(stmt)],
                )
            for start in range(0, len(spans), INSERT_ROWS):
                rows = spans[start : start + INSERT_ROWS]
                self.env.execute(
                    INSERT_EVIDENCE + ", ".join([EVIDENCE_ROW] * len(rows)),
                    [value for row in rows for value in row],
                )
        for stmt in statements:
            self._index_text(stmt)

    def get_statement(self, statement_id: str) -> Statement | None:
        """Fetch a statement with its evidence spans, or ``None``."""
        return self.get_statements([statement_id]).get(statement_id)

    def get_statements(self, statement_ids: Iterable[str]) -> dict[str, Statement]:
        """Statements with their evidence in two queries, keyed in request order.

        Missing ids are absent from the result.
        """
        ids = list(dict.fromkeys(statement_ids))
        if not ids:
            return {}
        rows = self.env.execute(
            f"{STATEMENT_SELECT} WHERE id IN (SELECT unnest(string_split(?, chr(31))))",
            [join_ids(ids)],
        ).fetchall()
        if not rows:
            return {}
        spans: dict[str, list[tuple[Any, ...]]] = {}
        for span in self.env.execute(
            """
            SELECT statement_id, role, asset_id, locator::JSON, hash, text
            FROM evidence WHERE statement_id IN (SELECT unnest(string_split(?, chr(31))))
            ORDER BY statement_id, ordinal
            """,
            [join_ids(row[0] for row in rows)],
        ).fetchall():
            spans.setdefault(span[0], []).append(span[1:])
        found = {row[0]: statement_from_row(row, spans.get(row[0], ())) for row in rows}
        return {sid: found[sid] for sid in ids if sid in found}

    def statements_for_asset(self, asset_id: str) -> list[Statement]:
        """Statements with at least one evidence span on ``asset_id``, in id order."""
        rows = self.env.execute(
            "SELECT DISTINCT statement_id FROM evidence WHERE asset_id = ? ORDER BY statement_id",
            [asset_id],
        ).fetchall()
        return list(self.get_statements(row[0] for row in rows).values())

    def active_ids_of_rule(self, asset_id: str, rule_version: str) -> list[str]:
        """Ids of the active statements of ``rule_version`` that have evidence on ``asset_id``.

        One query that reads no statement, so a file mined many times pays for what it holds
        of that rule and nothing else.
        """
        rows = self.env.execute(
            """
            SELECT id FROM statements
            WHERE status = 'active'
              AND json_extract_string(provenance::JSON, '$.rule_version') = ?
              AND id IN (SELECT statement_id FROM evidence WHERE asset_id = ?)
            ORDER BY id
            """,
            [rule_version, asset_id],
        ).fetchall()
        return [row[0] for row in rows]

    def list_statements(self, *, status: StatementStatus | None = None) -> list[Statement]:
        """Statements in id order, optionally filtered by status. For batch edge building."""
        sql = "SELECT id FROM statements WHERE session_id IS NULL"
        params: list[object] = []
        if status is not None:
            sql += " AND status = ?"
            params.append(status.value)
        sql += " ORDER BY id"
        ids = [row[0] for row in self.env.execute(sql, params).fetchall()]
        return list(self.get_statements(ids).values())

    def statement_keys(
        self, *, status: StatementStatus = StatementStatus.ACTIVE
    ) -> list[StatementKey]:
        """Id, text, asserter and validity of every statement with ``status``, in id order.

        One query and no evidence: what layer-3 matching needs to compare statements across the
        environment. The text is user content and is not logged.
        """
        rows = self.env.execute(
            "SELECT id, text, asserted_by, valid_from FROM statements "
            "WHERE status = ? AND session_id IS NULL ORDER BY id",
            [status.value],
        ).fetchall()
        return [StatementKey(row[0], row[1], row[2], from_db_time(row[3])) for row in rows]

    def statement_keys_for(self, statement_ids: Iterable[str]) -> list[StatementKey]:
        """:meth:`statement_keys` for ``statement_ids`` only: active, outside sessions, by id."""
        ids = list(dict.fromkeys(statement_ids))
        if not ids:
            return []
        rows = self.env.execute(
            "SELECT id, text, asserted_by, valid_from FROM statements "
            "WHERE id IN (SELECT unnest(string_split(?, chr(31)))) "
            "AND status = ? AND session_id IS NULL ORDER BY id",
            [join_ids(ids), StatementStatus.ACTIVE.value],
        ).fetchall()
        return [StatementKey(row[0], row[1], row[2], from_db_time(row[3])) for row in rows]

    def row_siblings(
        self, statement_ids: Iterable[str], *, per_statement: int = 12
    ) -> dict[str, list[str]]:
        """The other active cell statements in each table cell's row (ADR-029).

        A table row is mined as one statement per cell, each carrying the row label as evidence,
        so a search that matches the label cell does not match the cell that holds the answer.
        Siblings share the asset, the label and the table and row of the locator. A statement
        with no row label (a numbered row, or not a cell) has none. Order is by column name, then
        text, never by the random id (ADR-054).
        """
        ids = list(dict.fromkeys(statement_ids))
        if not ids:
            return {}
        own = self.env.execute(
            """
            SELECT statement_id, asset_id, hash, locator::JSON FROM evidence
            WHERE role = 'row_label' AND statement_id IN (SELECT unnest(string_split(?, chr(31))))
            """,
            [join_ids(ids)],
        ).fetchall()
        rows: dict[tuple[str, str], list[tuple[str, tuple[object, object]]]] = {}
        found: dict[str, list[str]] = self._leaf_siblings(ids, per_statement)
        for statement_id, others in self._section_siblings(ids, per_statement).items():
            found[statement_id] = [*found.get(statement_id, []), *others][:per_statement]
        for statement_id, asset, digest, locator in own:
            if (asset, digest) not in rows:
                rows[asset, digest] = [
                    (other, _row_of(span))
                    for other, span in self.env.execute(
                        """
                        SELECT e.statement_id, e.locator::JSON FROM evidence e
                        JOIN statements s ON s.id = e.statement_id
                        WHERE e.hash = ? AND e.asset_id = ? AND e.role = 'row_label'
                          AND s.status = 'active'
                        ORDER BY json_extract_string(e.locator::JSON, '$.col'), s.text,
                                 e.statement_id
                        """,
                        [digest, asset],
                    ).fetchall()
                ]
            mine = _row_of(locator)
            found[statement_id] = [
                other for other, row in rows[asset, digest] if other != statement_id and row == mine
            ][:per_statement]
        return found

    def _section_siblings(self, ids: list[str], per_statement: int) -> dict[str, list[str]]:
        """The other active statements read from the same prose section (ADR-038).

        A model-read statement carries the section it came from (``section`` and
        ``heading_path`` in its locator) and the line of its quote. The rule a paragraph states
        and the reason it gives are two statements of one section that no word of a query need
        share. Siblings are the other statements of that section of the same asset, nearest
        line first, then by text (never by the random id, ADR-054). A statement outside a prose
        section has none.
        """
        own = self.env.execute(
            """
            SELECT statement_id, asset_id,
                   json_extract_string(locator::JSON, '$.section'),
                   json_extract(locator::JSON, '$.heading_path')::VARCHAR,
                   min(try_cast(json_extract_string(locator::JSON, '$.line') AS BIGINT))
            FROM evidence
            WHERE json_extract_string(locator::JSON, '$.section') IS NOT NULL
              AND statement_id IN (SELECT unnest(string_split(?, chr(31))))
            GROUP BY ALL
            """,
            [join_ids(ids)],
        ).fetchall()
        found: dict[str, list[str]] = {}
        cache: dict[tuple[str, str, str], list[tuple[str, int, str]]] = {}
        for statement_id, asset, section, heading, line in own:
            key = (asset, section, heading or "")
            if key not in cache:
                cache[key] = [
                    (row[0], int(row[1] or 0), str(row[2]))
                    for row in self.env.execute(
                        """
                        SELECT e.statement_id,
                               min(try_cast(json_extract_string(e.locator::JSON, '$.line')
                                            AS BIGINT)),
                               any_value(s.text)
                        FROM evidence e JOIN statements s ON s.id = e.statement_id
                        WHERE e.asset_id = ? AND s.status = 'active'
                          AND NOT EXISTS (
                              SELECT 1 FROM edges d
                              WHERE d.src_id = e.statement_id AND d.edge_type = 'duplicate_of'
                          )
                          AND json_extract_string(e.locator::JSON, '$.section') = ?
                          AND json_extract(e.locator::JSON, '$.heading_path')::VARCHAR = ?
                        GROUP BY e.statement_id
                        """,
                        [asset, section, heading],
                    ).fetchall()
                ]
            near = sorted(
                (
                    (abs(at - int(line or 0)), text, other)
                    for other, at, text in cache[key]
                    if other != statement_id
                )
            )
            found[statement_id] = [other for _gap, _text, other in near][:per_statement]
        return found

    def _leaf_siblings(self, ids: list[str], per_statement: int) -> dict[str, list[str]]:
        """The other active leaves of the array element a config leaf sits in (ADR-036).

        ``messages[1].text`` and ``messages[1].edited.previous_text`` are two statements of one
        object. A leaf outside any array element has none, so a flat config is not expanded.
        Order is by leaf path, never by the random id (ADR-054).
        """
        own = self.env.execute(
            """
            SELECT statement_id, asset_id, json_extract_string(locator::JSON, '$.col')
            FROM evidence
            WHERE role = 'value' AND json_extract_string(locator::JSON, '$.table') = 'config'
              AND statement_id IN (SELECT unnest(string_split(?, chr(31))))
            """,
            [join_ids(ids)],
        ).fetchall()
        found: dict[str, list[str]] = {}
        cache: dict[tuple[str, str], list[str]] = {}
        for statement_id, asset, col in own:
            match = _ELEMENT.match(col or "")
            if match is None:
                continue
            key = (asset, match.group(1))
            if key not in cache:
                like = key[1].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ".%"
                cache[key] = [
                    row[0]
                    for row in self.env.execute(
                        """
                        SELECT e.statement_id FROM evidence e
                        JOIN statements s ON s.id = e.statement_id
                        WHERE e.asset_id = ? AND e.role = 'value' AND s.status = 'active'
                          AND json_extract_string(e.locator::JSON, '$.col') LIKE ? ESCAPE '\\'
                        ORDER BY json_extract_string(e.locator::JSON, '$.col'), e.statement_id
                        """,
                        [asset, like],
                    ).fetchall()
                ]
            found[statement_id] = [other for other in cache[key] if other != statement_id][
                :per_statement
            ]
        return found

    def cell_facts(
        self, *, ids: Iterable[str] | None = None, names: Iterable[str] | None = None
    ) -> list[CellFact]:
        """Active table-cell statements: row label, column header and value, by id.

        A cell statement is one with a ``row_label``, a ``column_header`` and a ``value``
        evidence span. ``ids`` restricts to those statements. ``names`` keeps the cells whose
        row label and column header are both among them, compared lower-cased and without
        accents; it is the candidate filter for matching a cell with the same key in another
        asset, and ``fold`` in :mod:`koku.graph.build` makes the final decision. Spans are
        user content and are not logged.
        """
        sql = (
            "SELECT v.statement_id, v.asset_id, rl.text, ch.text, v.text FROM evidence v "
            "JOIN evidence rl ON rl.statement_id = v.statement_id AND rl.role = 'row_label' "
            "JOIN evidence ch ON ch.statement_id = v.statement_id AND ch.role = 'column_header' "
            "JOIN statements s ON s.id = v.statement_id "
            "WHERE v.role = 'value' AND s.status = ? AND s.session_id IS NULL "
            "AND rl.text IS NOT NULL AND ch.text IS NOT NULL AND v.text IS NOT NULL"
        )
        params: list[object] = [StatementStatus.ACTIVE.value]
        if ids is not None:
            sql += " AND v.statement_id IN (SELECT unnest(string_split(?, chr(31))))"
            params.append(join_ids(dict.fromkeys(ids)))
        if names is not None:
            sql += (
                " AND strip_accents(lower(rl.text)) IN (SELECT unnest(string_split(?, chr(31))))"
                " AND strip_accents(lower(ch.text)) IN (SELECT unnest(string_split(?, chr(31))))"
            )
            joined = join_ids(dict.fromkeys(names))
            params.extend([joined, joined])
        rows = self.env.execute(sql + " ORDER BY v.statement_id", params).fetchall()
        return [CellFact(row[0], row[1], row[2], row[3], row[4]) for row in rows]

    def replace_statement(self, stmt: Statement) -> None:
        """Update a statement in place, keeping its id (docs/v1/03 §11).

        Replaces text, evidence, hash, trust, status, verification and provenance. A missing
        id raises :class:`StatementNotFoundError` and writes nothing.
        """
        if not stmt.evidence:
            raise ModelInvariantError("no statement without evidence")
        if self.get_statement(stmt.id) is None:
            raise StatementNotFoundError(f"no statement {stmt.id}")
        with self.env.transaction():
            for span in stmt.evidence:
                if not self._asset_exists(span.asset_id):
                    raise StatementNotFoundError(
                        f"evidence of {stmt.id} references unknown asset {span.asset_id}"
                    )
            prov = stmt.provenance
            self.env.execute(
                """
                UPDATE statements SET
                  type = ?, text = ?, asserted_by = ?, certainty = ?, statement_hash = ?,
                  status = ?, trust = ?, valid_from = ?, valid_to = ?, verified_at = ?,
                  verified_level = ?, domain = ?, sensitivity = ?,
                  provenance = ?::JSON::VARIANT
                WHERE id = ?
                """,
                [
                    stmt.type.value,
                    stmt.text,
                    stmt.asserted_by,
                    stmt.certainty.value,
                    stmt.statement_hash,
                    stmt.status.value,
                    stmt.trust,
                    to_db_time(stmt.valid_from),
                    to_db_time(stmt.valid_to),
                    to_db_time(stmt.verified_at),
                    stmt.verified_level,
                    stmt.domain,
                    stmt.sensitivity.value,
                    json_text(
                        {
                            "rule_version": prov.rule_version,
                            "model_digest": prov.model_digest,
                            "prompt_version": prov.prompt_version,
                            "extracted_at": prov.extracted_at.astimezone(UTC).isoformat(),
                            "memo_key": prov.memo_key,
                        }
                    ),
                    stmt.id,
                ],
            )
            self.env.execute("DELETE FROM evidence WHERE statement_id = ?", [stmt.id])
            self.env.executemany(
                """
                INSERT INTO evidence (statement_id, ordinal, role, asset_id, locator, hash, text)
                VALUES (?, ?, ?, ?, ?::JSON::VARIANT, ?, ?)
                """,
                [
                    [
                        stmt.id,
                        i,
                        span.role.value,
                        span.asset_id,
                        json_text(dict(span.locator)),
                        span.hash,
                        span.text,
                    ]
                    for i, span in enumerate(stmt.evidence)
                ],
            )
        self._index_text(stmt)

    def _asset_exists(self, asset_id: str) -> bool:
        row = self.env.execute("SELECT 1 FROM assets WHERE id = ?", [asset_id]).fetchone()
        return row is not None

    def set_status(self, statement_id: str, status: StatementStatus) -> None:
        """Change a statement's status (recheck ladder, layer-3 edges, security layer)."""
        self.env.execute(
            "UPDATE statements SET status = ? WHERE id = ?", [status.value, statement_id]
        )

    def retype_statement(self, statement_id: str, type_: StatementType) -> None:
        """Change a statement's type and its ``statement_hash``, which covers the type."""
        statement = self.get_statement(statement_id)
        if statement is None:
            return
        digest = statement_hash(
            type_=type_.value,
            text=statement.text,
            asserted_by=statement.asserted_by,
            certainty=statement.certainty.value,
        )
        self.env.execute(
            "UPDATE statements SET type = ?, statement_hash = ? WHERE id = ?",
            [type_.value, digest, statement_id],
        )

    def set_trust(self, statement_id: str, trust: float) -> None:
        """Replace a statement's trust after status or corroboration changes (ADR-008)."""
        if not 0.0 <= trust <= 1.0:
            raise ModelInvariantError("trust must be within [0, 1] (ADR-008)")
        self.env.execute("UPDATE statements SET trust = ? WHERE id = ?", [trust, statement_id])

    def _index_text(self, stmt: Statement) -> None:
        if self.env.text_index is not None:
            self.env.text_index.setdefault(normalize_text(stmt.text), set()).add(stmt.id)

    # -- extensions: values, derivations, scenarios (docs/v1/03 §4 groups 1 and 2) -------------

    def set_extension(
        self,
        statement_id: str,
        *,
        value: Mapping[str, object] | None = None,
        key: Mapping[str, object] | None = None,
        key_hash: str | None = None,
        derivation: Mapping[str, object] | None = None,
        scenario_id: str | None = None,
    ) -> None:
        """Store the extension fields given for a statement; the ones left out are unchanged."""
        sets: list[str] = []
        params: list[object] = []
        for column, mapping in (("value", value), ("key", key), ("derivation", derivation)):
            if mapping is not None:
                sets.append(f"{column} = ?::JSON::VARIANT")
                params.append(json_text(dict(mapping)))
        if key_hash is not None:
            sets.append("key_hash = ?")
            params.append(key_hash)
        if scenario_id is not None:
            sets.append("scenario_id = ?")
            params.append(scenario_id)
        if not sets:
            return
        self.env.execute(
            f"UPDATE statements SET {', '.join(sets)} WHERE id = ?",  # noqa: S608
            [*params, statement_id],
        )

    def upsert_scenario(self, scenario_id: str, name: str, domain: str) -> None:
        """Keep a named scenario ("Base", "Conservative") statements can depend on."""
        self.env.execute(
            "INSERT OR IGNORE INTO scenarios (id, name, assumptions, domain) "
            "VALUES (?, ?, '{}'::JSON::VARIANT, ?)",
            [scenario_id, name, domain],
        )

    def ids_without_key(self, statement_ids: Iterable[str]) -> list[str]:
        """Those of ``statement_ids`` that are active and have no ``key_hash`` yet, in id order."""
        ids = list(dict.fromkeys(statement_ids))
        if not ids:
            return []
        rows = self.env.execute(
            "SELECT id FROM statements WHERE key_hash IS NULL AND status = 'active' "
            "AND id IN (SELECT unnest(string_split(?, chr(31)))) ORDER BY id",
            [join_ids(ids)],
        ).fetchall()
        return [str(row[0]) for row in rows]

    def key_hashes_of(self, statement_ids: Iterable[str] | None = None) -> set[str]:
        """The ``key_hash`` of the given statements, or of every active statement when ``None``."""
        sql = (
            "SELECT DISTINCT key_hash FROM statements "
            "WHERE key_hash IS NOT NULL AND status = 'active'"
        )
        params: list[object] = []
        if statement_ids is not None:
            sql += " AND id IN (SELECT unnest(string_split(?, chr(31))))"
            params.append(join_ids(dict.fromkeys(statement_ids)))
        return {str(row[0]) for row in self.env.execute(sql, params).fetchall()}

    def keyed_by(self, subject: str, metric: str) -> list[tuple[str, dict[str, Any]]]:
        """Active statements whose key has this folded ``subject`` and ``metric``: id and key.

        Both arguments come from :func:`koku.mining.values.fold_key`. Ordered by id.
        """
        rows = self.env.execute(
            """
            SELECT id, key::JSON FROM statements
            WHERE status = 'active' AND session_id IS NULL AND key IS NOT NULL
              AND json_extract_string(key::JSON, '$.subject') = ?
              AND coalesce(json_extract_string(key::JSON, '$.metric'), '') = ?
            ORDER BY id
            """,
            [subject, metric],
        ).fetchall()
        return [(str(row[0]), load_json(row[1]) or {}) for row in rows]

    def keyed_statements(
        self, key_hashes: Iterable[str]
    ) -> list[tuple[str, str, dict[str, Any], str]]:
        """Active statements with a ``key_hash`` in ``key_hashes``: id, hash, value, first asset.

        Values are numbers and short codes read from quotes. Ordered by id.
        """
        hashes = list(dict.fromkeys(key_hashes))
        if not hashes:
            return []
        rows = self.env.execute(
            """
            SELECT s.id, s.key_hash, s.value::JSON, e.asset_id
            FROM statements s JOIN evidence e ON e.statement_id = s.id AND e.ordinal = 0
            WHERE s.status = 'active' AND s.session_id IS NULL AND s.value IS NOT NULL
              AND s.key_hash IN (SELECT unnest(string_split(?, chr(31))))
            ORDER BY s.id
            """,
            [join_ids(hashes)],
        ).fetchall()
        return [(str(r[0]), str(r[1]), load_json(r[2]) or {}, str(r[3])) for r in rows]
