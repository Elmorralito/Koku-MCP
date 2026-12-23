"""Materialize the synthetic memory fixtures into a temporary home (tests/fixtures/memory)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from koku.memory.store import MemoryStore, TurnRow
from koku.sources.base import slug

FIXTURES = Path(__file__).parent / "fixtures" / "memory"
#: The "now" pointer runs use on the synthetic corpus (its sessions are from October 2026).
NOW = datetime(2026, 10, 22, tzinfo=UTC)

# Fake credentials and personal data, assembled here so no scanner sees a literal one in git.
SECRETS = {
    "SECRET_GITHUB": "ghp_" + "Fk3" * 12,
    "SECRET_AWS": "AKIA" + "IOSFODNN7FAKE123",
    "SECRET_PASSWORD": "Hunter2-" + "never-store-me",
    "SECRET_EMAIL": "jane.roe" + "@example.com",
    "SECRET_CARD": "4111 1111 " + "1111 1111",
    "SECRET_BLOB_KEY": "blobkey-" + "9f8e7d6c5b4a",
    # Vendor formats of ADR-072 D3, one per family of prefix.
    "SECRET_ATLASSIAN": "ATATT3" + "xFfGF0" * 30,
    "SECRET_LAUNCHDARKLY": "sdk-" + "12345678-1234-1234-1234-" + "0123456789ab",
    "SECRET_DATABRICKS": "dapi" + "0123456789abcdef" * 2,
    "SECRET_DOCKER": "dckr_pat_" + "a1B2" * 8,
    "SECRET_SENTRY_KEY": bytes(range(16)).hex(),  # 32 hex digits, computed, not a literal
    "SECRET_PRIVATE_KEY": "-----BEGIN RSA PRIV"
    + "ATE KEY-----\\nMIIEfakefakefake\\n-----END RSA "
    + "PRIV"
    + "ATE KEY-----",
}
#: Values whose appearance anywhere after ingestion is a leak (the private key by its body).
LEAK_PROBES = (
    SECRETS["SECRET_GITHUB"],
    SECRETS["SECRET_AWS"],
    SECRETS["SECRET_PASSWORD"],
    SECRETS["SECRET_EMAIL"],
    SECRETS["SECRET_CARD"],
    "4111111111111111",
    "MIIEfakefakefake",
    SECRETS["SECRET_BLOB_KEY"],
    SECRETS["SECRET_ATLASSIAN"],
    SECRETS["SECRET_LAUNCHDARKLY"],
    SECRETS["SECRET_DATABRICKS"],
    SECRETS["SECRET_DOCKER"],
    SECRETS["SECRET_SENTRY_KEY"],
)


@dataclass(frozen=True)
class Corpus:
    """Where the fixtures were written."""

    root: Path
    outside: Path
    claude: Path
    cursor_user: Path
    cursor_home: Path


def _fill(text: str, root: Path, outside: Path) -> str:
    out = text.replace("{ROOT}", root.as_posix()).replace("{OUTSIDE}", outside.as_posix())
    for name, value in SECRETS.items():
        out = out.replace("{" + name + "}", value)
    return out


def materialize(base: Path) -> Corpus:
    """Write Claude Code and Cursor stores for an environment rooted at ``base/work/ledgerly``."""
    root = (base / "work" / "ledgerly").resolve()
    outside = (base / "personal" / "garden").resolve()
    for folder in (root / "src" / "ledgerly", root / "web", root / "docs" / "adr", outside):
        folder.mkdir(parents=True, exist_ok=True)
    claude = base / "claude-projects"
    project = claude / slug(root)
    project.mkdir(parents=True)
    for name in ("session_a", "session_b"):
        text = (FIXTURES / "claude_code" / f"{name}.jsonl.tmpl").read_text(encoding="utf-8")
        (project / f"{name}.jsonl").write_text(_fill(text, root, outside), encoding="utf-8")
    # A sibling folder whose encoded name shares the root's prefix: read, then refused by cwd.
    sibling = claude / (slug(root) + "-old")
    sibling.mkdir()
    text = (FIXTURES / "claude_code" / "sibling_outside.jsonl.tmpl").read_text(encoding="utf-8")
    (sibling / "sess-c.jsonl").write_text(_fill(text, root, outside), encoding="utf-8")
    # An unrelated project folder: never even opened.
    (claude / slug(outside)).mkdir()
    (claude / slug(outside) / "sess-d.jsonl").write_text(
        _fill(text, root, outside), encoding="utf-8"
    )
    cursor_user = base / "cursor-user"
    _global_db(cursor_user / "globalStorage" / "state.vscdb", root, outside)
    _legacy_workspace(cursor_user / "workspaceStorage" / "ws-legacy", root, outside)
    cursor_home = base / "cursor-home"
    transcripts = cursor_home / "projects" / slug(root).strip("-") / "agent-transcripts" / "t-1"
    transcripts.mkdir(parents=True)
    text = (FIXTURES / "cursor" / "agent_transcript.jsonl.tmpl").read_text(encoding="utf-8")
    (transcripts / "t-1.jsonl").write_text(_fill(text, root, outside), encoding="utf-8")
    other = cursor_home / "projects" / slug(outside).strip("-") / "agent-transcripts" / "t-2"
    other.mkdir(parents=True)
    (other / "t-2.jsonl").write_text(_fill(text, root, outside), encoding="utf-8")
    return Corpus(root, outside, claude, cursor_user, cursor_home)


def _global_db(path: Path, root: Path, outside: Path) -> None:
    path.parent.mkdir(parents=True)
    spec = json.loads(
        _fill((FIXTURES / "cursor" / "composers.json").read_text("utf-8"), root, outside)
    )
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
    con.execute("CREATE TABLE cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
    con.execute(
        "CREATE TABLE composerHeaders (composerId TEXT PRIMARY KEY, workspaceId TEXT, "
        "createdAt INTEGER, lastUpdatedAt INTEGER, isArchived INTEGER, isSubagent INTEGER, "
        "recency INTEGER, checkpointAt INTEGER, value TEXT, subagentTypeName TEXT)"
    )
    for row in spec["composerHeaders"]:
        con.execute(
            "INSERT INTO composerHeaders (composerId, workspaceId, createdAt, lastUpdatedAt, "
            "value) VALUES (?, ?, ?, ?, ?)",
            [
                row["composerId"],
                row["workspaceId"],
                row["createdAt"],
                row["lastUpdatedAt"],
                json.dumps(row["value"]),
            ],
        )
    for key, value in spec["cursorDiskKV"].items():
        con.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", [key, json.dumps(value)])
    con.commit()
    con.close()


def _legacy_workspace(folder: Path, root: Path, outside: Path) -> None:
    folder.mkdir(parents=True)
    (folder / "workspace.json").write_text(json.dumps({"folder": root.as_uri()}), "utf-8")
    con = sqlite3.connect(folder / "state.vscdb")
    con.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
    value = _fill((FIXTURES / "cursor" / "legacy_chatdata.json").read_text("utf-8"), root, outside)
    con.execute(
        "INSERT INTO ItemTable VALUES (?, ?)",
        ["workbench.panel.aichat.view.aichat.chatdata", value],
    )
    con.commit()
    con.close()


def snapshot(paths: list[Path]) -> dict[str, tuple[bytes, float]]:
    """Bytes and mtime of every file below ``paths`` (read-only checks)."""
    out: dict[str, tuple[bytes, float]] = {}
    for base in paths:
        for path in sorted(p for p in base.rglob("*") if p.is_file()):
            out[str(path)] = (path.read_bytes(), path.stat().st_mtime)
    return out


def build_memory(store: MemoryStore, corpus: Corpus, adapters: list[object]) -> dict[str, int]:
    """Run the whole memory pipeline on the corpus; returns the ingest counts."""
    from koku.memory.consolidate import consolidate  # noqa: PLC0415
    from koku.memory.ingest import ingest  # noqa: PLC0415
    from koku.memory.link import link  # noqa: PLC0415
    from koku.pointers.generator import run  # noqa: PLC0415
    from koku.redact import Redactor  # noqa: PLC0415
    from koku.vector.embed import HashingEmbedder  # noqa: PLC0415
    from koku.vector.index import embed_missing  # noqa: PLC0415

    counts = ingest(store.env, corpus.root, adapters, redactor=Redactor())  # type: ignore[arg-type]
    consolidate(store)
    link(store, corpus.root)
    run(store, redactor=Redactor(), when=NOW)
    embed_missing(store, HashingEmbedder())
    return counts


def turn_row(
    seq: int,
    role: str = "user",
    text: str = "",
    *,
    minutes: int = 0,
    kind: str = "text",
    files: tuple[str, ...] = (),
    sensitivity: str = "internal",
) -> TurnRow:
    """A stored turn of session ``SE-1``: id ``TU-<seq>``, ``minutes`` after 2026-10-02 09:00."""
    at = datetime(2026, 10, 2, 9, tzinfo=UTC) + timedelta(minutes=minutes)
    return TurnRow(f"TU-{seq}", "SE-1", seq, role, kind, text, at, files, f"h{seq}", sensitivity)


def claude_line(root: Path, session: str, uuid: str, role: str, at: str, content: object) -> str:
    """One Claude Code transcript line of ``session`` whose working directory is ``root``."""
    return json.dumps(
        {
            "type": role,
            "uuid": uuid,
            "sessionId": session,
            "timestamp": at,
            "cwd": str(root),
            "message": {"role": role, "content": content},
        }
    )


def write_session(corpus: Corpus, name: str, lines: list[str]) -> Path:
    """Write a Claude Code session file for the corpus root."""
    path = corpus.claude / slug(corpus.root) / f"{name}.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def turn_texts(store: MemoryStore, source: str = "") -> list[str]:
    """Stored turn texts, optionally of one source, in turn order."""
    sql = "SELECT t.text FROM mem_turns t JOIN mem_sessions s ON s.id = t.session_id"
    params: list[object] = []
    if source:
        sql += " WHERE s.source = ?"
        params.append(source)
    return [str(r[0]) for r in store.env.execute(sql + " ORDER BY t.seq", params).fetchall()]
