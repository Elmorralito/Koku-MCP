# Koku — Design Package Index

*v2 (second brain) is current; legacy v1 docs were removed during M0. Paths below are relative to
this `docs/` directory.*

## v2 documents (`v2/`)

| # | File | Contents |
|---|---|---|
| 00 | `v2/00-status-review.md` | v1 as built (phases, gates, MCP surface, invariants, contradictions, pins) and what v2 delivered, tests, live-eval results |
| 01 | `v2/01-prior-art.md` | Mem0/OpenMemory, Letta, Zep/Graphiti, Cognee, Basic Memory, A-MEM, Claude Code/Cursor memory, Supermemory, MemOS, LangMem; Cursor and Claude Code storage formats; unverified claims |
| 02 | `v2/02-overview.md` | What changes, principles, lifecycle, scope, guarantees |
| 03 | `v2/03-data-model.md` | Session, Turn, Episode, Pointer, Preference; valid-from/to; schema v4 tables; evidence and trust for memory |
| 04 | `v2/04-architecture.md` | Components, ingest pipeline, redaction, consolidation and links, vector index, pointer runs, recall |
| 05 | `v2/05-contracts.md` | `ctx_recall`, `ctx_pointers`, `ctx_get` for memory ids; IPC methods; CLI; config |
| 06 | `v2/06-security-and-privacy.md` | New assets, threats, minimization, redaction, hashing, forgetting, residual risks |
| 07 | `v2/07-evaluation.md` | `koku eval --live`: questions, metrics, privacy, limits |
| 08 | `v2/08-service-layer-strategy.md` | Service-layer strategy, inventory, PR sequence, implementation status (historical) |
| 09 | `v2/09-teaching-loop.md` | Part B: the human-triggered teaching loop, candidates, node actions, audit and undo, the loopback UI, research and refinement passes |
| 10 | `v2/10-graph-explorer.md` | Part A: the knowledge graph explorer, its read models, level of detail, explain recall, link/unlink, scale measurements and review |
| 11 | `v2/11-v1-readiness-review.md` | Pre-M0 release readiness review (historical snapshot; superseded in part by M0–M4) |
| 12 | `v2/12-intelligent-workspace-architecture.md` | Implemented M1–M4 architecture: 3-tier vault federation, policy-enveloped plugin membrane, multi-agent AuthZ, 3-tier connectors, consolidated 7-tool MCP contract, and Flight Deck UI |
| 13 | `v2/13-p1-verification-report.md` | P1 verification report for `#12` (security/UI/hook suite), `#13` (cold-start baselines), and `#14` (synthetic paraphrased T0 precision benchmark) |
| 14 | `v2/14-eval-runbook-issue-14.md` | Step-by-step evaluation runbook for `#14` (human-paraphrased eval, T0 pointer labeling, multi-encoder benchmark, `v1.0.0` thresholds) |

## v2 decision records (`v2/decisions/`)

All `Proposed — assumed in owner's absence` (2026-11-12).

