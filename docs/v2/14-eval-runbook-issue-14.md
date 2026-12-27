# Evaluation Runbook — Issue #14 (Spike Q1: Paraphrased Eval & T0 Pointer Precision)

*Operational guide for completing [Elmorralito/Koku-MCP#14](https://github.com/Elmorralito/Koku-MCP/issues/14). Harness design and historical baselines live in [`07-evaluation.md`](07-evaluation.md) and ADR-062.*

## 1. Goal & Acceptance Criteria

Issue `#14` requires four concrete outputs before `v1.0.0`:

1. **Human-paraphrased held-out eval set** (`origin: "human"` in `frozen.jsonl`) so semantic encoders are measured on real paraphrases rather than source-vocabulary echoes.
2. **Measured T0 pointer precision** on real/representative sessions (`pointers_to_label.jsonl` scored with Wilson 95 % confidence intervals).
3. **Multi-encoder comparison** (`hash-768-v1`, `fastembed:BAAI/bge-small-en-v1.5` via `--encoder onnx`, and `bge-m3` where available) against `fts-only` on the frozen paraphrased set.
4. **Calibrated abstention & v1.0.0 go/no-go retrieval thresholds** recorded in [`07-evaluation.md`](07-evaluation.md) and [`11-v1-readiness-review.md`](11-v1-readiness-review.md) (or documented known limits in release notes).

> **Privacy & ADR-073 rules (hard):** Everything runs **locally** with zero generative API calls. Private eval artifacts live under `.koku/heldout/private/live/` (gitignored, mode `0700`/`0600`). **Never** commit those files or paste raw question/answer text into GitHub issues or PRs — publish aggregate metrics only.

---

## 2. Prerequisites & Optional Encoders

| Encoder flag | Backend | Install / cache step |
|---|---|---|
| `--encoder hash` | Built-in `hash-768-v1` | Included in base install (no download). |
| `--encoder onnx` | `FastEmbedOnnxEmbedder` (`BAAI/bge-small-en-v1.5`, 384-d) | `pip install fastembed` (into the project venv), then pre-cache once: `poetry run python -c "from koku.vector.onnx import FastEmbedOnnxEmbedder; FastEmbedOnnxEmbedder(local_files_only=False).load()"` |
| `--encoder bge-m3` | `sentence-transformers` (Apple Silicon arm64) | `poetry install -E mining` and ensure BGE-M3 weights are cached locally. |

Verify the environment before starting:

```bash
poetry run pytest -s -q tests/test_t0_precision_eval.py
poetry run pytest -q tests/test_eval.py tests/test_memory.py
```

Expected: `test_t0_precision_eval.py` prints the synthetic paraphrased T0 baseline (`precision=1.00 recall=1.00 f1=1.00`, gate `>= 0.70`), and all unit tests pass.

---

## 3. Step 1 — Freeze a Live Question Set & Pointer Sample

Run `koku eval --live` with `--freeze` against your local sessions (Claude Code, Cursor, Gemini CLI, and Antigravity):

```bash
# Single project (default: current directory)
poetry run koku eval --live --root /path/to/project --sessions 60 --questions 60 \
  --holdout 0.15 --encoder hash --freeze

# Or across all projects under $HOME (recommended for cross-app & larger sample size)
poetry run koku eval --live --all-projects --sessions 60 --questions 60 \
  --holdout 0.15 --encoder hash --freeze
```

This creates a private timestamped directory and a reusable frozen question file:

- `.koku/heldout/private/live/frozen.jsonl` — frozen questions keyed by `gold_hash`.
- `.koku/heldout/private/live/<UTC>/pointers_to_label.jsonl` — up to 60 active T0 pointers with their evidence turns.
- `.koku/heldout/private/live/<UTC>/results.json` — aggregate metrics JSON.

Note the printed `<UTC>` run path for Steps 2 and 3.

---

## 4. Step 2 — Create Human Paraphrases (Spike Q1)

Open `.koku/heldout/private/live/frozen.jsonl` locally in your editor. Each line is a JSON object:

```json
{"qid": "Q01", "type": "echo", "text": "...", "gold_hash": "...", "source": "cursor", "origin": "generated", "answer": "..."}
```

For at least **30 answerable questions** (`echo`, `current`, `cross_app`):

1. Read `answer` (the redacted gold turn) and the generated `text`.
2. Rewrite `text` into the natural question **you would actually ask a week later**, avoiding distinctive keywords from `answer` (aim for `overlap: 0` or `1-2` content words).
3. Change `"origin": "generated"` to **`"origin": "human"`**.
4. **Do not edit** `qid`, `type`, `gold_hash`, `source`, or `unanswerable` rows (keep `unanswerable` intact so the held-out sessions are excluded deterministically on every re-run).

Save `.koku/heldout/private/live/frozen.jsonl`. On re-runs, `koku eval --live` reports these separately under `origin:human`.

---

## 5. Step 3 — Label the T0 Pointer Sample

Open `.koku/heldout/private/live/<UTC>/pointers_to_label.jsonl` locally. Each line represents one T0-generated pointer with its cited evidence and `"label": ""`.

Set `"label"` on each row to one of:

| Label | When to use |
|---|---|
| `"correct"` | The pointer accurately captures a real `decision`, `preference`, `correction`, `open_thread`, or `who_decided` supported by its evidence turn. |
| `"incorrect"` | Noise, false positive, misclassified kind, or unsupported/garbled statement. |
| `"unsure"` | Ambiguous even with the evidence turn (counted separately; excluded from `correct / (correct + incorrect)`). |

Aim to label **at least 40–60 pointers** across kinds so the Wilson 95 % confidence intervals are informative.

---

## 6. Step 4 — Re-Run Multi-Encoder Eval & Score Pointer Precision

Re-run `koku eval --live` against the paraphrased `frozen.jsonl` and your labeled `pointers_to_label.jsonl`, enabling all available local encoders:

```bash
poetry run koku eval --live --all-projects --sessions 60 \
  --encoder hash --encoder onnx \
  --questions-file .koku/heldout/private/live/frozen.jsonl \
  --labels .koku/heldout/private/live/<UTC>/pointers_to_label.jsonl
```

Pass the same `--sessions` value you used in Step 1 (default is `40`) so older frozen golds and held-out unanswerable sessions are not dropped. Add `--encoder bge-m3` on Apple Silicon if `poetry install -E mining` is installed. Pass `--quiet` / `-q` to suppress `stderr` progress bars.

> **Runtime note:** Initial CPU embedding with `fastembed:BAAI/bge-small-en-v1.5` takes ~5 minutes for ~3,300 nodes (~9× slower than `hash-768-v1`). The harness deletes its temporary encrypted DB on exit.

### Key Metrics to Record

From stdout (and the new `<UTC>/results.json`), record **aggregate numbers only**:

- **Overall answerable**: `n`, `recall@1`, `recall@5` (+ 95 % CI), `recall@10`, `lenient_recall@10`, `mrr`, `tokens_per_answered`, `p50` / `p95` ms.
- **Paraphrase / hard slice**: `origin:human` and `overlap:0` / `overlap:1-2` `recall@5` & `recall@10`.
- **Abstention (`type:unanswerable`)**: `abstained` (`INSUFFICIENT / n`), `false_sufficient` (`SUFFICIENT / n`), and verdict breakdown (`INSUFFICIENT` vs `LIKELY_SUFFICIENT`).
- **Paired significance**: exact McNemar `p_mcnemar_exact` at `k=5` for every encoder pair (`onnx vs hash`, `onnx vs fts-only`, `bge-m3 vs hash`).
- **T0 pointer precision**: overall (`all`) and per-kind `n`, `precision`, Wilson 95 % CI (`ci95`), and `unsure` count.

---

## 7. Measured Baseline (`v0.6.0`, Human-Paraphrased & Labeled)

Measured on `v0.6.0` (`ff2a54b`, `2026-12-27`) across `56` sessions (`31,242` turns, `70` episodes, `63` active T0 pointers), `27` human-paraphrased (`origin:human`) answerable questions + `1` unanswerable held-out question, budget `1,200` (full breakdown in [`07-evaluation.md`](07-evaluation.md) §6):

| Encoder | p50 / p95 | recall@1 | recall@5 | recall@10 | lenient@10 | MRR | `overlap:0` recall@10 (`n=5`) | tokens / answered | `false_sufficient` |
|---|---|---|---|---|---|---|---|---|---|
| `fastembed:BAAI/bge-small-en-v1.5` | 298 / 532 ms | 0.370 | 0.593 | 0.667 | 0.741 | 0.465 | 0.600 | 1,485 | 0.00 |
| `hash-768-v1` | 97 / 143 ms | 0.296 | 0.444 | 0.556 | 0.630 | 0.366 | 0.200 | 1,876 | 0.00 |
| `fts-only` | 93 / 168 ms | 0.296 | 0.519 | 0.519 | 0.593 | 0.384 | 0.000 | 1,976 | 0.00 |

Real-session T0 pointer precision (`n = 51` labeled, `4` unsure): **`0.922`** overall (Wilson 95 % CI `[0.815, 0.969]`).

---

## 8. Step 5 — Set v1.0.0 Thresholds & Close Issue #14

Compare your `origin:human` and `pointer_precision` numbers against the v1.0.0 decision checklist:

| Metric | Original aspirational target | Decision rule for `v1.0.0` |
|---|---|---|
| `false_sufficient` on unanswerable | `0.00` | **Hard gate**: must remain `0.00`. |
| Unanswerable abstained (`INSUFFICIENT`) | `>= 6/7` (~0.86) | Tune `MIN_TERM_COVERAGE_*` in `src/koku/memory/recall.py` if below target without degrading `recall@5`, or document measured rate as a known limit. |
| Hard / `origin:human` `recall@5` | `>= 0.85` (or calibrated semantic floor) | Record measured `hash` vs `onnx` (`+bge-m3`) floor and McNemar p-value; document recommended encoder (`fastembed`) for semantic recall. |
| T0 pointer precision (real labeled sample) | `>= 0.70` overall | Identify any noisy pointer kind (e.g. `open_thread`) for rule tightening in `src/koku/pointers/rules.py` or accept with documented precision. |

To close `#14`:

1. Append your aggregate table (date, session/question counts, encoder metrics, `origin:human`, T0 pointer precision) to [`07-evaluation.md`](07-evaluation.md).
2. Update the `#14` status and final `v1.0.0` go/no-go thresholds in [`11-v1-readiness-review.md`](11-v1-readiness-review.md).
3. Verify `git status` shows **no** files under `.koku/heldout/private/` before committing.
4. Post the aggregate summary on [Elmorralito/Koku-MCP#14](https://github.com/Elmorralito/Koku-MCP/issues/14) and close the issue.
