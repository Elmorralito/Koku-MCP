# [AI-DRAFT] Architecture v2

*Extends `../archive/v1/04-architecture.md`. The process model is unchanged: one engine per OS
user, sole writer of every DuckDB file; a stdio MCP shim per agent session that imports nothing
heavy; a CLI; hooks that never block.*

## 1. Components

```
┌─ Claude Code / Cursor / any MCP client ──────────────────────────────┐
│  MCP client ──stdio──▶ koku-shim (no DuckDB, no ML imports)        │
└──────────────────────────────────┬───────────────────────────────────┘
                                   ▼ Unix socket 0600, JSON-RPC (api_version 1)
┌─ koku engine (user-level service) ──────────────────────────────────┐
│ v1: registry · keys · storage · watchers · mining · graph · retrieval │
│     · review · resolvers · security                                   │
│ v2: sources/   claude_code.py · cursor.py · base.py                   │
│     redact/    patterns.py · redactor.py                              │
│     memory/    store.py · ingest.py · consolidate.py · link.py        │
│                · decay.py · recall.py · ids.py · settings.py · text.py│
│     vector/    embed.py (Embedder protocol, hashing encoder) · index  │
│     pointers/  rules.py (T0) · generator.py (budget, tiers)           │
│     mining/    embedder_bge.py · pointer_model.py (model clients only │
│                live here, docs/archive/v1/25)                                 │
└───────────────────────────────────────────────────────────────────────┘
```

Inside the engine, a service layer sits between the transports and these modules (ADR-068):

```
transports      shim/ · cli/ · engine/ipc.py · engine/daemon.py
contracts       contracts/  METHODS (wire name, service, verb, client method, admin) · Event
services        services/   environment · keys · me · knowledge · recall · session · ingest
                            · pointer · preserve · remote · scheduler · policy (façade)
                  shared:   runtime (one RLock, idle clock, dirty set) · handles (registry,
                            open-file LRU, blobs) · encoders · events (ring + long poll)
domain          memory/ · pointers/ · retrieval/ · graph/ · redact/ · security/ · engine/*.py
infrastructure  storage/ · sources/ · vector/ · mining/ · resolvers/
                  storage/environment.py  EnvironmentFile: the file engine (attach, migrate,
                            transaction + on_commit, checkpoint, copy, relocation, BM25 upkeep)
                  storage/repos/  one repository per aggregate: assets · statements · concepts
                            · edges · sessions · search; memory/store.py (MemoryStore) for mem_*
composition     engine/service.py: Engine builds the services; it is also the in-process
                Client (services/local.py, LocalClient)
```

Storage (ADR-068, PR 13): `EnvironmentFile` owns the one DuckDB connection to an environment file
and nothing that reads or writes a table. Table access goes through a repository: `AssetRepo`
(assets, preserved copies, blob key), `StatementRepo` (statements, evidence, extensions,
scenarios), `ConceptRepo`, `EdgeRepo` (edges, graph expansion), `SessionRepo` (pinned and
delivered sets) and `SearchRepo` (BM25 and text lookups, the query log), all in `storage/repos/`.
v2 memory tables go through `MemoryStore`. A repository takes an open `EnvironmentFile` and holds
no state, so callers make one where they need it (`StatementRepo(env).get_statement(id)`).
Every query uses the file's one connection, so a write made inside a caller's
`env.transaction()` block belongs to it. A repository write of several statements opens its own
block, which joins an open one rather than nesting, and `on_commit` callbacks fire once, after
the outermost commit.

Module rules (docs/archive/v1/25, unchanged and enforced by ruff TID251 plus an AST test):
- `shim/` imports only `engine.client`, `engine.paths`, `engine.errors` and the MCP SDK.
- Model clients (Claude Code and Cursor CLIs, sentence-transformers) live in `mining/` only;
  koku runs no generative model itself (ADR-064).
  `vector/` and `pointers/` take an `Embedder` / `PointerModel` protocol; the engine binds the
  concrete one from `mining/`.
- Transports reach the domain only through services (`tests/test_services.py`); `contracts/`
  imports only the standard library, `koku.model` and `engine.errors`; the services' imports
  form a documented DAG (`services/__init__.py`).
- `sources/` read only; they never write to the source locations (enforced by opening SQLite with
  `mode=ro`, never `immutable` (ADR-063), and files with `"rb"`).

## 2. Ingest pipeline (background, at idle)

```
engine.tick (idle ≥ 30 s, no interactive request)
  for env in environments:
    sources = mem_sources where enabled                       # ADR-057
    for adapter in sources:
      for raw in adapter.read(env.root, cursors):             # incremental
        if not boundary.admits(raw.cwd): skip (counted)        # ADR-057
        turn = redact(raw)                                    # ADR-056 — before any write
        if tombstoned(turn.raw_hash): skip (counted)          # ADR-059
        store.put_turn(turn)
      store.advance_cursor(...)
    consolidate(new turns) → episodes                         # memory/consolidate.py
    link(episodes)                                            # memory/link.py
    embed(new nodes)                                          # vector/index.py
    pointers.run(budget_run, budget_day)                      # pointers/generator.py
    decay.apply(now)                                          # memory/decay.py
    decay.expire(max_age_days)    # ≤ 10 sessions a cycle, yields (ADR-072 D5)  # memory/decay.py
```

Each stage commits in its own transaction of ≤ 500 rows and yields to an interactive request
between batches (ADR-022). A crash between stages loses nothing: cursors advance only in the same
transaction as the turns they produced; consolidation, embedding and pointers find their work by
"nodes without an episode / vector / pointer run" queries, so they resume.

