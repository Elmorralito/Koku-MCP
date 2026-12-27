# [AI-DRAFT] 00 — Status review: v1 as built, and v2 as delivered

*Historical v2 status review (predates M0–M4, `v2/12-intelligent-workspace-architecture.md`,
`ADR-067` Poetry, and `ADR-073`). Legacy v1 docs referenced below were removed during M0.*

## 1. Summary (v1 at `c126d27`)

- Most Phase 1–4 scope is implemented; almost no gate past G0 is fully measured. G0 met
  (`archive/v1/02-decisions/ADR-024…md:9`); G1 storage and latency pass, but recall@pack is
  **0.11 vs a 0.8 target** (`archive/v1/08-roadmap.md:79-82`); G2/G3/G4 mostly unmeasured.
- **No vector search existed.** ADR-004, `04-architecture.md` and G1 describe int8 BGE-M3
  vectors; the code had FTS BM25 plus a token scan only (`src/koku/retrieval/search.py:6`).
- The shim boundary held (`src/koku/shim/__init__.py:25-31`, AST test); encryption, keychain,
  wrapped keys, X25519 recovery and the identity marker are built (`engine/vault.py`,
  `engine/keys.py`, `engine/identity.py`).
- Phase 2 LLM mining is built (Ollama stdlib client, claude/cursor CLI providers behind the
  remote gate, evaluator of another family, optional Docling/Presidio); nothing measures G2.
- Session memory (ADR-037/045/046) and the Me node (ADR-048) are built; the G3 quiz scores 4/4
  with and without koku, so it does not discriminate.
- Baseline test run: **397 passed, 4 skipped, 1 xfailed in 11 min 42 s** (`uv run pytest -q -x`,
  Python 3.12.13, DuckDB 2.0.0, MCP SDK 2.3.0).
- YAML defect: `src/koku/eval/baseline.py:255` wrote unindented lists that the strict
  yamllint config rejects — **fixed in v2** (`src/koku/eval/yamlio.py`).
- Docs drifted: the README Status was about three phases stale (`README.md:9-18`), the roadmap's
  Phase 2 notes contradict each other (`archive/v1/08-roadmap.md:71-77` vs `:84-88`),
  `ctxgraph` remains in contracts and layout docs, and `05-tech-stack.md` says `mcp>=2.0`.
- Declared but never imported: `watchdog`, `tree-sitter`, `lingua`, `ollama` SDK,
  `sentence-transformers` (the last one is now used by v2), `anthropic`.

## 2. Phases and gates (v1)

Legend: **B** built · **P** partial · **M** missing · **C** contradicted by docs.

| Phase / gate | Item | Status | Evidence |
|---|---|---|---|
| 0 / G0 | Eval-set format, checker, templates | B | `src/koku/eval/evalset.py:1-17`, `docs/eval/README.md` |
| 0 / G0 | ≥30 % of questions need a hop | Met (ADR-024:9) | the roadmap never records G0 as passed |
| 0 / G0 | Adversarial/temporal sets, ground truth | P | templates only in `docs/eval/` |
| 1 / G1 | Engine, socket, registry, encrypted DuckDB | B | `engine/ipc.py`, `storage/environment.py:261-280` |
| 1 / G1 | T0 miners, layer-1/2/3 edges, plans define/why/modify | B | `mining/*.py`, `graph/build.py`, `retrieval/plans.py` |
| 1 / G1 | Code symbols via tree-sitter | C | regex in `mining/symbols.py:12`; tree-sitter never imported |
| 1 / G1 | Latency P95 150/400 ms, cold start 1.5 s | B / pass | `tests/_legacy/perf/test_g1_latency.py` |
| 1 / G1 | "Brute-force int8 vectors" | C | `archive/v1/08-roadmap.md:36`; no vector stage existed |
| 1 / G1 | recall@pack ≥ 0.8 | **not met** (0.11) | `archive/v1/08-roadmap.md:79-82` |
| 2 / G2 | Ollama T1/T2, CLI T3 + remote gate, extraction, checks, memo | B | `mining/ollama.py`, `mining/cli_provider.py`, `mining/remote_gate.py` |
| 2 / G2 | Evaluator, review queue, digest, graduation | B | `mining/evaluator.py`, `review/*.py` |
| 2 / G2 | Docling, Presidio labels, values, derivations | B (optional) | `mining/documents.py`, `mining/pii.py`, `mining/values.py` |
| 2 / G2 | Field accuracy, throughput, false-sufficient, T2-vs-T3a cost | M | no scorer or measurement code |
| 3 / G3 | Session card, PreCompact/SessionStart, push, promotion, plugin | B | `engine/session.py`, `engine/push.py`, `review/promotion.py`, `src/koku/plugin.py` |
| 3 / G3 | Me node, senses | B | `engine/me.py`, `graph/build.py:138` |
| 3 / G3 | Retention ≥ 95 % vs baseline | P | 4/4 vs 4/4 (ADR-037:46) |
| 3 / G3 | Hook P95, additionalContext reaches model, ≤3-step install | M | unmeasured |
| 4 / G4 | Remote resolvers, change-signal rechecks, preserve, OS origin | B | `resolvers/remote.py`, `engine/preserve.py`, `mining/origin.py` |
| 4 / G4 | compare/assess, record-and-replay | B | `retrieval/broad.py`, `retrieval/replay.py` |
| 4 / G4 | Global file; replay in CI; HNSW | M | no code; no CI step |

