# [AI-DRAFT] koku — Design Package Index

*v2 (second brain) is current; v1 (build cache of business context) is archived unchanged under
`archive/v1/` and still applies wherever v2 does not say otherwise. All documents await human
review. Paths below are relative to this `docs/` directory. Code comments written before v2 cite
`docs/v1/...`; those files now live under `docs/archive/v1/...`.*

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
| 08 | `v2/08-service-layer-strategy.md` | legacy-item: service-layer strategy, inventory, PR sequence, implementation status |
| 09 | `v2/09-teaching-loop.md` | legacy-item Part B: the human-triggered teaching loop, candidates, node actions, audit and undo, the loopback UI, research and refinement passes |
| 10 | `v2/10-graph-explorer.md` | legacy-item Part A: the knowledge graph explorer, its read models, level of detail, explain recall, link/unlink, scale measurements and review |
| 11 | `v2/11-v1-readiness-review.md` | legacy-item: release readiness of `dev` against the spike, blockers to the first tag, owner decisions, release checklist |

## v2 decision records (`v2/decisions/`)

All `Proposed — assumed in owner's absence` (2026-11-12).

| ADR | Decision |
|---|---|
| `v2/decisions/ADR-055-background-pointer-tier.md` | Pointers made in the background by T0 rules; a CLI model only on `--remote`; retrieval stays model-free |
| `v2/decisions/ADR-072-one-policy-and-retrieval-tuning.md` | One declared policy (every gate, every label, one decision point), its codes-and-counts audit, vendor-token redaction, exact-match extra folders, 365-day retention; recall tuning, warm-up and result cache |
| `v2/decisions/ADR-071-knowledge-graph-explorer.md` | The knowledge graph explorer on the teaching UI's loopback server: on-demand read models, server-side level of detail, long-poll updates, explain recall, link/unlink |
| `v2/decisions/ADR-070-dev-branch-and-release-tags.md` | `dev` integration branch, on-demand `vX.Y.Z-dev.N` pre-releases, merge-commit promotion, `vX.Y.Z` release tags on `main` |
| `v2/decisions/ADR-069-teaching-protocol.md` | A human-triggered teaching protocol for pointers and statements: derived candidates, approved actions, audit and undo, elicitation or CLI/UI approval, loopback UI |
| `v2/decisions/ADR-068-service-layer.md` | A service layer between the transports and the engine's modules; typed method table; event feed; policy seam |
| `v2/decisions/ADR-067-poetry-for-the-python-environment.md` | Poetry manages the development environment (`.venv` in the checkout, `poetry.lock`); the launcher keeps `uv tool install` |
| `v2/decisions/ADR-066-models-only-through-three-clis.md` | Hard guardrail: models only through the Claude Code, Cursor or Copilot CLI; no other model or agent |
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
- **Security reviewer:** `v2/06` → ADR-056, ADR-057, ADR-061, ADR-063 → `archive/v1/12`.
- **Engineer:** `v2/02` → `v2/03` → `v2/04` → `v2/05` → ADRs.

## v1 documents (archived, `archive/v1/`)

