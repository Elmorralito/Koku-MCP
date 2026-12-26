"""Claude Code and Cursor history: what is admitted and stored; nothing is ever written back."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from koku.memory import decay
from koku.memory.consolidate import consolidate
from koku.memory.ingest import ingest
from koku.memory.store import MemoryStore
from koku.redact import Redactor
from koku.sources.base import ScanStats, clean_user_text, folders_for, inside, slug
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.sources.cursor import CursorAdapter, connect_ro
from tests.support import Corpus, claude_line, snapshot, turn_texts


def _scan_claude(corpus: Corpus, cursors: dict | None = None) -> tuple[list, ScanStats]:
    stats = ScanStats()
    batches = list(ClaudeCodeAdapter(corpus.claude).scan(corpus.root, cursors or {}, stats))
    return batches, stats


def test_only_admitted_sessions_and_minimized_turns(corpus: Corpus) -> None:
    batches, stats = _scan_claude(corpus)
    sessions = {b.session.external_id for b in batches if b.turns}
    assert sessions == {"sess-a", "sess-b"}
    turns = [t for b in batches for t in b.turns]
    kinds = {(t.role, t.kind) for t in turns}
    assert ("user", "text") in kinds
    assert ("assistant", "tool_call") in kinds
    texts = "\n".join(t.text for t in turns)
    assert "subagent chatter" not in texts  # sidechain
    assert "Caveat:" not in texts  # isMeta
    assert "injected reminder" not in texts  # <system-reminder>
    assert "the user pasted" not in texts  # thinking
    assert "edited; config now has" not in texts  # tool_result
    assert "BACKEND = 'blob'" not in texts  # tool input beyond paths
    assert "another folder" not in texts  # cwd outside the root
    assert stats.counts["outside_boundary"] >= 2
    assert stats.counts["tool_results_dropped"] == 1
    assert stats.counts["thinking_dropped"] == 1


def test_tool_calls_keep_name_and_paths_only(corpus: Corpus) -> None:
    batches, _ = _scan_claude(corpus)
    calls = [t for b in batches for t in b.turns if t.kind == "tool_call"]
    edit = next(t for t in calls if t.tool == "Edit")
    assert edit.files == (f"{corpus.root.as_posix()}/src/ledgerly/storage.py",)
    shell = next(t for t in calls if t.tool == "Bash")
    assert shell.text == "Bash pnpm"


def test_claude_code_files_are_read_incrementally(corpus: Corpus) -> None:
    batches, _ = _scan_claude(corpus)
    cursors = {b.cursor.locator: b.cursor for b in batches}
    again, stats = _scan_claude(corpus, cursors)
    assert not [b for b in again if b.turns]
    assert stats.counts["files_unchanged"] >= 2
    path = next(corpus.claude.glob("*/session_b.jsonl"))
    line = claude_line(
        corpus.root, "sess-b", "b9", "user", "2026-10-20T15:00:00Z", "one more thing"
    )
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + '\n{"type": "user", "uuid": "b10", "cwd": "')  # 2nd line incomplete
    more, _ = _scan_claude(corpus, cursors)
    assert [t.text for b in more for t in b.turns] == ["one more thing"]
    path.write_text(path.read_text("utf-8").replace("bun", "deno"), "utf-8")  # rewritten
    reread, stats = _scan_claude(corpus, cursors)
    assert stats.counts["files_reread"] == 1
    assert any("deno" in t.text for b in reread for t in b.turns)


def test_helpers() -> None:
    assert slug("/Users/a.b/c") == "-Users-a-b-c"
    assert inside("/tmp/x/y", Path("/tmp/x"))
    assert not inside("/tmp/xy", Path("/tmp/x"))
    assert not inside("", Path("/tmp"))
    text = "<user_query>keep me</user_query><git_diff_from_branch>drop</git_diff_from_branch>"
    assert clean_user_text(text) == "keep me"
    assert clean_user_text("DOM Path: div.a\nreal words") == "real words"


def _scan_cursor(corpus: Corpus, cursors: dict | None = None) -> tuple[list, ScanStats]:
    stats = ScanStats()
    adapter = CursorAdapter(corpus.cursor_user, corpus.cursor_home)
    return list(adapter.scan(corpus.root, cursors or {}, stats)), stats


def test_composer_transcript_and_legacy_tab_inside_the_root(corpus: Corpus) -> None:
    batches, stats = _scan_cursor(corpus)
    ids = {b.session.external_id for b in batches}
    assert ids == {"comp-adr", "t-1", "tab-tab-1"}
    composer = next(b for b in batches if b.session.external_id == "comp-adr")
    roles = [(t.role, t.kind) for t in composer.turns]
    assert roles == [
        ("user", "text"),
        ("assistant", "text"),
        ("assistant", "tool_call"),
        ("user", "text"),
    ]
    assert composer.turns[0].at is not None
    assert "always deploy on Fridays" not in composer.turns[0].text  # injected skill block
    tool = composer.turns[2]
    assert tool.files == ("web/package.json",)
    assert all("AKIA" not in t.text for t in composer.turns)  # tool result never read
    assert stats.counts["outside_boundary"] >= 2  # other workspace and other transcript folder
    assert stats.counts["unknown_shape"] == 1  # the header without a workspace
    transcript = next(b for b in batches if b.session.external_id == "t-1")
    assert transcript.turns[0].text.startswith("We decided to keep invoices")
    assert "<user_query>" not in transcript.turns[0].text


def test_unchanged_composer_is_skipped(corpus: Corpus) -> None:
    batches, _ = _scan_cursor(corpus)
    cursors = {b.cursor.locator: b.cursor for b in batches}
    again, stats = _scan_cursor(corpus, cursors)
    assert not [b for b in again if b.turns]
    assert stats.counts["files_unchanged"] >= 3


def test_connections_cannot_write(corpus: Corpus) -> None:
    db = corpus.cursor_user / "globalStorage" / "state.vscdb"
    con = connect_ro(db)
    with pytest.raises(sqlite3.OperationalError):
        con.execute("DELETE FROM cursorDiskKV")
    con.close()


def test_transcript_duplicating_a_composer_is_skipped(corpus: Corpus) -> None:
    folder = corpus.cursor_home / "projects" / slug(corpus.root).strip("-") / "agent-transcripts"
    (folder / "comp-adr").mkdir()
    (folder / "comp-adr" / "comp-adr.jsonl").write_text(
        '{"role": "user", "message": {"content": [{"type": "text", "text": "dup"}]}}\n', "utf-8"
    )
    _, stats = _scan_cursor(corpus)
    assert stats.counts["duplicate_of_composer"] == 1


def test_source_files_unchanged(store: MemoryStore, corpus: Corpus, adapters: list) -> None:
    roots = [corpus.claude, corpus.cursor_user, corpus.cursor_home]
    before = snapshot(roots)
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    consolidate(store)
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    after = snapshot(roots)
    assert before.keys() == after.keys()  # no -wal/-shm/journal files created
    for path, (data, mtime) in before.items():
        assert after[path] == (data, mtime), path


def test_disable_with_forget_deletes_the_source(
    store: MemoryStore, corpus: Corpus, adapters: list
) -> None:
    from koku.engine.brain import set_source  # noqa: PLC0415

    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    consolidate(store)
    before = store.counts()["turns"]
    result = set_source(store.env, corpus.root, "cursor", enabled=False, forget=True)
    assert result["rows_dropped"] > 0
    assert store.counts()["turns"] == before - result["rows_dropped"]
    left = store.env.execute("SELECT DISTINCT source FROM mem_sessions").fetchall()
    assert left == [("claude_code",)]
    again = ingest(store.env, corpus.root, adapters, redactor=Redactor())
    assert again["source_not_opted_in:cursor"] == 1


def test_lone_surrogate_line_is_stored_and_the_cursor_moves(
    store: MemoryStore, corpus: Corpus
) -> None:
    path = corpus.claude / slug(corpus.root) / "sess-bad.jsonl"
    good = claude_line(
        corpus.root,
        "sess-bad",
        "b1",
        "user",
        "2026-11-01T10:00:00Z",
        "We chose postgres for the ledger store.",
    )
    # JSON's \ud83d escape decodes to a lone surrogate, which DuckDB refuses as VARCHAR.
    bad = claude_line(
        corpus.root, "sess-bad", "b2", "user", "2026-11-01T10:00:00Z", "cut emoji here"
    ).replace("cut emoji here", "cut emoji \\ud83d here")
    after = claude_line(
        corpus.root,
        "sess-bad",
        "b3",
        "user",
        "2026-11-01T10:00:00Z",
        "Then we added the audit table.",
    )
    path.write_text(f"{good}\n{bad}\n{after}\n", encoding="utf-8")
    counts = ingest(store.env, corpus.root, [ClaudeCodeAdapter(corpus.claude)], redactor=Redactor())
    texts = turn_texts(store, "claude_code")
    assert any("postgres" in t for t in texts)
    assert any("audit table" in t for t in texts)
    assert any("cut emoji � here" in t for t in texts)
    assert not any(k.startswith("source_failed") for k in counts)
    cursor = store.cursors("claude_code")
    entry = next(v for k, v in cursor.items() if k.endswith("sess-bad.jsonl"))
    assert entry.offset == path.stat().st_size


def _transcript(corpus: Corpus) -> Path:
    return next((corpus.cursor_home / "projects").glob("*/agent-transcripts/t-1/t-1.jsonl"))


def _cursor_line(role: str, text: str) -> str:
    return json.dumps({"role": role, "message": {"content": [{"type": "text", "text": text}]}})


def test_cursor_transcript_turns_are_keyed_by_their_place_in_the_file(
    store: MemoryStore, corpus: Corpus
) -> None:
    adapters = [CursorAdapter(corpus.cursor_user, corpus.cursor_home)]
    path = _transcript(corpus)
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    for _ in range(2):  # the same words in two separate reads are two turns
        with path.open("a", encoding="utf-8") as handle:
            handle.write(_cursor_line("user", "continue please with the ledger") + "\n")
        ingest(store.env, corpus.root, adapters, redactor=Redactor())
    texts = turn_texts(store, "cursor")
    assert sum("continue please" in t for t in texts) == 2
    store.env.execute("DELETE FROM mem_cursors")  # read every file again from byte 0
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    assert len(turn_texts(store, "cursor")) == len(texts)  # no duplicates


def test_bubble_completed_after_streaming_is_reread(store: MemoryStore, corpus: Corpus) -> None:
    adapters = [CursorAdapter(corpus.cursor_user, corpus.cursor_home)]
    db = corpus.cursor_user / "globalStorage" / "state.vscdb"
    con = sqlite3.connect(db)
    (raw,) = con.execute("SELECT value FROM cursorDiskKV WHERE key = 'bubbleId:comp-adr:x1'")
    bubble = json.loads(raw[0])
    bubble["text"] = "Partial ans"
    con.execute(
        "UPDATE cursorDiskKV SET value = ? WHERE key = 'bubbleId:comp-adr:x1'",
        [json.dumps(bubble)],
    )
    con.commit()
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    assert "Partial ans" in turn_texts(store, "cursor")
    bubble["text"] = "Partial answer, now complete: use bun for the web build."
    con.execute(
        "UPDATE cursorDiskKV SET value = ? WHERE key = 'bubbleId:comp-adr:x1'",
        [json.dumps(bubble)],
    )
    con.execute("UPDATE composerHeaders SET lastUpdatedAt = lastUpdatedAt + 1000")
    con.commit()
    con.close()
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    texts = turn_texts(store, "cursor")
    assert any("now complete: use bun" in t for t in texts)
    assert "Partial ans" not in texts


def test_forgotten_turn_is_not_restored_by_a_changed_source(
    store: MemoryStore, corpus: Corpus
) -> None:

    adapters = [CursorAdapter(corpus.cursor_user, corpus.cursor_home)]
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    turn_id = str(
        store.env.execute(
            "SELECT id FROM mem_turns WHERE id IN (SELECT id FROM mem_turns) AND text <> '' "
            "AND locator LIKE '%comp-adr:x1%' LIMIT 1"
        ).fetchone()[0]
    )
    decay.forget(store, turn_id, "test")
    db = corpus.cursor_user / "globalStorage" / "state.vscdb"
    con = sqlite3.connect(db)
    (raw,) = con.execute("SELECT value FROM cursorDiskKV WHERE key = 'bubbleId:comp-adr:x1'")
    bubble = json.loads(raw[0])
    bubble["text"] = "edited after it was forgotten"
    con.execute(
        "UPDATE cursorDiskKV SET value = ? WHERE key = 'bubbleId:comp-adr:x1'",
        [json.dumps(bubble)],
    )
    con.execute("UPDATE composerHeaders SET lastUpdatedAt = lastUpdatedAt + 1000")
    con.commit()
    con.close()
    ingest(store.env, corpus.root, adapters, redactor=Redactor())
    row = store.env.execute("SELECT text FROM mem_turns WHERE id = ?", [turn_id]).fetchone()
    assert row is not None
    assert row[0] == ""


def test_cursor_transcript_with_an_ambiguous_folder_name_is_refused(tmp_path: Path) -> None:
    root = (tmp_path / "work" / "proj-x").resolve()
    root.mkdir(parents=True)
    home = tmp_path / "cursor-home"
    folder = home / "projects" / slug(root).strip("-") / "agent-transcripts" / "t-9"
    folder.mkdir(parents=True)
    line = {"role": "user", "message": {"content": [{"type": "text", "text": "plan for x"}]}}
    (folder / "t-9.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    adapter = CursorAdapter(tmp_path / "no-user", home)
    stats = ScanStats()
    assert [b.session.external_id for b in adapter.scan(root, {}, stats)] == ["t-9"]
    (tmp_path / "work" / "proj_x").mkdir()  # another folder that encodes the same way
    assert len(folders_for(slug(root))) == 2
    stats = ScanStats()
    assert list(adapter.scan(root, {}, stats)) == []
    assert stats.counts["ambiguous_folder"] == 1
