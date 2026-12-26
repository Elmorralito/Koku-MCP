# [AI-DRAFT] ADR-061: Two read-only MCP tools for memory; every write and admin action stays on the CLI

**Status:** Accepted (owner confirmed post-M4, 2026-12-26; originally drafted 2026-11-12). Extends ADR-019 (contract surface).

## Decision
- Add `ctx_recall` and `ctx_pointers` (read-only, `readOnlyHint`), and let `ctx_get` accept memory
  ids (`05-contracts.md` §1). Parameter names follow the code's existing style (`budget`, ids as
  `statement_id` for `ctx_get` for backwards compatibility).
- Opt-in, ingest, pointer runs, forget, verify and eval are CLI/IPC-admin only.
- `ctx_record` is unchanged; recorded items still go through ADR-037/045.

## Consequences
- An agent can read memory but cannot change what is remembered except through `ctx_record`'s
  existing review path. Forgetting needs the user at a terminal.