## 3. MCP surface (v1) vs `archive/v1/10-contracts.md`

Five tools are registered (`shim/__init__.py:223-283`): `ctx_search`, `ctx_context_for`,
`ctx_get`, `ctx_record`, `ctx_review`, plus `ctx://map` and `ctx://evidence/{id}`. Differences
from the contract: `max_tokens` instead of `budget`; `statement_id` instead of `id` (and the
skill told agents `ctx_get(id, …)`, `plugin.py:47` — fixed in v2); no `check` intent; no
`scope`/`expand_from`; server identity `koku-shim` without a version; the explicit tool
`description=` hides the docstring examples from clients. The IPC registers 43 methods
(`engine/ipc.py:386-425`) with names that differ from contract §2 (`statement.record` vs
`record.add`, no `mine.request`).

## 4. Architecture invariants (v1)

| Invariant | Status | Evidence |
|---|---|---|
| Shim imports no mining/ML | holds | AST test, ruff TID251 |
| One writer per file; engine owns the socket | holds | `engine/daemon.py`, `engine/ipc.py` |
| Encryption at rest, keychain, recovery | holds | `storage/environment.py:261-280`, `engine/keys.py:74-91`, `engine/vault.py` |
| No network listeners; Ollama loopback-pinned | holds | `mining/ollama.py:3-5` |
| Vector retrieval (ADR-004) | **missing** | only `storage/schema.py:17-18` mentions embeddings, as "deliberately absent" |
| Import cycle `storage` ↔ `security.trust` | latent bug | `security/trust.py:15` imported `storage.environment` at runtime; importing `koku.storage` first failed. **Fixed in v2** (`TYPE_CHECKING` import) |

## 5. Contradictions found

1. README Status ~3 phases stale. 2. Roadmap Phase 2 notes of 11-05 and 11-06 disagree.
3. Vectors described in ADR-004/G1/04/05 but absent. 4. MCP parameter names differ from
docs/v1/10 and ADR-019; ADR-019 still says `scope=session` is refused (ADR-037 superseded it).
5. `check` intent accepted by `eval/models.py:15` but no plan exists. 6. `ctxgraph` naming in
10/08/25. 7. Tech-stack pins stale (`mcp>=2.0`; watchdog/tree-sitter listed, unused).
8. Skill text named the wrong `ctx_get` parameter. 9. `cli/__init__.py:3` docstring lists two
hooks; five are served. 10. Phase 3 "all built" while every G3 criterion is unmeasured.
11. "Gates are measured after v1.0" vs "each phase ends when its gate passes".

## 6. Dependency pins

Python `>=3.11,<3.14` (3.12 primary), `duckdb==2.0.*` (lock 2.0.0), `mcp>=2.3,<3` (lock 2.3.0),
pydantic, keyring, cryptography (not listed in 05), pyyaml. Optional extras have open lower
bounds. v2 adds no dependency; it starts using `sentence-transformers` (already in `[mining]`)
for BGE-M3 when installed.

## 7. What v2 delivered (this branch)