| # | File | Title | Contents | Size |
|---|---|---|---|---|
| 00 | `archive/v1/00-overview.md` | ctxgraph v1.0 — Overview | Problem, definition, lifecycle, glossary, architecture, guarantees, scope, deliverables, changes, metrics, risks, decisions, reading order | 17 KB |
| 01 | `archive/v1/01-validation-matrix.md` | Validation Matrix — decisions D1–D18 | Decisions D1–D18 with status, evidence, source, date, confidence; unverified claims; method | 11 KB |
| 03 | `archive/v1/03-data-model.md` | Data Model — minimum core and extensions | Core and extensions, statement types/statuses, edges by layer, tables, worked records, identity resolution, normalization | 13 KB |
| 04 | `archive/v1/04-architecture.md` | System Architecture — ctxgraph v1.0 | Components, flows, IPC/MCP contracts, file layout, keys, idle, failure modes, observability, upgrades, Phase-1 subset, plan spec, hooks, example, scheduling/resources/platforms | 16 KB |
| 05 | `archive/v1/05-tech-stack.md` | Technology Stack — v1.0 | Pinned versions, licenses, rejected alternatives, dependency manifest | 5 KB |
| 06 | `archive/v1/06-stress-retest.md` | Stress Re-test (on paper) — refined v1.0 design | 28 stress, adversarial and temporal cases re-run on paper | 5 KB |
| 07 | `archive/v1/07-risks-and-open-questions.md` | Risks and Open Questions — v1.0 | Risk register R-01…R-18, changed decisions, where the design exceeds intent, open questions | 6 KB |
| 08 | `archive/v1/08-roadmap.md` | Roadmap — phases, gates, stop conditions | Phases 0–4, gates G0–G4, stop conditions, metrics, phase dependencies | 6 KB |
| 09 | `archive/v1/09-setup-and-configuration.md` | Setup and Configuration — v1.0 | Setup flow, environment templates, configuration reference, validation | 4 KB |
| 10 | `archive/v1/10-contracts.md` | Contracts — MCP tools, response envelope, IPC | MCP tools and pack schema, map resource, multi-round-trip confirmations, IPC, hook contract | 5 KB |
| 11 | `archive/v1/11-skill-cli-and-plugin.md` | Skill, CLI and Plugin — v1.0 | Skill outline, CLI, plugin layout and distribution | 3 KB |
| 12 | `archive/v1/12-security-and-privacy.md` | Security and Privacy — v1.0 | Threat model, data handling, secrets, hardening, audit | 3 KB |
| 13 | `archive/v1/13-evaluation-plan.md` | Evaluation Plan — v1.0 | Eval set spec, metric definitions, harness | 3 KB |
| 14 | `archive/v1/14-operations-runbook.md` | Operations Runbook — v1.0 | Install, operation, upgrade, backup/restore, troubleshooting, uninstall | 2 KB |
| 15 | `archive/v1/15-business-case.md` | Business Case — v1.0 | Value hypothesis, cost of ownership, personas, adoption, kill criteria, alternatives | 2 KB |
| 16 | `archive/v1/16-gap-analysis.md` | Completeness Review and Gap Analysis — v1.0 | Completeness check, 23 gaps with mitigations, caveats, residual items, second review | 6 KB |
| 17 | `archive/v1/17-extraction-prompts-and-schemas.md` | Extraction Prompts and Output Schemas (item 1) | Extractor and evaluator prompts, ExtractionResult schema, repair and rejection rules, versioning | 7 KB |
| 18 | `archive/v1/18-query-plan-library.md` | Query Plan Library (item 2) | All six query plans, declarative | 3 KB |
| 19 | `archive/v1/19-mining-rule-templates.md` | Mining Rule Templates per Environment Kind (item 3) | Default mining rules for repo, analysis folder, personal folder, workspace | 3 KB |
| 20 | `archive/v1/20-resolver-adapters.md` | Resolver Adapter Specifications (item 4) | Resolver adapters: anchors, change signals, replay, version pins, failure modes | 3 KB |
| 21 | `archive/v1/21-test-corpus-spec.md` | Synthetic Bilingual Test Corpus (item 5) | Synthetic bilingual test corpus with planted phenomena and manifest | 2 KB |
| 22 | `archive/v1/22-testing-strategy.md` | Testing Strategy (item 6) | Test layers, CI rules, coverage targets | 2 KB |
| 23 | `archive/v1/23-error-taxonomy.md` | Error Taxonomy (item 7) | Error codes CTX-*, meanings, agent/user behavior | 2 KB |
| 24 | `archive/v1/24-reference-hardware.md` | Reference Hardware for Gates (item 8) | Reference hardware profiles A/B and measurement rules | 715 B |
| 25 | `archive/v1/25-repository-layout-and-standards.md` | Repository Layout and Contribution Standards (item 9) | Repository layout, module boundaries, standards | 2 KB |
| 26 | `archive/v1/26-SKILL.md` | Skill: ctxgraph | The Skill text (SKILL.md) as the agent will read it | 3 KB |
| 27 | `archive/v1/27-review-digest-ux.md` | Review Digest UX (item 11) | Review digest item anatomy, severity budget, channels, learning loop | 2 KB |
| 28 | `archive/v1/28-effort-and-timeline.md` | Effort and Timeline Sizing (item 12) | Engineer-week ranges per phase and suggested calendar | 1 KB |
| 29 | `archive/v1/29-owner-decision-briefs.md` | Owner Decision Briefs — Q1, Q2, Q5 (item 13) | Decision briefs for Q1, Q2, Q5 with recommendations | 2 KB |
| 30 | `archive/v1/30-legal-review-checklist.md` | Legal Review Checklist (item 14) | Legal review checklist for counsel | 2 KB |
| 31 | `archive/v1/31-key-loss-and-recovery.md` | Key-Loss Policy and Recovery (item 15) | Key-loss policy: recovery key, export, rotation, failure table | 1 KB |
| 32 | `archive/v1/32-backup-restore-and-dr-tests.md` | Backup/Restore and Disaster-Recovery Tests (item 16) | Backup/restore and DR test scenarios | 1 KB |
| 33 | `archive/v1/33-change-control.md` | Package Change Control (item 17) | Versioning and change control of the package | 672 B |
| 34 | `archive/v1/34-capacity-model.md` | Capacity Model (item 18) — estimates to be measured in Phase 1 | Capacity estimates per 10k/100k statements | 972 B |
| 35 | `archive/v1/35-telemetry.md` | Telemetry (item 19) | Telemetry: local-only in v1.0 | 436 B |
| 36 | `archive/v1/36-locales.md` | Locales Beyond es/en (item 20) | Adding locales beyond es/en | 587 B |
| 37 | `archive/v1/37-user-stories.md` | User Stories with Acceptance Criteria (item 21) | User stories with acceptance criteria | 1 KB |
| 38 | `archive/v1/38-naming.md` | Naming (item 22) | Naming and collision checks | 414 B |
| 39 | `archive/v1/39-edge-lifecycle.md` | Edge Lifecycle (item 23) | Edge lifecycle by layer | 1 KB |
| — | `archive/v1/CHANGELOG.md` | Design package changelog | draft history | 1 KB |

