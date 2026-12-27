# [AI-DRAFT] Evaluation v2 — the live eval on the user's own sessions

*Extends `../archive/v1/13-evaluation-plan.md`. ADR-062 records the decisions. For the step-by-step `#14` operator runbook, see [`14-eval-runbook-issue-14.md`](14-eval-runbook-issue-14.md).*

## 1. What it answers

"Can koku give back what I decided, preferred or asked for in an earlier session — in other
words than I used then, as of now rather than as of then, across Claude Code, Cursor, Gemini CLI,
and Antigravity — and say
so when it has nothing?" Recall@k with intervals, the current-vs-stale order, cross-application
recall, the false-sufficient rate on unanswerable questions, latency, pointer-run token cost, and
(with labels) pointer precision.

## 2. Harness (`koku eval --live`)

```
koku eval --live [--root DIR | --all-projects] [--sessions 40] [--questions 60]
                   [--holdout 0.15] [--budget 1200] [--encoder hash] [--encoder onnx] [--encoder bge-m3]
                   [--k 1 --k 5 --k 10] [--seed 7] [--out DIR]
                   [--freeze] [--questions-file FILE] [--labels FILE] [--rerank] [--quiet]
```

1. A throwaway encrypted environment file in a private temporary directory, random in-memory
   key; nothing is registered, no keychain entry, no folder marker.
2. The sessions of **one project** (`--root`, default the current folder) go through the product
   pipeline with the product's boundary (ADR-057): read-only adapters → redaction → episodes →
   links → T0 pointers → embeddings. `--all-projects` uses every project below the home folder.
3. `--holdout` of the sessions (deterministic by `--seed`) are read and then deleted before
   consolidation; their cue sentences become unanswerable questions (any that also occur in a
   kept session are dropped).
4. Questions (deterministic, no model), by type:

   | Type | Question | Gold (strict) | Share |
   |---|---|---|---|
   | `echo` | First sentence of the assistant's reply to a user cue turn that shares ≥ 1 content word with it; that reply is excluded | the user turn, or a pointer citing it | rest |
   | `current` | "what is the current decision/preference about <shared subject>?" for a superseded pointer | the newer pointer or its evidence, ranked **above** the older side | 15 % |
   | `cross_app` | Title of an episode with a `same_thread` link to the other application | the linked episode or its turns; the asking episode is excluded | 15 % |
   | `unanswerable` | A cue sentence of a held-out session | none — the verdict must not be `SUFFICIENT` | 15 % |
   | `lexical` | v1 harness: rarest words of the gold's cue | as `echo` | 10 % (baseline) |

   At most three questions per session. Template turns (identical in ≥ 3 sessions) are skipped.
5. Each question runs through `brain.recall_memory` — the IPC handler's code path, including
   JSON encoding — at `--budget` (default 1,200, the `ctx_recall` default), for each encoder and
   keyword-only. Evidence lines beside a pointer are not ranked positions.
