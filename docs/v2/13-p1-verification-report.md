# 13 — P1 Verification, Performance & T0 Evaluation Report (#12, #13, #14)

*Date: 2026-12-26. Base commit: `354e088` (`origin/main`, post-`v0.2.3`).*

This report records the automated verification evidence, cold-start benchmark progress, and
synthetic paraphrased T0 pointer evaluation added for P1 issues `#12`, `#13`, and `#14`, and
explicitly lists the remaining manual/human steps that cannot be automated in CI.

---

## 1. Issue #12 — Security, Loopback UI, and Hook Verification

### Automated Suites (passed, 187/187)

Executed outside the sandbox proxy so loopback HTTP servers bind and answer directly:

```bash
PYTHONPATH=src pytest -q --tb=short \
  tests/security/ \
  tests/test_agent_hooks.py \
  tests/test_m2_plugins_and_transport.py \
  tests/test_m4_teaching_and_flight_deck.py \
  tests/test_explore_surfaces.py \
  tests/test_teach_surfaces.py
```

Result: **187 passed in 122.98s** (0 failed).

Covers:
- Single policy decision point, `MODEL_CLIS` / `NOT_CONNECTORS` enforcement (`ADR-073`), no secret
  leaks, and full `Locality x Sensitivity` matrix (`tests/security/`).
- Optional fail-closed OS user-presence gate (`R2-04`, `tests/security/test_presence.py`).
- Pre-tool guardrail hook enforcement and unreadable-call refusal (`tests/test_agent_hooks.py`).
- `ProviderMembrane`, AuthZ grants, R2-04 TTY/token checks, and loopback MCP transport
  (`tests/test_m2_plugins_and_transport.py`).
- Loopback Flight Deck UI, Teach UI, and Graph Explorer strict CSP / `Host` / `Origin` /
  single-use launch-key protections (`tests/test_m4_teaching_and_flight_deck.py`,
  `tests/test_explore_surfaces.py`, `tests/test_teach_surfaces.py`).

### Manual Items Still Pending (human action required)

- [ ] Formal human security sign-off on the loopback UI and policy evidence pack (`S-01`–`S-12`,
  `G-01`–`G-06`).
- [ ] Manual P1 QA walkthrough on a dogfood copy of a real vault.
- [ ] Live Cursor editor checks: confirm elicitation dialog behavior (`T-04`) and one blocked
  command under `.cursor/hooks.json`.

---

## 2. Issue #13 — Engine Cold Start Optimization & Baseline

### Change Applied

Deferred `from koku.engine import brain` inside `Encoders.get(root)`
(`src/koku/services/encoders.py`) so starting `koku engine` does not eagerly import all source
adapters (`claude_code`, `cursor`, `gemini_cli`, `antigravity`), pointer rules, and redactor
modules before encoding is needed.

Combined with PR #23/#24 (`daemon.py` lazy `http_mcp`, `keys.py` lazy `keyring`) and PR #26
(`vector/index.py` batched `executemany`), measured `tests/perf/test_engine_startup.py` on this
Linux Python 3.14 environment (`KOKU_PERF=1`):

| Stage | Median cold start | Max (n=5) | Target |
| --- | ---: | ---: | ---: |
| Before lazy `keyring` | 3,318 ms | 3,722 ms | ≤ 1,500 ms |
| After lazy `http_mcp` + `keyring` (PR #23/#24) | 2,809 ms | 3,016 ms | ≤ 1,500 ms |
| After lazy `encoders.py` → `brain` (this PR) | **2,638 ms** | **2,775 ms** | ≤ 1,500 ms |

### Remaining Gap

`duckdb` + `koku.engine.service` + `koku.security` eager imports remain the floor on this Linux
Python 3.14 VM. Re-measure on reference hardware (Apple M4 / macOS) before deciding whether to
revise the `1,500 ms` target or defer additional imports inside `engine/service.py`.

---

## 3. Issue #14 — Synthetic Paraphrased Eval & T0 Pointer Precision (Spike Q1)

Added a checked-in, zero-secret synthetic benchmark covering 16 cases (11 positive across
`decision`, `who_decided`, `preference`, `correction`, `open_thread`, bilingual ES/EN; 5 hard
negatives including assistant-only prose, questions, and status statements):

- Fixture: `tests/fixtures/eval/t0_paraphrased.json`
- Test: `tests/test_t0_precision_eval.py` (enforces `precision >= 0.70`, `recall >= 0.70`)

Measured result (`PYTHONPATH=src pytest -s -q tests/test_t0_precision_eval.py`):

| tp | fp | fn | tn | Precision | Recall | F1 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 11 | 0 | 0 | 5 | **1.00** | **1.00** | **1.00** |

### Scope Note (ADR-062)

This synthetic suite prevents T0 rule regressions in CI. It does **not** replace the private,
local-only `koku eval --live` run against human-paraphrased real sessions needed to settle hashing
vs BGE-M3/ONNX recall on semantic paraphrases.
