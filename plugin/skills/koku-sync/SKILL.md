---
name: koku-sync
description: >
  Tier-2 host-mediated external sync for koku-mcp. Use when fetching updated GitHub, Jira,
  Linear, Confluence, or Slack items through your host connector and sharing via sync_ingest.
---

# koku-sync (Tier-2 External Connector Sync)

When your host (Claude, Cursor, Gemini CLI, Antigravity, or Copilot) has native access to
GitHub, Jira, Linear, Confluence, or Slack, use this workflow to synchronize updates into the
active local `koku` project vault so every other local agent shares the same project board.

## Workflow

1. **Fetch updates** using your host's native connector (issues, PRs, tickets, or threads).
2. **Map each item** to the normalized schema using its **immutable provider ID** as `external_uid`
   (never a mutable issue key or URL alone):
   - GitHub: `external_uid = "gh_node:<node_id>"`, `display_uri = "github://<owner>/<repo>#<num>"`
   - Jira: `external_uid = "jira_id:<numeric_id>"`, `display_uri = "jira://<KEY-123>"`
   - Linear: `external_uid = "lin_id:<uuid>"`, `display_uri = "linear://<TEAM-42>"`
   - Slack: `external_uid = "slack_ts:<channel>:<ts>"`, `display_uri = "slack://<channel>/<ts>"`
3. **Call `sync_ingest(provider, project_id, items=[...])`** with fields:
   `{external_uid, display_uri, kind, title, body, status, etag, updated_at}`.
4. **Source of Truth:** `koku` scrubs all titles/bodies through `Redactor`, suppresses unchanged
   echoes via `content_hash`, updates remote-owned fields (`title`, `status`, `display_uri`), and
   preserves local stage assignments, priorities, and step breakdowns.

## Guardrails

- Never copy raw tokens, passwords, or private keys into `sync_ingest` payloads.
- Never sync data across different Workspace Profiles; verify the active `project_id` via
  `orch_board` first.