6. Reported per encoder: latency P50/P95; for `answerable` and per type, source and overlap
   bucket (content words shared by question and gold: `0`, `1-2`, `3+`): n, recall@k with a
   bootstrap 95 % interval (2,000 resamples), MRR, lenient recall (gold's episode counts);
   `current` also reports how often the stale side was served; `unanswerable` reports verdict
   counts and the false-sufficient rate. Between every pair of encoders: an exact McNemar test on
   paired hit@5 over the answerable questions.
7. `pointers_to_label.jsonl` holds up to 60 active pointers with their evidence. Set `label` to
   `correct`, `incorrect` or `unsure` and rerun with `--labels FILE` for precision per kind with
   Wilson 95 % intervals.
8. `--freeze` keeps the question set as `.koku/heldout/private/live/frozen.jsonl`;
   `--questions-file` scores a frozen set, re-resolving each gold by its raw hash. Edit a
   question's `text` and set `origin` to `human` to turn it into your own paraphrase; those are
   reported as `origin:human`.

## 3. Privacy

Outputs go to `<out>/.koku/heldout/private/live/<UTC timestamp>/` (gitignored by
`**/.koku/heldout/private/`). Folders are created 0700 and files are created 0600 before
anything is written: `questions.jsonl` (questions and redacted gold answers),
`pointers_to_label.jsonl` (redacted pointer and evidence text), `results.json` (aggregates). Only
aggregates are printed. The temporary environment is deleted at the end.

## 4. Known limits

- `echo` questions are an assistant's restatement, not a person's question; they still share
  words with the gold more often than a real question would, which is why the overlap buckets
  are reported. Only `origin: human` questions measure true paraphrase.
- `cross_app` and `current` depend on what the data contains; a project with one application or
  no superseded decisions yields none (the counts say so).
- Cursor agent transcripts carry no timestamps; their turns get the file's birth time.
- Pointer precision needs a person to label the sample.

## 5. legacy-item: baseline and results (2026-11-18, this machine)

Recorded with `koku eval --live --all-projects --questions-file …`, default budget 1,200,
hashing and BGE-M3 against keyword-only. The design changes are in ADR-072 (D7–D12).

### 5.1 Reconciling the two sets of numbers in the ticket
| Figures | Where they come from | Status |
|---|---|---|
| recall@1 0.747, recall@5 0.886, hard recall@5 0.775, P95 160 ms | `00-status-review.md` §9: questions built from their own answers, 4,000-token budget | superseded (§9a) |
| recall@1 0.46, recall@5 0.54, paraphrase recall@5 0.15, 3 of 7 abstained | §9b: the frozen set `frozen-v1` (46 questions) after the recency fix | the comparable baseline |

`frozen-v1` shrinks over time: Claude Code deletes transcripts after 30 days, so 8 of its 46
golds had no source left on 2026-11-18. A larger set, `frozen-v2`, was frozen the same day: 78
questions (35 `echo`, 16 `lexical`, 13 `cross_app`, 14 `unanswerable`) from 240 sessions. Both
sets live under the gitignored `.koku/heldout/private/live/`.

### 5.2 `frozen-v2` (64 answerable, 14 unanswerable), before → after
| Encoder | recall@1 | recall@5 | recall@10 | hard recall@5 (n = 26) | MRR | unanswerable abstained | answerable wrongly abstained | P50 / P95 |
|---|---|---|---|---|---|---|---|---|
| hashing | 0.33 → 0.34 | 0.41 → 0.45 | 0.45 → 0.48 | 0.12 → 0.19 | 0.36 → 0.39 | 5 → 6 / 14 | 8 / 64 | 59 / 98 → 60 / 95 ms |
| BGE-M3 | 0.36 → 0.38 | 0.44 → 0.48 | 0.53 → 0.59 | 0.15 → 0.23 | 0.40 → 0.43 | 10 → 9 / 14 | 15 / 64 | 85 / 132 → 78 / 116 ms |
| keyword only | 0.33 → 0.33 | 0.36 → 0.41 | 0.39 → 0.42 | 0.08 → 0.12 | 0.35 → 0.36 | 0 / 14 | 0 / 64 | 46 / 86 → 46 / 83 ms |

BGE-M3 against hashing at hit@5: 4 questions only BGE-M3 answers, 2 only hashing does (exact
McNemar p = 0.69). The differences between encoders are within the 95 % intervals (about ±0.12
at n = 64).

### 5.3 `frozen-v1` (31 answerable, 7 unanswerable), before → after
| Encoder | recall@1 | recall@5 | recall@10 | hard recall@5 (n = 16) | unanswerable abstained | tokens per question / per answered question |
|---|---|---|---|---|---|---|
| hashing | 0.39 → 0.39 | 0.55 → 0.58 | 0.58 → 0.65 | 0.19 → 0.19 | 2 → 2 / 7 | 1,030 / 1,597 |
| BGE-M3 | 0.42 → 0.45 | 0.65 → 0.65 | 0.68 → 0.71 | 0.31 → 0.31 | 4 → 4 / 7 | 1,028 / 1,449 |
| keyword only | 0.35 → 0.39 | 0.48 → 0.48 | 0.48 → 0.48 | 0.13 → 0.13 | 0 / 7 | 1,021 / 2,110 |

"Tokens per answered question" is the tokens of every answerable question's pack divided by the
number answered (gold within the pack). New in the eval output: `tokens_per_question`,
`tokens_per_answered`.

### 5.4 Ingest throughput and stage timings (`frozen-v2` sample, 25.8k turns)
| Stage | Before | After |
|---|---|---|
| ingest: read / redact / store | 6.0 / 3.1 / 8.3 s | 4.2 / 3.2 / 4.2 s (multi-row inserts) |
| ingest total | 17.4 s (~1,480 turns/s) | 11.6 s (~2,230 turns/s) |
| consolidate + link | 3.9 s | unchanged |
| T0 pointers | 0.9 s | unchanged |
| embed, hashing | 6.5 s | unchanged |
| embed, BGE-M3 (9.6k nodes) | 133–170 s | unchanged; batch size 16/32/64 makes no difference (~50 ms per text) |

### 5.5 Against the proposed targets
| Target (ticket, "to confirm") | Result |
|---|---|
| hard recall@5 ≥ 0.85 | **not met**: 0.19 (hashing) and 0.23 (BGE-M3) on `frozen-v2`. The `echo` questions are an assistant's restatement; the gap is semantic, and no fusion setting closes it. |
| P95 ≤ 400 ms at 100k turns | **met for hashing**: P50 302 ms, P95 321 ms (was 343 ms); BGE-M3 at 100k not measured (embedding 100k nodes takes about 25 minutes) |
| unanswerable abstention ≥ 6/7 | **not met**: 6/14 (hashing), 9/14 (BGE-M3); a similarity threshold that met it on generated questions refused natural paraphrases (ADR-072 D8) |
| no regression on the other metrics | **met** on both sets for the shipped settings (recall@1/5/10, MRR, latency) |

### 5.6 Recall latency at 100k turns
`KOKU_PERF=1 poetry run pytest tests/perf/test_recall_scale.py -s`, hashing encoder, exact
cosine in DuckDB: 100,000 turns, P50 302 ms, P95 321 ms (2026-11-12: P50 330, P95 343). HNSW
stays off (ADR-072 D12).

### 5.7 What would move the numbers
1. A human-paraphrased set: edit 30–50 frozen questions into your own words and set
   `origin: human`. Today no question measures true paraphrase.
2. Label `pointers_to_label.jsonl` for T0 precision (a person, not a model: pointers can be
   `personal`).
3. Use the teaching loop's unanswered questions and corrections as questions with known golds.

## 6. Issue #14 — Human-paraphrased eval (Spike Q1) & T0 pointer precision (2026-12-27, v0.6.0)

Recorded with `koku eval --live --all-projects --encoder hash --encoder onnx --questions-file ... --labels ...`
on `56` sessions (`31,242` turns, `70` episodes, `63` active T0 pointers), budget `1,200`,
using `27` human-paraphrased (`origin: human`) answerable questions and `1` unanswerable held-out
question (`--sessions` defaulted to 40 vs 60 at freeze time, dropping 7 older golds and 2 held-out
sessions; see [`14-eval-runbook-issue-14.md`](14-eval-runbook-issue-14.md) §6).

### 6.1 Human-paraphrased recall (`origin:human`, `n = 27`)
| Encoder | recall@1 | recall@5 (95 % CI) | recall@10 | lenient@10 | MRR | `overlap:0` recall@10 (`n = 5`) | tokens / answered | `false_sufficient` | P50 / P95 |
|---|---|---|---|---|---|---|---|---|---|
| `fastembed:BAAI/bge-small-en-v1.5` | **0.370** | **0.593** `[0.407, 0.778]` | **0.667** | **0.741** | **0.465** | **0.600** | **1,485** | 0.00 | 298 / 532 ms |
| `hash-768-v1` | 0.296 | 0.444 `[0.259, 0.630]` | 0.556 | 0.630 | 0.366 | 0.200 | 1,876 | 0.00 | 97 / 143 ms |
| `fts-only` | 0.296 | 0.519 `[0.333, 0.704]` | 0.519 | 0.593 | 0.384 | 0.000 | 1,976 | 0.00 | 93 / 168 ms |

Exact McNemar at `k = 5`: `fastembed` vs `hash-768-v1` `5 vs 1` (`p = 0.219`); `fastembed` vs
`fts-only` `3 vs 1` (`p = 0.625`).

### 6.2 Real-session T0 pointer precision (`n = 51` labeled, `4` unsure)
| Kind | `n` | Precision | Wilson 95 % CI | Unsure |
|---|---|---|---|---|
| **all** | **51** | **0.922** | `[0.815, 0.969]` | 4 |
| `correction` | 6 | 1.000 | `[0.610, 1.000]` | 0 |
| `preference` | 5 | 1.000 | `[0.566, 1.000]` | 1 |
| `open_thread` | 27 | 0.926 | `[0.766, 0.979]` | 2 |
| `who_decided` | 11 | 0.909 | `[0.623, 0.984]` | 0 |
| `decision` | 2 | 0.500 | `[0.095, 0.905]` | 1 |

### 6.3 Accepted `v1.0.0` retrieval thresholds (Issue #14 closeout)
- **T0 pointer precision**: **`>= 0.70`** overall — **met** (`0.922` real-session, `1.00` synthetic).
- **`false_sufficient` on unanswerable**: **`0.00`** hard gate — **met** across all encoders.
- **Human-paraphrase `recall@5` / `recall@10`**: **`>= 0.55` / `>= 0.65`** with optional ONNX
  semantic embeddings (`fastembed:BAAI/bge-small-en-v1.5`, measured `0.593` / `0.667`; `overlap:0`
  `0.600 @10`), with `hash-768-v1` (`0.444` / `0.556`) documented as the zero-dependency offline
  default.
- **Known limits accepted for `v1.0.0`**: initial CPU ONNX embedding is ~9–15× slower than hashing
  (`~459 s` for 3.5k nodes), and lexical-only `overlap:0` recall stays low without `fastembed`.
