# [AI-DRAFT] ADR-057: The environment boundary is the opted-in sources plus sealed domains

**Status:** Accepted (owner confirmed post-M4, 2026-12-26; originally drafted 2026-11-12). Extends ADR-048 (Me node) and
ADR-023 (one registration serves every project).

## Context
"Fenced to a boundary the user defines" needs a definition the engine can check for every row.
Claude Code and Cursor keep sessions for every project on the machine, including personal ones and
other clients'. A repository's `.koku/config.yaml` travels with clones, so it cannot be where
consent lives.

## Decision
- An environment's boundary = its **root** (v1) ∩ the **sources the user opted in** for it ∖ its
  **sealed domains**.
- **Opt-in** is per environment and per source kind (`claude_code`, `cursor`), made only with
  `koku sources enable …`, stored in the encrypted environment file (`mem_sources`), with the
  time and root at opt-in. No config key, MCP tool, hook or environment variable can opt in.
- **Admission** is checked per session (per line for Claude Code): Claude Code — the line's
  `cwd` is the root or inside it (the encoded project-folder name is only a pre-filter); Cursor
  composer — the workspace folder in `composerHeaders.value.workspaceIdentifier` is inside the
  root; Cursor agent transcript — its project slug equals the root's slug exactly (slugs are
  lossy: a subfolder or a sibling with a dash cannot be told apart, so neither is admitted);
  Cursor legacy chat tab — the workspace's `workspace.json` folder is inside the root. The
  Cursor CLI store (`~/.cursor/chats/*/store.db`) is not read in v2.0. Anything else is skipped
  and counted as `outside_boundary`.
- **Sealed** domains (v1) and the Me environment are never written by ingestion.
- `koku sources disable X` stops reading; `--forget` deletes that source's rows.
- Preferences and working-pattern pointers are personal data about the user: label `personal`,
  served only through `ctx_recall`/`ctx_pointers`, never pushed by hooks or sent to a remote
  tier. They live in the project environment, not the Me node, because ADR-048 keeps the Me node
  hand-written and model-free.

## Amendment (2026-11-12, audit finding S6)
A Cursor project folder name is a lossy encoding of its path (`/x/proj_x`, `/x/proj.x` and
`/x/proj/x` all encode like `/x/proj-x`). An exact name match is no longer enough: the adapter
walks the file system for every existing folder the name can stand for and admits the
transcripts only when all of them are inside the root (`ambiguous_folder` is counted otherwise).

## Consequences
- A session started in a parent folder of the root (`~/code`) is not admitted to a project
  environment even if it edited files there. The user can register that parent as its own
  environment.
- One machine with many projects needs one opt-in per environment; that friction is intended.

## Amendment (2026-11-18, legacy-item: spike Q5, boundary)
**Decision:** the owner chose extra folders, per machine (ADR-072 D4).
- **How they are kept.** `koku policy boundary add|remove|list FOLDER` stores extra folders
  in this machine's encrypted registry. Never in the committed `.koku/config.yaml`, so a
  cloned repository cannot widen what is read.
- **Exact match.** A session is admitted when its folder is the root or below it, or
  **exactly** an extra folder. An extra folder is usually a parent, and "below it" would admit
  every sibling project.
- **Another environment's root.** A folder that is, or lies inside, another environment's root
  is refused, because its sessions belong to that environment.

**Retention, open question 7.** The owner chose a 365-day maximum age (ADR-072 D5).
- A committed config may only lengthen it.
- Shortening it or turning it off is `koku policy retention`, on this machine.