| Area | Delivered | Where |
|---|---|---|
| Design | Overview, data model, architecture, contracts, security, evaluation; ADR-055…063 | `docs/v2/` |
| Prior art | 14 systems + Cursor/Claude Code storage formats, sources and unverified claims | `docs/v2/01-prior-art.md` |
| Storage | Schema v4: `mem_*` tables in the same encrypted file | `src/koku/storage/schema.py` |
| Sources | Claude Code JSONL; Cursor composer (3.29 `composerHeaders` + `cursorDiskKV`), agent transcripts, legacy chat tabs; read-only, incremental, boundary-checked | `src/koku/sources/` |
| Redaction | Credential + personal-data patterns, home paths, injected-block stripping, salted hashes for credential spans | `src/koku/redact/`, `sources/base.py` |
| Memory | Episodes, cross-app links, decay, forget + tombstones, verify | `src/koku/memory/` |
| Vectors | Hashing encoder (default), BGE-M3 int8 (when cached), exact cosine in DuckDB | `src/koku/vector/`, `mining/embedder_bge.py` |
| Pointers | T0 rules; T2/T3a model tier with validation, budgets, remote gate; reinforcement, supersession, thread closure, recurring corrections → preferences | `src/koku/pointers/`, `mining/pointer_model.py` |
| Engine/IPC | `memory.*` and `admin.{sources,ingest,pointers_run,forget,memory_verify}`; idle-tick cycle | `engine/brain.py`, `engine/service.py`, `engine/ipc.py`, `engine/client.py` |
| MCP | `ctx_recall`, `ctx_pointers` (read-only); `ctx_get` accepts memory ids | `src/koku/shim/__init__.py` |
| CLI | `sources`, `ingest`, `pointers`, `recall`, `memory`, `eval --live` | `src/koku/cli/memory.py`, `cli/evaluate.py` |
| Plugin | Skill text covers memory; fixed `ctx_get` parameter | `src/koku/plugin.py`, `plugin/` |
| Eval | Local-only live eval; YAML writer fix | `src/koku/eval/live.py`, `eval/yamlio.py` |

Not done in v2 (honest list): T2 pointers were never run against a real Ollama (none installed);
T3a was never enabled; Presidio is not wired into the redactor by default (the `extra` hook
exists); `vss`/HNSW is not used (exact search only); the v1 G1–G4 gaps of §2 are unchanged; the
hashing encoder is lexical; legacy tests are quarantined, not ported.

## 8. Tests

| Suite | Result |
|---|---|
| v1 baseline at `c126d27` (before any change) | 397 passed, 4 skipped, 1 xfailed (11 min 42 s) |
| New v2 suite (`uv run pytest -m "not perf"`) | **72 passed**; coverage of the v2 modules 88.1 % (gate 85 %) |
| v2 suite after the audit fixes (2026-11-12) | **139 passed**; coverage of the v2 modules **89.1 %** (`uv run pytest --cov`, reproducible after the start-up abort was fixed) |
| v1 suite, quarantined, run on demand against the v2 code | **397 passed**, 1 skipped, 1 xfailed (3 perf deselected) — after fixing the repo-root lookups the move broke and updating three expectations for intended surface changes (schema v4 tables, two new tools, two new launcher allow rules) |
| Opt-in perf: recall at 100,000 turns, hashing encoder | P50 330 ms, P95 343 ms (target ≤ 400 ms); background embedding 152 s |
| Lint / types / hooks | ruff clean, mypy --strict clean (148 files), `pre-commit run --all-files` all 12 hooks pass |

## 9. Live eval (`koku eval --live`, 2026-11-12, this machine)

Throwaway environment; inputs and outputs only under the gitignored
`.koku/heldout/private/live/20261112T171534Z/`. Sample: newest 40 Claude Code sessions, 20
newest Cursor composers and the newest transcripts per Cursor project → **238 sessions, 61,941
turns** stored, 290 episodes, 5,027 links. Redaction counts and texts are not reproduced here.

| Encoder | recall@1 | recall@5 | recall@10 | hard recall@5 | MRR | P50 | P95 |
|---|---|---|---|---|---|---|---|
| hashing (`hash-768-v1`) | 0.747 | 0.886 | 0.987 | 0.775 | 0.822 | 118 ms | 160 ms |
| BGE-M3 int8 (`bge-m3-v1`) | 0.709 | 0.911 | 0.975 | 0.850 | 0.795 | 149 ms | 371 ms |
| keyword only | 0.633 | 0.747 | 0.823 | 0.525 | 0.698 | 99 ms | 137 ms |

79 questions (40 "hard": ≤ 2 content words shared with the gold turn), half of them bounded to
the month the answer was said in.

Pipeline cost: ingest 29.7 s, consolidate + link 8.3 s, T0 pointers 2.2 s, embedding 24 s
(hashing) vs 800 s (BGE-M3, CPU/MPS). **Tokens per pointer run: 0** (T0 only, no model call —
no Ollama is installed and T3a is off). One T2 run at the default budget would spend an
estimated **18,570 tokens** (prompt estimate, no call made). T0 produced 109 active pointers
(13 decisions, 17 who-decided, 22 corrections, 17 preferences, 40 open threads) and skipped 335
template turns.

Reading: vectors add 14 points of recall@5 over keywords overall and 25–33 points on the hard
subset. BGE-M3's edge over the hashing encoder is small on these lexically built questions, at
33× the embedding time and 2 GB of memory, so the default encoder is the hashing one (ADR-058
amendment). The questions understate a semantic encoder; see open question 4.

### 9a. Superseded: redesigned harness (2026-11-12, after the audit)

