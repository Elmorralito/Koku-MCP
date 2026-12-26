# [AI-DRAFT] ADR-055: Pointers are made in the background by a low-cost tier; retrieval stays model-free

**Status:** Accepted (owner confirmed post-M4, 2026-12-26; originally drafted 2026-11-12). Amends v1 overview §6 ("No model
call on the retrieval path") and ADR-005 (tiers).

## Context
The owner wants short "pointers/tips" about the domain and about how they work (preferences,
recurring corrections, open threads, who decided what). Making them needs some inference. v1
promises that no model runs when an agent queries. Prior art splits here: Mem0 and Letta call an
LLM on write and sometimes on read; Zep/Graphiti extracts with an LLM at ingest and retrieves
without one (`../01-prior-art.md`).

## Decision
- Pointers are generated **ahead of time**, in the engine's idle loop, never in a request.
- Tiers, cheapest first: **T0** deterministic cue rules over *user* turns (zero tokens, always on);
  ~~**T2** a local Ollama model~~ (removed, ADR-064);
  **T3a** Claude Haiku 5.5 (now tier `claude`, or `cursor`, ADR-064), off by default, only for episodes whose label the remote gate
  (ADR-020) allows, never for `personal`/`sealed`/`confidential`.
- Budgets: `budget_run` (default 20,000 tokens) and `budget_day` (default 200,000) per environment,
  counted in `mem_budget`; a run stops before the call that would exceed either.
- A pointer is stored only if it cites ≥ 1 turn of the episode it came from, its quoted words
  occur in the cited turns, it is ≤ 280 characters and the redaction scan finds nothing in it.
- The query path (`ctx_recall`, `ctx_pointers`, `ctx_search`) runs no generative model. The only
  model allowed there is the local embedding encoder (ADR-058).

## Amendment (2026-11-12, audit finding S1)
The remote switch is no longer read from `.koku/config.yaml`: a committed or cloned file could
otherwise send transcript text off the machine from the idle loop. T3a now runs only when the
user types `koku pointers run --remote`; the background cycle never passes `remote`. Memory
calls the gate with an empty allow-list, so `personal`, `confidential` and `sealed` episodes are
refused whatever any config lists; only `public` and `internal` can reach Haiku.

## Consequences
- Without a `--remote` run, pointer quality is T0 quality: decisions, preferences and
  corrections stated with explicit cue words. Implicit decisions need a CLI model run (ADR-064).
- Token cost is bounded and visible (`koku memory status`, eval report).
- Because retrieval is mechanical, a pointer that was never generated cannot be found; recall
  falls back to episodes and turns, which are always indexed.

## Amendment (2026-11-18, legacy-item: spike Q4, remote tier)
**Decision:** the owner confirmed the rule unchanged (ADR-072 D6). Transcript-derived text
reaches a model only:
- on an explicit `--remote`;
- through the claude, cursor-agent or copilot CLI (ADR-066);
- when labelled `public` or `internal`.

**What changed:**
- **No escape hatch.** The remote gate's `allow_labels` parameter, which could have let
  `confidential`, `personal` or `sealed` through, is removed from the gate, the three CLI
  clients and the provider factory. The gate now decides through the declared policy
  (`security/policy.py`, ADR-072 D1).
