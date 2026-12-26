# [AI-DRAFT] ADR-058: Vector similarity is the main ranking signal; FTS is the fallback; trust and sufficiency still apply

**Status:** Accepted (owner confirmed post-M4, 2026-12-26; originally drafted 2026-11-12). Amends ADR-004 (indexing),
ADR-013 (Phase 1: no vector stage) and clarifies v1 overview §6.

## Context
Behavioral memory is phrased differently every time ("token budget" vs "how many tokens a pack
may spend"); keyword search alone misses paraphrases. v1 planned BGE-M3 int8 vectors and `vss`
but built neither (status review §3). Two conflicts must be settled: (1) v1 says no model on the
query path, but a query vector needs an encoder; (2) `vss` is experimental, its HNSW persistence
is flagged unsafe, and it is not cached for DuckDB 2.0 on the reference machine.

## Decision
- **"Model-free" means no generative model.** A local, deterministic embedding encoder may run on
  the query path, in-process, with no network. If the encoder fails, recall uses keywords only
  and says so (`coverage.encoder: "fts-only"`). The default is the **hashing encoder**;
  `memory.encoder: bge-m3` (or `auto`: BGE-M3 when its weights are already cached) opts in.
  Weights are never downloaded at runtime (`HF_HUB_OFFLINE=1`).
- **Encoders.** BGE-M3 (1024-d, MIT) through sentence-transformers when the `mining` extra and its
  weights are present; otherwise a deterministic **feature-hashing encoder** (768-d, word unigrams
  + bigrams + character 4-grams, signed hashing, sublinear tf, L2-normalised). The hashing encoder
  needs no download and is reproducible; it is lexical, not semantic, and is labelled as such.
- **Storage.** int8 vectors (`round(v × 127)`) in `mem_vectors`, keyed by node and encoder id.
- **Search.** Exact cosine in DuckDB (`list_cosine_similarity`) after hard filters. `vss` HNSW is
  used only when the extension loads *and* the candidate set exceeds 200k rows; the index is built
  in memory per open (persistence stays off).
- **Keyword stage.** IDF-weighted term hits computed in DuckDB over the filtered nodes (the `fts`
  extension's BM25 index is not used for memory: rebuilding it after every ingest costs more than
  the scan at the measured sizes).
- **Fusion.** Reciprocal-rank fusion of vector and keyword ranks (k = 60), then × trust (ADR-008) ×
  strength (ADR-059). Vector similarity sets the order inside the trust envelope; it
  never raises a node's trust and never creates an edge (v1: no `similar_to` edges).
- **Sufficiency (ADR-009) for recall:** SUFFICIENT needs a delivered pointer *and* its evidence
  turn, plus a score drop-off > 2.0; a pure-vector hit without evidence turn delivered is at most
  LIKELY_SUFFICIENT.

## Consequences
- Works on any machine with zero downloads; quality improves when BGE-M3 is installed.
- Exact search is O(n) per query; the perf test pins P95 at 100k nodes.
- Changing encoder re-embeds at idle; not-yet-embedded nodes are reported as a silence.

## Amendment (2026-11-12, after the live eval)

The first `koku eval --live` (79 questions over 238 of the owner's sessions, 61,941 turns;
`../00-status-review.md` §9) gave recall@5 0.886 with the hashing encoder, 0.911 with BGE-M3 and
0.747 keyword-only; hard-subset recall@5 0.775 / 0.850 / 0.525. BGE-M3 cost 800 s of embedding
against 24 s, 2 GB of memory, and P95 371 ms against 160 ms. Its edge is small on these
lexically built questions, which understate a semantic encoder. The default therefore moved from
`auto` to `hash` (conservative: no 2 GB model loaded by an idle engine); BGE-M3 stays one
setting away and should be re-evaluated on paraphrased questions.

## Amendment (2026-11-12, redesigned live eval)
Measured with the redesigned harness on one frozen set (39 answerable, 7 unanswerable questions,
`../00-status-review.md` §9b):
- **No recency weight.** The 30-day half-life (floor 0.3) cut every node older than a month to a
  third of its score, which works against a long-term memory. Removing it raised recall@1 from
  0.28 to 0.46 (8 questions gained, 1 lost, exact McNemar p = 0.04) and recall@5 from 0.49 to
  0.54. Staleness is handled by status (superseded, decayed), not by age.
- **The hashing encoder stays the default, now on honest numbers.** BGE-M3 scored no better on
  reworded questions (`echo` recall@5 0.21 both) and slightly worse overall (0.41 vs 0.49, p =
  0.25), at 2-3x the query latency and ~20x the embedding time.
- **Sufficiency uses agreement.** When both rankings ran and share none of their top 10 nodes,
  the verdict is `INSUFFICIENT` (the nodes are still returned as the closest matches). On the
  set: 3 of 7 unanswerable questions abstain, 3 of 39 answerable ones do; none is falsely
  `SUFFICIENT`. Seven unanswerable questions is a small sample; revisit with a larger frozen set.

## Amendment (2026-11-18, legacy-item: spike Q2, encoder)
Numbers: `../07-evaluation.md` §5. Details: ADR-072 D7–D9.

**The answer, which is the author's call from measurements; owner to confirm:**
- **Hashing stays the default; BGE-M3 is the opt-in.**
- **What was measured.** On a 78-question frozen set, BGE-M3 against hashing:

  | Measure | BGE-M3 | Hashing |
  |---|---|---|
  | recall@5 | 0.48 | 0.45 |
  | hard recall@5 | 0.23 | 0.19 |
  | P95 | 116 ms | 95 ms |

  On paired hit@5 the difference is not significant (exact McNemar p ≈ 0.7).
- **What BGE-M3 costs.** About 15 ms per embedded node, and about 2 GB of memory.
- **What would settle it.** A human-paraphrased question set.

**Other changes:**
- **BGE-M3 load.** When configured, BGE-M3 is now loaded at engine start, once.
- **Fusion.** `RRF_K` 60 → 120, and the pointer boost 1.15 → 1.4.
- **Abstention.** A best-cosine abstention threshold was measured and rejected for both
  encoders; the agreement check stays.