The figures above came from questions built out of their own answers, at a 4,000-token budget,
with month windows and episode hits; they overstate recall. The redesigned harness
(`../07-evaluation.md`, ADR-062 amendment) on the same machine, `--all-projects`, 200 newest
sessions, 15 % held out, hashing encoder vs keyword-only, default budget 1,200:

| Questions | n | recall@5 hash (95 % CI) | recall@5 keyword | recall@1 hash |
|---|---|---|---|---|
| `echo` (assistant restatement, ≥ 1 shared word) | 24 | **0.21** (0.08–0.38) | 0.17 | 0.21 |
| `lexical` (old method, baseline only) | 15 | 0.93 (0.80–1.00) | 0.47 | 0.40 |
| all answerable | 39 | 0.49 (0.33–0.64) | 0.28 | 0.28 |
| question shares 1–2 words with gold | 20 | 0.15 (0.00–0.30) | 0.10 | 0.10 |
| question shares 3+ words with gold | 19 | 0.84 (0.68–1.00) | 0.47 | 0.47 |
| `unanswerable` (held-out sessions) | 7 | false-sufficient 0 %, abstained 0 % | same | — |

Hashing vs keyword-only: 9 questions only the vectors answered, 1 only keywords did (exact
McNemar p = 0.02). Latency P50/P95 44/66 ms. No `current` or `cross_app` questions: the sample
had no superseded pointers and no cross-application `same_thread` links. A single project (this
repository, 15 sessions) yields no questions at all.

Reading: recall works when the question reuses the user's words and largely fails when it does
not; the hashing encoder is lexical and cannot bridge that gap. Every verdict, answerable or not,
was `LIKELY_SUFFICIENT`, so the sufficiency verdict carries no signal yet. BGE-M3 was not
re-measured (not installed in this environment); the hashing default (ADR-058 amendment) rested
on the old numbers and should be revisited with this harness and a human-paraphrased frozen set.

### 9b. Retrieval changes measured on a frozen set (2026-11-12)

Same frozen set (24 `echo`, 15 `lexical`, 7 `unanswerable`), default budget, hashing encoder:

| Change | answerable recall@1 | recall@5 | `echo` recall@10 | unanswerable abstained | answerable abstained |
|---|---|---|---|---|---|
| before | 0.28 | 0.49 | 0.25 | 0 / 7 | 0 / 39 |
| no recency weight + agreement verdict | **0.46** (0.31–0.62) | **0.54** (0.38–0.69) | **0.33** | **3 / 7** | 3 / 39 |

BGE-M3 on the same set did not beat hashing (`echo` recall@5 0.21 both; overall 0.41 vs 0.49).
After the change keyword-only recall rises too (recall@1 0.05 → 0.46): the recency weight was
the main loss, and on this set the vectors now add little over keywords. Reworded questions
(1-2 shared words) remain the weak spot (recall@5 0.15); see ADR-058 amendment.

## 10. Open questions for the owner (ranked by risk)

1. **Remote tier for transcripts (ADR-055/020).** May any label of *transcript-derived* text ever
   reach Claude Haiku (T3a)? Assumed: no; T3a is off, `personal` never allowed.
2. **Redaction recall (ADR-056, risk R2-01).** Regex redaction misses novel token formats and
   free-text personal data. Should Presidio be on by default for transcripts (cost: spaCy models,
   slower ingest), and should a gitleaks pass be added?
3. **Boundary for parent folders and Cursor slugs (ADR-057).** Sessions started in a parent folder
   of a project, and Cursor agent transcripts of subfolders, are not admitted. Acceptable, or
   should the user be able to list extra folders per environment?
4. **Encoder and eval quality (ADR-058/062).** Questions reuse the gold turn's words; a paraphrased,
   human-reviewed held-out set is needed before choosing BGE-M3 vs hashing for good, and to
   measure pointer precision (not measured at all).
5. **Preferences as personal data (ADR-057).** *Decided (owner, 2026-12-26, #15):* Keep extracted
   preferences in the project environment labelled `personal` (not moved into the sealed Me node,
   preserving ADR-048's hand-written rule).
6. **Engine lock during first ingest.** A first ingest of a large history (~30 s here) holds the
   engine lock; interactive requests wait. Accept, or batch ingest with yields like ADR-022?
7. **Retention.** Claude Code deletes transcripts after `cleanupPeriodDays` (default 30); koku
   keeps redacted copies indefinitely until decay/forget. Should memory have a hard `max_age`?
8. **The v1 G1–G4 gaps** (§2). *Decided (owner, 2026-12-26, #15):* Legacy v1 G1–G4 gates are
   replaced by the v2/post-M4 issue criteria (`#12`–`#14`).

**Spike Q6 (target audience, decided 2026-12-26, #15):** `v1.0.0` targets a personal tool / team
pilot installed via GitHub Releases and `npx` (PyPI publishing deferred past `v1.0.0`).
