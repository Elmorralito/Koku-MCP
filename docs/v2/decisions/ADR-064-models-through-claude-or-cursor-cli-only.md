# [AI-DRAFT] ADR-064: Models run only through the Claude Code or Cursor CLI; no Ollama

**Status:** Accepted (owner, 2026-11-12). Supersedes the local tiers of ADR-005 (T1/T2 Ollama)
for v2 and amends ADR-055.

## Context
v1 planned local inference through Ollama (T1/T2) with a remote tier (T3) behind a sensitivity
gate. On the owner's machine no Ollama is installed, the T2 pointer tier never ran, and the
owner already pays for and is signed in to Claude Code and Cursor. Keeping a third model
runtime added a client, a dependency, tier names and tests for a path nobody uses.

## Decision
- koku runs no model itself. Every model call (prose mining, the evaluator of another
  family, model-written pointers) goes through the **Claude Code CLI** (`claude -p`) or the
  **Cursor CLI** (`cursor-agent -p`), with the account and models the user already has there
  (ADR-015 transport: prompt on stdin, tools off, isolated working directory).
- Providers are `claude` and `cursor`; the `ollama` provider, `mining/ollama.py` and the `ollama`
  dependency are removed.
- Pointer tiers are `T0` (rules, zero tokens, always on), `claude` (default model Claude Haiku
  5.5) and `cursor` (the model named in `memory.pointers.model`).
- Both CLIs send text off the machine, so every model call is **remote**: it passes the gate
  (ADR-020), needs an explicit `--remote` from the user (`koku mine --prose --remote`,
  `koku pointers run --remote`), and memory never sends `personal`, `confidential` or `sealed`
  episodes (ADR-055 amendment). The background cycle stays T0-only.
- Embeddings are not a model call in this sense: the local hashing encoder (default) or BGE-M3
  through sentence-transformers (opt-in) still run on the machine (ADR-058).

## Consequences
- No local generative model: without `--remote`, pointers and prose statements come from
  deterministic rules only.
- Prose mining defaults to `--provider claude`; the evaluator defaults to `cursor`, so the two
  are of different families by default (ADR-042).
- `T2`/`T3a` tier names are gone; a config that still says `T2` or `T3a` falls back to `T0`.
