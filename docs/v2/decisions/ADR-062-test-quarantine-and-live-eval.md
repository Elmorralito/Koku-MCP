# [AI-DRAFT] ADR-062: v1 tests are quarantined; the live eval on real sessions is local-only

**Status:** Accepted (owner confirmed post-M4, 2026-12-26; originally drafted 2026-11-12). Extends ADR-016 and ADR-024.

## Decision
- The v1 suite moves to `tests/_legacy/` (git mv) and is excluded from collection
  (`--ignore=tests/_legacy` in `addopts`). It is kept for reference and can be run explicitly
  (`uv run pytest tests/_legacy -p no:cacheprovider -o addopts=""`).
- The new suite (`tests/unit`, `tests/property`, `tests/integration`, `tests/security`) runs on
  committed **synthetic** fixtures shaped like Claude Code JSONL and Cursor `state.vscdb`; no
  fixture holds real transcript content.
- `koku eval --live` samples the user's real sessions into a throwaway engine (temporary data
  directory, in-memory key), writes questions, answers and metrics under
  `<root>/.koku/heldout/private/live/` (gitignored), and prints aggregate metrics only. Its
  inputs and outputs are never committed. Question generation is deterministic (no model).
- YAML written by eval tooling is indented for the strict yamllint rules (`indent=2`, lists
  indented under their key).

## Consequences
- Coverage of the v1 statement engine by the new suite is thinner than the legacy suite's; the
  legacy suite remains runnable on demand.
- Live-eval questions were first built from the session's own words, which inflated lexical
  recall; see the amendment below.

## Amendment (2026-11-12, eval redesign after the audit)
The first harness overstated recall: each question was built from its gold turn's rarest words,
half were bounded to the gold's month, it ran at a 4,000-token budget, a whole episode counted as
a hit, and n = 79 gave ±0.07 intervals that nobody reported. The encoder default was then chosen
on a two-question difference. The harness is redesigned (`../07-evaluation.md`):
- **No answer words in the question.** `echo` questions are the first sentence of the
  assistant's reply to the gold turn (and that reply is excluded from the ranking); `current`,
  `cross_app` and `unanswerable` test supersession, cross-application links and abstention. The
  old questions remain as a labelled `lexical` baseline, never as the headline.
- **The product's path and defaults.** Recall runs through `brain.recall_memory` (the IPC
  handler) at the default 1,200-token budget, inside one project's boundary unless
  `--all-projects` is given. No time windows are added.
- **Strict hits.** The gold turn or a pointer citing it; the gold's own episode counts only in a
  separate lenient figure. For `current`, the answer is wrong if the superseded side ranks first.
- **Uncertainty is reported.** Bootstrap 95 % intervals on every recall@k, an exact McNemar test
  between encoders, breakdowns by source and by question–gold word overlap.
- **Held-out sessions** (15 % by default) are removed from memory before consolidation, so their
  cue sentences are honest unanswerable questions (false-sufficient rate).
- **Frozen, editable sets** (`--freeze`, `--questions-file`) keyed by the gold's raw hash, so a
  person can rewrite questions as paraphrases (`origin: human`) and runs stay comparable.
- **Pointer precision** from a labelled sample (`pointers_to_label.jsonl`, `--labels`), with
  Wilson intervals.
- The encoder default (hashing, ADR-058 amendment) stands only until this harness shows a
  significant difference; it no longer rests on the old numbers.

## Amendment (2026-11-12, owner: "reduce the tests to a manageable number")
- The quarantined v1 suite (396 tests, 79 files) is deleted. The v1 behaviour still shipped is
  kept in `tests/v1/` (21 tests in three files: storage and keys, the statement engine, the
  host surface), chosen for encryption, key recovery, plan answers, the daemon, the plugin and
  the launcher.
- The v2 suite is one file per feature (`tests/test_sources.py`, `test_redaction.py`,
  `test_memory.py`, `test_pointers.py`, `test_engine.py`, `test_eval.py`), with shared helpers
  in `tests/support.py`. Near-identical tests became one test over a table of cases that
  reports every failing case.
- Collected tests: 536 before, 98 after (one opt-in perf test); v2 module coverage stays 89 %.