## v1 decision records (`archive/v1/02-decisions/`)

| File | Decision | Size |
|---|---|---|
| `archive/v1/02-decisions/ADR-001-language.md` | ADR-001: Implementation language — Python 3.12, single language for v1.0 | 2 KB |
| `archive/v1/02-decisions/ADR-002-storage-duckdb-2.md` | ADR-002: Storage — DuckDB 2.0.x, one encrypted file per environment | 2 KB |
| `archive/v1/02-decisions/ADR-003-graph-queries.md` | ADR-003: Graph queries — recursive CTEs over an edge table; no graph engine | 914 B |
| `archive/v1/02-decisions/ADR-004-indexing.md` | ADR-004: Indexing — few ART indexes, physical ordering, precomputed adjacency | 1 KB |
| `archive/v1/02-decisions/ADR-005-local-inference-tiers.md` | ADR-005: Local inference tiers and model shortlist | 4 KB |
| `archive/v1/02-decisions/ADR-006-integration-form.md` | ADR-006: Integration form — user-level engine + stdio MCP shim + Skill + hooks + CLI + plugin | 1 KB |
| `archive/v1/02-decisions/ADR-007-evidence-modes.md` | ADR-007: Evidence modes — reference (default) and preserve (opt-in) | 1 KB |
| `archive/v1/02-decisions/ADR-008-trust-calculation.md` | ADR-008: One trust calculation | 2 KB |
| `archive/v1/02-decisions/ADR-009-sufficiency-calculation.md` | ADR-009: One sufficiency calculation | 1 KB |
| `archive/v1/02-decisions/ADR-010-minimum-core.md` | ADR-010: Minimum core schema vs extensions | 2 KB |
| `archive/v1/02-decisions/ADR-011-naming.md` | ADR-011: Naming — product and package `koku`, MCP tools keep `ctx_` | 2 KB |
| `archive/v1/02-decisions/ADR-012-utc-timestamps.md` | ADR-012: Timestamps are UTC `TIMESTAMP`; the offset lives in provenance | 1 KB |
| `archive/v1/02-decisions/ADR-013-phase-1-runtime.md` | ADR-013: Phase 1 runtime — foreground engine, polling watcher, lexical search, coded plan steps | 3 KB |
| `archive/v1/02-decisions/ADR-014-phase-2-start-with-g1-open.md` | ADR-014: Start Phase 2 with G1 partly signed | 4 KB |
| `archive/v1/02-decisions/ADR-015-cli-transport-for-t3-mining.md` | ADR-015: CLI transport for T3 mining — Claude Code default, Cursor CLI optional | 4 KB |
| `archive/v1/02-decisions/ADR-016-phase-0-eval-set.md` | ADR-016: Phase 0 eval sets live with their environments; agents draft, the owner reviews | 4 KB |
| `archive/v1/02-decisions/ADR-017-phase-1-concepts-rules-constraints.md` | ADR-017: Phase 1 mines concepts, rules and constraints from parse rules | 3 KB |
| `archive/v1/02-decisions/ADR-018-query-walk-budget-and-sessions.md` | ADR-018: The plan walk stays in Python; packs count what they render; sessions wait | 2 KB |
| `archive/v1/02-decisions/ADR-019-phase-1-contract-surface.md` | ADR-019: Phase 1 ships the contract the code implements | 3 KB |
| `archive/v1/02-decisions/ADR-020-cli-secrets-and-remote-gate.md` | ADR-020: CLI prompts stay off argv, and T3 is gated before it runs | 2 KB |
| `archive/v1/02-decisions/ADR-021-npx-launcher.md` | ADR-021: Install with npx through a dependency-free launcher | 4 KB |
| `archive/v1/02-decisions/ADR-022-scan-ignore-rules-and-responsive-mining.md` | ADR-022: The scan follows git's ignore rules, and mining stays responsive on a large repository | 4 KB |
| `archive/v1/02-decisions/ADR-023-login-service-and-user-scope.md` | ADR-023: The engine can run as a login service, and one registration serves every project | 3 KB |
| `archive/v1/02-decisions/ADR-024-training-sets-and-held-out-gates.md` | ADR-024: The reviewed eval sets train the MCP; gates are scored on a held-out set | 3 KB |
| `archive/v1/02-decisions/ADR-025-durable-identity-recovery-key-and-key-rotation.md` | ADR-025: Environments keep a durable identity, and keys rotate and recover | 8 KB |
| `archive/v1/02-decisions/ADR-026-facts-per-file-cap.md` | ADR-026: A file yields at most a set number of facts; a file that is cut is queued for review | 3 KB |
| `archive/v1/02-decisions/ADR-031-generic-hub-roots.md` | ADR-031: A glossary term defined as everything is a root concept; `concepts.roots` and `keep` override | 2 KB |
| `archive/v1/02-decisions/ADR-032-prose-extraction-persistence.md` | ADR-032: A checked model extraction is stored as an `ai_draft` statement; sections, role and type mapping, cache, `koku mine --prose` | 4 KB |
| `archive/v1/02-decisions/ADR-033-name-matched-code-anchors.md` | ADR-033: `modify` reaches a code anchor's rules through the concepts its name states | 2 KB |
| `archive/v1/02-decisions/ADR-034-search-index-keeps-every-word.md` | ADR-034: the full-text index keeps every word and every number | 2 KB |
| `archive/v1/02-decisions/ADR-035-unstated-download-origin.md` | ADR-035: a table that says it was downloaded but names no origin is unverified | 2 KB |
| `archive/v1/02-decisions/ADR-036-config-leaf-siblings.md` | ADR-036: a matched config leaf brings the other leaves of its array element | 1 KB |
| `archive/v1/02-decisions/ADR-037-session-memory-for-compaction.md` | ADR-037: session items, claimed by transcript at PreCompact, restored at SessionStart | 3 KB |
| `archive/v1/02-decisions/ADR-038-prose-section-siblings-and-index-in-step.md` | ADR-038: a matched prose statement brings its section; the index keeps in step with a prose pass | 2 KB |
| `archive/v1/02-decisions/ADR-040-cited-files-bring-their-section.md` | ADR-040: a file a document cites brings its section, and a draft is delivered as a draft | 3 KB |
| `archive/v1/02-decisions/ADR-041-confirmations-and-rule-graduation.md` | ADR-041: confirmations, the digest and rule graduation | 4 KB |
| `archive/v1/02-decisions/ADR-042-evaluator-of-another-family.md` | ADR-042: an evaluator of another family checks the guardrail types | 3 KB |
| `archive/v1/02-decisions/ADR-043-values-derivations-and-origins.md` | ADR-043: values, derivations and translations as one origin | 4 KB |
| `archive/v1/02-decisions/ADR-048-me-node.md` | ADR-048: the Me node, opt-in and sealed | 3 KB |
| `archive/v1/02-decisions/ADR-049-senses.md` | ADR-049: senses, one term with several meanings | 3 KB |
| `archive/v1/02-decisions/ADR-050-compare-and-assess.md` | ADR-050: the compare and assess plans | 4 KB |
| `archive/v1/02-decisions/ADR-051-remote-resolvers.md` | ADR-051: remote sources through the user's connectors | 4 KB |
| `archive/v1/02-decisions/ADR-052-preserve-mode.md` | ADR-052: preserve mode, encrypted copies of mined files | 3 KB |
| `archive/v1/02-decisions/ADR-053-os-download-origin.md` | ADR-053: OS download origin names the origin of a downloaded table | 3 KB |
| `archive/v1/02-decisions/ADR-054-record-and-replay.md` | ADR-054: record and replay queries, and say why a pack changed | 3 KB |
| `archive/v1/02-decisions/ADR-047-claude-code-plugin.md` | ADR-047: the Claude Code plugin, generated from code | 2 KB |
| `archive/v1/02-decisions/ADR-046-pre-edit-push-and-delivered-set.md` | ADR-046: pre-edit push, delivered set, prompt fallback | 3 KB |
| `archive/v1/02-decisions/ADR-045-promotion-of-session-decisions.md` | ADR-045: promoting a session's decisions and pinned items | 3 KB |
| `archive/v1/02-decisions/ADR-044-documents-and-personal-data-labels.md` | ADR-044: PDF, Word, PowerPoint through Docling; personal-data labels through Presidio | 3 KB |
| `archive/v1/02-decisions/ADR-039-implemented-in-from-cited-paths.md` | ADR-039: `implemented_in` is written from the code paths a document cites | 3 KB |
| `archive/v1/02-decisions/ADR-030-reported-claims.md` | ADR-030: A value that credits a named origin is that origin's unverified claim | 2 KB |
| `archive/v1/02-decisions/ADR-029-table-row-siblings.md` | ADR-029: A matched table cell brings the other cells of its row; text matches keep search order | 2 KB |
| `archive/v1/02-decisions/ADR-028-oversized-statement-cut-and-multi-hit-why.md` | ADR-028: An oversized best match is delivered cut, and `why` seeds from three hits | 2 KB |
| `archive/v1/02-decisions/ADR-027-insight-statement-type.md` | ADR-027: Recorded knowledge is its own statement type, `insight`, read by `define` and `why` | 2 KB |