| ADR | Decision |
|---|---|
| `v2/decisions/ADR-073-policy-enveloped-plugin-contract.md` | Policy-enveloped contract & plugin architecture superseding ADR-066's hardcoded 3-CLI list |
| `v2/decisions/ADR-055-background-pointer-tier.md` | Pointers made in the background by T0 rules; a CLI model only on `--remote`; retrieval stays model-free |
| `v2/decisions/ADR-072-one-policy-and-retrieval-tuning.md` | One declared policy (every gate, every label, one decision point), its codes-and-counts audit, vendor-token redaction, exact-match extra folders, 365-day retention; recall tuning, warm-up and result cache |
| `v2/decisions/ADR-071-knowledge-graph-explorer.md` | The knowledge graph explorer on the teaching UI's loopback server: on-demand read models, server-side level of detail, long-poll updates, explain recall, link/unlink |
| `v2/decisions/ADR-070-dev-branch-and-release-tags.md` | `dev` integration branch, on-demand `vX.Y.Z-dev.N` pre-releases, merge-commit promotion, `vX.Y.Z` release tags on `main` |
| `v2/decisions/ADR-069-teaching-protocol.md` | A human-triggered teaching protocol for pointers and statements: derived candidates, approved actions, audit and undo, elicitation or CLI/UI approval, loopback UI |
| `v2/decisions/ADR-068-service-layer.md` | A service layer between the transports and the engine's modules; typed method table; event feed; policy seam |
| `v2/decisions/ADR-067-poetry-for-the-python-environment.md` | Poetry manages the development environment (`.venv` in the checkout, `poetry.lock`); the launcher keeps `uv tool install` |
| `v2/decisions/ADR-066-models-only-through-three-clis.md` | *Superseded by ADR-073:* hard guardrail locking models to Claude Code, Cursor, or Copilot CLI |
| `v2/decisions/ADR-065-remove-review-prose-mining-and-v1-eval.md` | Removed the review queue (`ctx_review`), model prose mining and the Phase 0 eval harness |
| `v2/decisions/ADR-064-models-through-claude-or-cursor-cli-only.md` | No local model runtime: model calls go through the Claude Code or Cursor CLI only |
| `v2/decisions/ADR-056-transcript-ingestion-redaction.md` | Transcripts stored as redacted spans plus hashes; tool results and thinking never stored |
| `v2/decisions/ADR-057-environment-boundary.md` | Boundary = root ∩ opted-in sources ∖ sealed; opt-in only through the CLI into the encrypted file |
| `v2/decisions/ADR-058-vector-retrieval.md` | Vectors as the main ranking signal (hashing or BGE-M3, int8, exact cosine), keyword fallback, trust and sufficiency |
| `v2/decisions/ADR-059-forgetting-decay-contradiction.md` | Decay by half-life, supersession of contradicting pointers, explicit forgetting with tombstones |
| `v2/decisions/ADR-060-memory-in-environment-file.md` | Memory lives in the environment's encrypted file (schema v4) |
| `v2/decisions/ADR-061-memory-tools.md` | Two read-only MCP tools; every write/admin action is CLI-only |
| `v2/decisions/ADR-062-test-quarantine-and-live-eval.md` | v1 tests quarantined; live eval local-only; YAML lists indented |
| `v2/decisions/ADR-063-cursor-storage-parsing.md` | Cursor stores read `mode=ro` + `query_only`, version-tolerant, never written |

## v2 reading paths

- **Owner returning (15 min):** `v2/00-status-review.md` §1, §7, §9 → `v2/02-overview.md` → the ADR table above.
- **Security reviewer:** `v2/06` → `ADR-073`, `ADR-072`, `ADR-056`, `ADR-057`, `ADR-061`, `ADR-063` → `v2/12-intelligent-workspace-architecture.md` §3.
- **Engineer:** `v2/12` → `v2/02` → `v2/03` → `v2/04` → `v2/05` → ADRs.

## Older archive (obsolete, kept for history)

| File | Note |
|---|---|
| `archive/ctxgraph-scaffold-OBSOLETE.zip` | Early scaffold (DuckDB 1.4.4, chunk schema); superseded |
| `archive/SCHEMA-early-proposal-OBSOLETE.md` | First schema proposal |

> Legacy `docs/archive/v1/` design documents and ADRs (ADR-001–ADR-054) were removed during M0.

## Post-M4 open items

Tracked as prioritized GitHub issues (`#12`–`#20`; `#11` / `v0.1.0`, `#15` decisions, and `#16` / `R2-04` closed):

- **P1 — Verification, perf & eval:** Security sign-off / P1 QA / Cursor checks (`#12`), cold-start `< 1500 ms` & `KOKU_PERF=1` baselines (`#13`), and human-paraphrased eval set & T0 precision (`#14`).
- **P2 — Hardening & UX:** Presidio/gitleaks evaluation `R2-01` (`#17`) and graph explorer / teaching-loop limits (`#18`).
- **P3 — Deferred:** DuckDB `vss`/HNSW evaluation (`#19`, closed via PR #31) and GitHub Copilot re-enabled (`#20`, validated against `1.0.129`).

*Resolved platform decisions (`#15`, 2026-12-26):* Spike Q6 = personal tool / team pilot via GitHub Releases + `npx`; Q5 = preferences stay in project environment labelled `personal`; Q8 = v1 G1–G4 replaced by `#12`–`#14`; PyPI publishing deferred past `v1.0.0`.
