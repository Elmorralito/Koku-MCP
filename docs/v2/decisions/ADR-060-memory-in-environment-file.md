# [AI-DRAFT] ADR-060: Memory lives in the environment's encrypted file (schema v4)

**Status:** Accepted (owner confirmed post-M4, 2026-12-26; originally drafted 2026-11-12). Extends ADR-002 and ADR-010.

## Decision
Memory tables (`mem_*`, `03-data-model.md` §2) are added by migration 4 to each environment file.
No new file, key or writer: rotation, purge, snapshots and backups cover memory unchanged. The
global and sealed files are not used by memory.

## Consequences
- An environment file grows with transcript volume (measured: see status review §8). The v1
  1 GB DuckDB memory limit applies.
- A session admitted to two nested environments is stored in each of them (each environment
  ingests what is inside its own root). Keeping it only in the innermost one is not built.
