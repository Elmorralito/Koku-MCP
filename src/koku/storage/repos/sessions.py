"""Session memory rows: pinned items and the delivered set (docs/v1/04 §2.4).

Sensitivity handling: pinned items and delivered file names are user content; nothing here logs
them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from koku.storage.codec import json_text, load_json, to_db_time
from koku.storage.repos.base import Repository


class SessionRepo(Repository):
    """The ``sessions`` table."""

    __slots__ = ()

    def session_items(self, session_id: str) -> list[dict[str, str]]:
        """The pinned items of one session row, oldest first. Empty for an unknown session."""
        row = self.env.execute(
            "SELECT pinned::JSON FROM sessions WHERE session_id = ?", [session_id]
        ).fetchone()
        return _items_of(row[0] if row else None)

    def put_session_items(
        self, session_id: str, env_id: str, items: Sequence[Mapping[str, str]], when: datetime
    ) -> None:
        """Create or replace the pinned items of a session row and touch ``last_seen_at``."""
        self.env.execute(
            """
            INSERT INTO sessions (session_id, env_id, started_at, last_seen_at, delivered, pinned)
            VALUES (?, ?, ?, ?, NULL, ?::JSON::VARIANT)
            ON CONFLICT (session_id) DO UPDATE
              SET last_seen_at = excluded.last_seen_at, pinned = excluded.pinned
            """,
            [
                session_id,
                env_id,
                to_db_time(when),
                to_db_time(when),
                json_text({"items": [dict(item) for item in items]}),
            ],
        )

    def session_delivery(self, session_id: str) -> tuple[list[str], dict[str, str]]:
        """The delivered set of a session row: statement ids pushed and files touched with times."""
        row = self.env.execute(
            "SELECT delivered::JSON FROM sessions WHERE session_id = ?", [session_id]
        ).fetchone()
        stored = load_json(row[0] if row else None) or {}
        ids = stored.get("ids")
        files = stored.get("files")
        return (
            [str(item) for item in ids] if isinstance(ids, list) else [],
            (
                {str(key): str(value) for key, value in files.items()}
                if isinstance(files, dict)
                else {}
            ),
        )

    def put_session_delivery(
        self,
        session_id: str,
        env_id: str,
        ids: Sequence[str],
        files: Mapping[str, str],
        when: datetime,
    ) -> None:
        """Create or replace the delivered set of a session row; its pinned items are untouched."""
        self.env.execute(
            """
            INSERT INTO sessions (session_id, env_id, started_at, last_seen_at, delivered, pinned)
            VALUES (?, ?, ?, ?, ?::JSON::VARIANT, NULL)
            ON CONFLICT (session_id) DO UPDATE
              SET last_seen_at = excluded.last_seen_at, delivered = excluded.delivered
            """,
            [
                session_id,
                env_id,
                to_db_time(when),
                to_db_time(when),
                json_text({"ids": list(ids), "files": dict(files)}),
            ],
        )

    def recent_sessions(
        self, prefix: str, since: datetime
    ) -> list[tuple[str, list[dict[str, str]]]]:
        """Session rows with this id ``prefix`` seen since ``since``, newest first."""
        rows = self.env.execute(
            """
            SELECT session_id, pinned::JSON FROM sessions
            WHERE starts_with(session_id, ?) AND last_seen_at >= ?
            ORDER BY last_seen_at DESC, session_id
            """,
            [prefix, to_db_time(since)],
        ).fetchall()
        return [(str(row[0]), _items_of(row[1])) for row in rows]

    def drop_sessions_before(self, before: datetime) -> int:
        """Delete session rows last seen before ``before``. Returns how many."""
        row = self.env.execute(
            "SELECT count(*) FROM sessions WHERE last_seen_at < ?", [to_db_time(before)]
        ).fetchone()
        self.env.execute("DELETE FROM sessions WHERE last_seen_at < ?", [to_db_time(before)])
        return int(row[0]) if row else 0


def _items_of(raw: str | None) -> list[dict[str, str]]:
    stored = load_json(raw)
    items = stored.get("items") if stored else None
    if not isinstance(items, list):
        return []
    return [
        {str(key): str(value) for key, value in item.items()}
        for item in items
        if isinstance(item, dict)
    ]
