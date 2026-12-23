# [AI-DRAFT] ADR-065: Remove the review queue, model prose mining and the Phase 0 eval harness

**Status:** Accepted (owner, 2026-11-12). Supersedes ADR-016/024 (eval sets), ADR-032 (prose
extraction), ADR-041 (confirmations and rule graduation), ADR-042 (evaluator of another family)
and ADR-045 (promotion of session decisions).

## Context
The owner asked for the simplest design that serves the second brain. Three v1 features sat
outside that scope and, once the v1 suite was cut to what still ships (ADR-062 amendment), had
12-32 % test coverage: the human review queue, mining statements from document prose with a
model, and the Phase 0 eval harness (eval sets, G0 report, baseline and compaction runs).

## Decision
- **Review queue removed:** `ctx_review`, `koku review`, the confirmation digest, rule
  graduation and session promotion. Statements keep the trust mining computed; a human
  confirmation no longer raises it. `ctx_record` rejects (`CTX-REC-030`) a record whose asset is
  unknown or whose quote cannot be checked, where it used to queue it. Session decisions reach
  memory through the transcripts (pointers) instead of promotion.
- **Model prose mining removed:** `koku mine --prose`, the extraction contract, the evaluator
  and the extraction cache. Documents are mined by the deterministic (T0) miners only. Prose
  statements already stored are still marked stale when their quote leaves the file.
- **Phase 0 eval harness removed:** `koku eval check|score|baseline|compaction` and
  `docs/eval/`. `koku eval --live` (ADR-062) is the evaluation.
- Storage keeps the tables these features wrote, so existing environment files open unchanged;
  nothing reads or writes them any more.

## Consequences
- About 6,000 lines of source and the matching docs and CLI surface are gone.
- The Claude Code and Cursor CLI providers stay: pointers use them (ADR-064).