## v1 diagrams (`archive/v1/diagrams/`)

| Diagram | Files | Contents |
|---|---|---|
| ctxgraph-flow | `.mmd`, `.dot`, `.png`, `.svg` | End-to-end flow: setup → mining → checks → store → serve → record → recheck |
| ctxgraph-graph-model | `.mmd`, `.dot`, `.png`, `.svg` | Node kinds and edge types by construction layer, with traversal rules |

The `.mmd` is the source of truth and renders in any Mermaid viewer; `.png`/`.svg` are rendered
from the companion `.dot` (headless Chromium is unavailable for mermaid-cli here: `dot -Tsvg
file.dot -o file.svg`, `dot -Tpng -Gdpi=96 file.dot -o file.png`). The `.dot` is a hand-kept
equivalent, not an automated conversion — update both the `.mmd` and the `.dot` together and
re-render when either diagram's content changes.

## Older archive (obsolete, kept for history)

| File | Note |
|---|---|
| `archive/ctxgraph-scaffold-OBSOLETE.zip` | Early scaffold (DuckDB 1.4.4, chunk schema); superseded |
| `archive/SCHEMA-early-proposal-OBSOLETE.md` | First schema proposal |

## v1 reading paths

- **Decision maker (20 min):** 00 → 15 → 28 → 29 → 08 (gates, stop conditions).
- **Architect / engineer (half day):** 00 → 01 → ADRs → 03 → 04 → 10 → 17 → 18 → 19 → 20 → 25 → 22 → 23.
- **Security reviewer:** 12 → 31 → 32 → 30 → 04 §5–§10 → 07 (R-08, R-09, R-16).
- **Evaluator / QA:** 13 → 21 → 22 → 24 → 06 → 08.
- **Pilot user:** 26 (Skill) → 27 (digest) → 09 (setup) → 14 (runbook).

## Status of open items

Owner decisions: Q1, Q5 (briefs in 29); Q2 answered 2026-10-30 (ADR-016). Gate verifications: DuckDB 2.0 features (G1), PreToolUse context injection (G3). Legal: checklist 30. Hardware profiles in 24 to be replaced by actual machines.
