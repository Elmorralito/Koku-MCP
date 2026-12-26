# [AI-DRAFT] ADR-063: Cursor history is read from SQLite copies, version-tolerantly, and never written

**Status:** Accepted (owner confirmed post-M4, 2026-12-26; originally drafted 2026-11-12).

## Context
Cursor keeps chat and composer history in undocumented SQLite files whose keys and JSON shapes
change between releases (`../01-prior-art.md` §Cursor). A writer (Cursor) may hold the database
open with a WAL.

## Decision
- Open each `state.vscdb` as `file:<path>?mode=ro` with `PRAGMA query_only = 1`. Never
  `immutable=1` on a live file: it ignores the WAL (observed: 252 vs 261 rows on the same
  `store.db`, `../01-prior-art.md` §2.5). A database that cannot be opened is skipped and
  counted (`db_unreadable`); copying the 11 GB global database is not an option.
- Read only known shapes (Cursor 3.29.15, observed 2026-11-12): global `composerHeaders`
  (`composerId`, `lastUpdatedAt`, `value.workspaceIdentifier.uri.fsPath` → the workspace
  folder); global `cursorDiskKV` → `composerData:<id>` (`fullConversationHeadersOnly[]`, or the
  older inline `conversation[]`) and `bubbleId:<composerId>:<bubbleId>` (`type` 1 = user,
  2 = assistant; `text`, never `richText`; tool calls in `toolFormerData{name, params|rawArgs}`,
  whose `result` is never read); agent transcripts
  `~/.cursor/projects/<slug>/agent-transcripts/<id>/<id>.jsonl`; legacy workspace `ItemTable`
  key `workbench.panel.aichat.view.aichat.chatdata`. `aiService.prompts` is not read (prompts
  without answers or times). Workspace `composer.composerData` no longer lists composers in
  3.29, which is why `composerHeaders` is the boundary source.
- Unknown shapes are skipped and counted (`unknown_shape`), never guessed.
- Incremental state: a composer is re-read when its `lastUpdatedAt` changes, from the first
  bubble not yet read; a transcript by byte offset; a legacy tab by the hash of its value.
- The Cursor CLI store (`~/.cursor/chats/<hash>/<chat>/store.db`) is not read: its metadata does
  not reliably name a workspace, so it cannot be fenced to a root (ADR-057).

## Consequences
- A Cursor upgrade that renames keys makes ingestion report `unknown_shape` counts instead of
  silently ingesting the wrong thing; the fixture tests pin the shapes we support.