## 3. Redaction stage

Before redaction, adapters strip what an application injected into a user message
(`sources.base.clean_user_text`: XML-style blocks such as attached skills, git diffs, rules,
command output and `<system-reminder>`; Cursor's `<user_query>` tags keep their content), and
ingest rewrites absolute paths under the root as relative ones (so a home-folder redaction
cannot break cross-app file matching).
`redact.redactor.Redactor.redact(text) -> Redacted(text, counts, personal)` then runs, in order:
1. credential patterns (private-key blocks, AWS/GCP/GitHub/Slack/OpenAI/Anthropic/JWT/bearer
   tokens, `password=`/`secret:` assignments, URLs with user:password, high-entropy strings next to
   a credential keyword) → `[REDACTED:<kind>]`;
2. personal data patterns (e-mail, phone, card numbers that pass Luhn, IBAN, US SSN) →
   `[REDACTED:<kind>]`; Presidio, when installed, adds its entity spans (ADR-044 path);
3. home-directory paths → `~` (the user name is personal data);
4. length cap per turn (8,000 characters; the cut is recorded).

Only the redacted text, the per-kind counts and the SHA-256 of the raw span are stored.

## 4. Consolidation and linking

- **Episode split**: a new episode starts at the first turn, after an idle gap ≥ 30 minutes,
  after a compaction summary, or when the user turn's term overlap with the running episode drops
  below 0.1 after at least 6 turns. Title = first 12 salient words of the episode's first user
  turn (deterministic, no model).
- **Files touched**: paths in tool calls (`file_path`, `path`, `notebook_path`, `paths`, Cursor's
  `relativeWorkspacePath`) relative to the environment root.
- **Links**: `touched` episode → path (and → v1 asset when one exists for that path); `cites`
  episode → v1 statements whose evidence asset was touched; `same_thread` between two episodes of
  different sessions (and usually different applications) that touched ≥ 1 common file within
  72 hours, weight = Jaccard of their file sets; `next` between consecutive episodes of a session.

## 5. Vector index (ADR-058)

`mem_vectors` holds one int8 vector per node per encoder. Search is exact: DuckDB computes
`list_cosine_similarity` over the candidate rows after the hard filters (environment, label,
status, validity window), which is fast enough below ~200k vectors (measured in
`tests/perf/`). When the `vss` extension is loadable, an HNSW index is used above that size. The
encoder is the deterministic 768-d feature-hashing encoder (`vector.embed.HashingEmbedder`) by
default, or BGE-M3 (1024-d) when `memory.encoder` selects it and the weights are installed
(ADR-058 amendment). Vectors of another
encoder are ignored and re-embedded at idle; the count of nodes not yet embedded is reported as a
silence.

## 6. Pointer generation (ADR-055)

```
run(budget_tokens_run=20_000, budget_tokens_day=200_000):
  candidates = episodes without a pointer pass at the current prompt_version, OLDEST first
               (so a later "fixed" closes an earlier open thread, and supersession follows
                the order things were said)
  for ep in candidates:
     skip template turns (identical user text in ≥ 3 sessions: injected by an app or a skill)
     T0 rules (always; zero tokens) → pointer drafts with evidence turn ids
     only on `pointers run --remote`, tier claude|cursor, ep.sensitivity public/internal, budget
       left: that CLI, schema in the prompt, redacted episode text ≤ 6,000 chars (ADR-064)
     validate: every draft cites ≥ 1 turn of the episode; quoted words occur in the cited turns;
               text ≤ 280 chars; no redaction placeholder becomes content; secrets scan again
     merge: same key_hash → reinforce (strength, reinforced_at); contradicting polarity or value
            → supersede the older (valid_to = new valid_from)  (ADR-059)
  record tokens in mem_budget(day, tier)
```

Token estimates use the v1 heuristic (chars / 3.5) before the call and the provider's reported
usage after it; the run stops before the call that would exceed either budget.

## 7. Recall (query path, model-free)

```
ctx_recall(query, budget_tokens=1200, since?, until?, kinds?, sources?)
  → hard filters: environment, label (personal allowed: the caller is the user's own agent),
    status active (+ superseded when the query asks "why"/"before"), validity window
  → candidates: vector top-60 (query encoded by the same local encoder)
                + BM25/token-scan top-60 over the same nodes
  → RRF(k=120) → × trust × strength (× 1.4 for pointers; ADR-072 D7); age is not a penalty
  → expand: each pointer brings its best evidence turn; each episode its top pointer
  → pack: one line per node with id, kind, date, source app, trust, evidence ids;
          stays ≥ 10 % under budget; reports withheld (sealed, other environment, decayed)
  → sufficiency (ADR-009 adapted): SUFFICIENT when a pointer and its evidence turn are both
    delivered and score drop-off > 2.0; LIKELY when hits exist; INSUFFICIENT otherwise
```

Latency targets (G1 reused): P95 ≤ 400 ms for `ctx_recall` at 100k nodes with the hashing
encoder — measured 343 ms (`tests/perf/test_recall_scale.py`, 2026-11-12) — and ≤ 600 ms with
BGE-M3 warm. The BGE-M3 weights load on the first query of an engine process (seconds); a later
version should warm them at engine start.

## 8. File layout

Unchanged (`~/Library/Application Support/koku/`); memory lives inside
`environments/<env>.duckdb`. The live eval writes to `<root>/.koku/heldout/private/live/`
(gitignored, `**/.koku/heldout/private/`).
