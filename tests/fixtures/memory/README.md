# Synthetic memory fixtures (ADR-062)

Everything here is invented for tests. No line comes from a real transcript.

- `claude_code/*.jsonl.tmpl`: lines shaped like Claude Code 2.1.3xx session files
  (`type`, `uuid`, `sessionId`, `timestamp`, `cwd`, `gitBranch`, `message.content` blocks).
- `cursor/agent_transcript.jsonl.tmpl`: lines shaped like `~/.cursor/projects/<slug>/agent-transcripts/`.
- `cursor/composers.json`: rows for a `globalStorage/state.vscdb` (`composerHeaders`,
  `cursorDiskKV` keys `composerData:<id>` and `bubbleId:<id>:<bubble>`), Cursor 3.29 shapes.
- `cursor/legacy_chatdata.json`: a workspace `ItemTable` value for
  `workbench.panel.aichat.view.aichat.chatdata`.

Placeholders are filled by `tests/support.py`: `{ROOT}` (the environment root), `{OUTSIDE}` (a
folder outside it) and `{SECRET_*}` (fake credentials and personal data assembled at run time so
the repository's secret scanners never see a literal one). The security tests assert that none
of the `{SECRET_*}` values reaches the database, a log or a pointer.
