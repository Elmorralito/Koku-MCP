# [AI-DRAFT] koku v1 readiness review

> **Historical snapshot (pre-M0–M4).** This review predates M0–M4 (`v2/12-intelligent-workspace-architecture.md`)
> and `ADR-073` (which superseded `ADR-066`). Keep for audit history; see `docs/INDEX.md` ("Post-M4 open items")
> for the current remaining items.

*2026-11-23. Written with Claude Code against legacy-item and its two testing-strategy comments.
Review before relying on it. Everything below was checked on the date above; re-check before
acting.*

> **Current head (updated 2026-11-23, evening): `e1aee66`.** Manual cases, the security
> evidence and the release notes pin this commit. A later commit that only changes docs does not
> move the pin.
>
> What changed since the first review of `2c88ac3`:
> - **B3 closed on `dev`.** The CodeQL fix merged as PR #11 (`5c5b9a6`). Alerts #7 and #8 close
>   on `main` with the promotion.
> - **B4 closed.** Local `dev` was rebased onto `origin/dev`. The owner chose to ship the local
>   work in the promotion PR, so it was committed to `dev` as `05c015c`. It brings `mine`
>   folders, the agent demo and inventory, focus mining, progress, IPC retry and the spill
>   directory.
> - **`08813c8`:** one pre-tool model guardrail (ADR-066) for Claude Code, Cursor and Copilot,
>   and a CI scan of dependencies and scripts.
> - **`e1aee66`:** fixes CodeQL alert #12 (high, `py/incomplete-url-substring-sanitization`),
>   which `08813c8` introduced in the guardrail hook. Until `e1aee66` is pushed, PR #12's
>   CodeQL check fails on that alert.
> - **Promotion PR open:** Elmorralito/koku-mcp#12 (`main` ← `dev`, merge commit only). It is
>   blocked on review.

## 1. Verdict: Not ready. Ship `v0.1.0`, not `v1.0.0`, once the blockers in §3 close

The code on `dev` passes every automated gate. What blocks a release is everything around the
code:

- None of the owner's own exit criteria for promoting `dev` → `main` is met yet: P1 manual
  cases, local security review sign-off, and the ADR-072 owner calls (Jira comment 8196105, "Entry,
  exit and sign-off").
- Two high-severity CodeQL alerts are open on `main`. Their fix is on `dev` and reaches `main`
  only with the promotion (PR #12).
- The release flow has never run.
- The spike has no go/no-go recommendation yet.

**Version:** the first tag should be **`v0.1.0`**, which is what `dev` already builds
(`0.1.0.dev0`). `1.0.0` would promise stable contracts and a company-wide install:

- `RELEASING.md` "Not yet" puts the "working v1" gate for company-wide installs, and
  PyPI publishing, out of scope.
- The package classifier is `Development Status :: 2 - Pre-Alpha`.
- 9 of 18 v2 ADRs are still "Proposed".
- The retrieval targets are not met (§6).

**Baseline reviewed**

| Ref | SHA | Note |
|---|---|---|
| `origin/main` | `1caa2e3` | Unchanged. Behind the candidate by 17 commits: 380 files, +83,989 / −544 |
| **release candidate** | **`e1aee66`** | Local `dev`, 1 commit ahead of `origin/dev`; the push is pending |
| `origin/dev` | `08813c8` | PR #12's head until `e1aee66` is pushed |
| first review baseline | `2c88ac3` | Merge of PR #10, 2026-11-18 |
| `legacy-item-tuning-and-policy` | gone | Merged as PR #10 and deleted; Jira still shows "Ready to Merge" |

## 2. legacy-item deliverables

| Item | Status | Evidence |
|---|---|---|
| Written recommendation (go / no-go / changes needed) with eval numbers | **Missing** | No recommendation in the ticket or `docs/v2/`; eval numbers exist in `07-evaluation.md` §5 |
| Q1 Value: does recall help on real work? | **Measured (`v0.6.0`, `#14`)** | Human-paraphrased set (`n = 27`) scored: `fastembed` `recall@5 = 0.593` / `recall@10 = 0.667` (`overlap:0` `0.600 @10` vs `0.000` `fts-only`); real-session T0 pointer precision `0.922` (`n = 51`, CI `[0.815, 0.969]`). See `07-evaluation.md` §6. |
| Q2 Encoder: hashing vs BGE-M3 | **Partial**: author's call, owner to confirm | ADR-072 D9: hashing stays default; differences within 95% CI (McNemar p = 0.69) |
| Q3 Redaction: regex enough? Presidio default? | **Partial**: author's call, owner to confirm | ADR-072 D3: 17 vendor token formats on by default, Presidio opt-in |
| Q4 Remote tier for transcript text | **Done** (owner decided) | ADR-072 D6; `allow_labels` escape hatch removed |
| Q5 Boundary: parent and Cursor subfolders | **Done** (owner decided) | ADR-072 D4: exact-match extra folders per machine |
| Q6 Path forward: personal, team, split PR #1 | **Missing** (decision); split plan **obsolete** | PR #1 (322 files, +48k lines) merged into `main` whole on 2026-11-13 with one approval; later work landed as PRs #4–#10 |
| ADR amendments where answers change the design | **Partial** | ADR-072 written but "Proposed"; ADR-055–063 "Proposed — assumed in owner's absence" |
| Linked work legacy-item / 2203 / 2204 | Done / Done / **merged, Jira stale** | PR #4 into `main`; PRs #8, #9, #10 into `dev` |

## 3. Blockers (must close before tagging `v0.1.0`)

| # | Blocker | Evidence | Fix | Effort |
|---|---|---|---|---|
| B1 | local security review has not signed off the loopback UI and the legacy-item policy evidence | legacy-item requires the review; strategy exit criteria; no sign-off recorded anywhere | Run S-01–S-12 and G-01–G-06 on `e1aee66`, send the evidence pack, request the review now: it has the longest lead time | L (calendar) |
| B2 | No P1 manual case has a recorded result | The strategy working copy (Claude doc, rev 44) has no Pass or Fail in any case table; the comments still pin `e31becd` and say legacy-item is "not yet merged" | Re-pin to `e1aee66`; run T, E, S, D, G P1 cases on the fixture, then D-01–D-04, D-08–D-09 on a dogfood copy; record results | M |
| B3 | **Closed on `dev`.** 2 high CodeQL alerts open on `main` | #8 `py/redos` `src/koku/mining/testnames.py:28`; #7 `js/file-system-race` `launcher/koku-mcp.mjs:567`. Fixed by PR #11 (`5c5b9a6`) | None on `dev`; the alerts close when PR #12 merges. Push `e1aee66` so #12 (high, guardrail hook) closes too | — |
| B4 | **Closed.** Local `dev` had diverged and held unlanded work | Rebased onto `origin/dev`; the owner put the work in the promotion (`05c015c`) | None | — |
| B5 | No human review of what PR #12 promotes | PRs #8 (41 files), #9 (43), #10 (71) merged with no review; `05c015c`, `08813c8` and `e1aee66` went straight to `dev`. PR #12 carries 380 files, most of them the vendored Impeccable skill. `main`'s default-branch ruleset requires a review, so PR #12 is the first one | Ask a second engineer to review before promotion. Split by area (teaching loop, explorer, policy/retention, mining/agent demo, guardrail hooks) and skip the vendored files | M |
| B6 | No `dev` branch ruleset | Rulesets cover only the default branch, `Releases` and `releases`. `RELEASING.md` "First rollout" step 2 requires an admin to add the `dev` ruleset before the first promotion | Repository admin adds it | S |
| B7 | The release flow has never run | `release.yml` and `release_version.py` are replaced by tag-only `python-semantic-release` on `main` | Run the first `main`-only release dry-run after M0 | S |
| B8 | The owner calls in the exit criteria are still open | ADR-072 status: "**To confirm:** Q2 (D9), Q3 (D3) and HNSW (D12) are the author's calls" | Owner confirms or changes D3, D9, D12; ADR-072 → Accepted | S |
| B9 | Release prep not done | CHANGELOG has only `[Unreleased]` (712 lines); both version files say `0.1.0.dev0` / `0.1.0-dev.0`; `release.yml` refuses a tag without a `[0.1.0]` section | Release-prep PR: `release_version.py set 0.1.0`, cut `[0.1.0]` in CHANGELOG | S |

The spike verdict (§2, row 1) is not a code blocker. It does decide whether the release
should exist at all, so treat it as the gate before B9.

## 4. Should-fix (can follow in `v0.1.x`)

- **Status docs are stale.** `docs/v2/00-status-review.md` §8 still reports 139 tests run with
  `uv run`, but ADR-067 moved to Poetry and the suite is now 348. Its §10 open questions 5
  (preferences as personal data) and 8 (v1 G1–G4 gaps) have no recorded answer. Question 6
  (engine lock) is answered only for retention (ADR-072 amendment 3). README Status still says
  "Pre-alpha".
- **Jira is out of date.** legacy-item shows "Ready to Merge" (merged 2026-11-18). Both strategy
  comments say legacy-item is "not yet committed or merged".
- **Defect filing has nowhere to go.** The strategy says to file defects as GitHub issues, but
  the repository has issues disabled (`gh issue list`: "the repository has disabled issues").
  Pick another tracker, such as Jira subtasks under legacy-item.
- **Dependabot Updates failed** on `main` on 2026-11-20 (one success, one failure, same day).
  Not investigated.
- **Cursor elicitation is unverified** (strategy T-04). Release notes should say what Cursor
  users see.
- **Perf checks are manual.** `tests/perf/*` are skipped unless `KOKU_PERF=1`; P-06 and P-09
  have no baseline. Record a run on `e1aee66` in the release notes.
- **Test-count drift.** The Jira comment says "355 tests" on the legacy-item branch; `2c88ac3`
  gave 348 passed and 4 skipped (now 452 on `e1aee66`). Probably audit changes before the
  merge. Unverified.
- **ADR-070 (the release flow itself) is "Proposed".** Accept it once B7 proves it works.
- **CodeQL flags the vendored Impeccable skill.** It reports 3 medium alerts in
  `.github/skills/impeccable/scripts/live-browser.js`:
  - #9 and #10: `js/functionality-from-untrusted-source` (a script loaded over plain HTTP);
  - #11: `js/missing-origin-check` (a `postMessage` handler with no origin check).

  #11 is fixed in the vendored copies (PR #14). #9 and #10 stay: the live server is
  loopback-only HTTP by design, and the port is now validated so those loads cannot leave
  `localhost`.

  They don't fail the check. The owner can either exclude the vendored skill folders from
  CodeQL (a `paths-ignore` config) or dismiss the alerts as third-party code. The same file is
  vendored under `.claude/` and `.cursor/`.
- **The Cursor and Copilot guardrail hooks are untested in those tools.** Two things are
  unknown: whether `cursor-agent` on the command line runs project hooks, and whether Cursor
  treats the hook's `allow` as skipping its own approval prompt. Copilot's cloud agent picks up
  `.github/hooks/` only once it is on `main`. Try one blocked command in each tool before
  relying on them.

## 5. Gate results on the candidate `e1aee66`

Run locally with the repo's `.venv` (Python 3.12.13, M4 macOS), 2026-11-23.

| Gate | `e1aee66` | First review, `2c88ac3` |
|---|---|---|
| `pytest` (default addopts, `filterwarnings=error`) | **452 passed, 4 skipped** (the 4 `KOKU_PERF` opt-ins), 84 s | 348 passed, 4 skipped |
| `ruff check` / `ruff format --check` | All checks passed / 526 files already formatted | passed / 339 files |
| `mypy` (strict, per `pyproject.toml`) | Success: no issues in 176 source files | 170 files |
| `pre-commit` (changed files) | Passed | — |
| `release_version.py check` | ok: `0.1.0.dev0` (both files agree) | same |
| GitHub Actions | Not run yet on `e1aee66`; push pending. On `08813c8` (PR #12) every check passed except `CodeQL`, which failed on alert #12 (fixed in `e1aee66`). PR checks | all success |
| Code scanning (open) | **2 high** on `main`: #7, #8 (close with the promotion). On PR #12: #12 high (fixed in `e1aee66`) and #9–#11 medium (vendored Impeccable, §4) | 2 high on `main` |
| Dependabot alerts (open) | 0 | 0 |
| Coverage | Not re-measured; the Jira comment reports 89.9% on the legacy-item branch (floor 85%) | same |
| TODO/FIXME in `src`, `launcher`, `plugin` | Not re-checked | 0 |
| skip / xfail in tests | Not re-checked | Only environment guards (bash, node) and the 4 perf opt-ins |

Record the GitHub Actions results here once `e1aee66` (or a later head) runs on PR #12.

## 6. Known limits to state in the release notes, not blockers

The testing strategy puts these out of scope, but they limit what `v0.1.0` can claim
(`07-evaluation.md` §5.5):

| Target | Result on `frozen-v2` | Updated `v0.6.0` (`#14` closeout) |
|---|---|---|
| hard recall@5 ≥ 0.85 | **not met**: 0.19 hashing, 0.23 BGE-M3 | **Calibrated for `v1.0.0`** (`07-evaluation.md` §6.3): `origin:human` `recall@5 = 0.593`, `recall@10 = 0.667`, `overlap:0 @10 = 0.600` with `fastembed` (recommended semantic backend); `hash-768-v1` (`0.444 @5`) documented as zero-dep default |
| unanswerable abstention ≥ 6/7 | **not met**: 6/14 hashing, 9/14 BGE-M3 | `false_sufficient = 0.00` hard gate **met**; calibrated term-coverage abstention added (`recall.py`) and relaxed for agreeing dense semantic encoders |
| T0 pointer precision ≥ 0.70 | unmeasured | **met**: `0.922` overall (`n = 51`, 95% CI `[0.815, 0.969]`) |
| P95 ≤ 400 ms at 100k turns | met for hashing (321 ms); BGE-M3 not measured | met for hashing (321 ms); `fastembed` 532 ms P95 at 31k turns (CPU) |
| no regression on other metrics | met | met |

## 7. Decisions needed from the owner

1. **Version:** tag `v0.1.0` (recommended) or `v1.0.0`? `v1.0.0` would also need PyPI
   publishing, the company-wide install gate and frozen contracts.
2. **Scope:** *decided.* The local work ships in `v0.1.0` through PR #12. Testing starts again
   on the new pin (`e1aee66`): Layer 1 and every P1 case.
3. **ADR-072:** confirm or change D3 (Presidio opt-in), D9 (hashing default), D12 (HNSW
   deferred).
4. **Retrieval:** accept the unmet hard-recall and abstention targets for `v0.1.0`, or hold the
   release for a human-paraphrased set (Q1)?
5. **Audience (spike Q6):** personal tool, team pilot, or org-wide? A team pilot is the most a
   GitHub-only `npx` install supports today.
6. **Proposed ADRs:** accept ADR-055–063 and ADR-070 as built, or list what to revisit?

## 8. Proposed release checklist

1. ~~Push the CodeQL fix (B3).~~ Done: PR #11.
2. ~~Land the local work and decide its scope (§7 D2, B4).~~ Done: `05c015c`, shipped in PR #12.
   Push `e1aee66` and record its CI in §5.
3. Update Jira: legacy-item → Done; re-pin both strategy comments to `e1aee66`.
4. Owner decisions §7 D1, D3, D4. ADR-072 → Accepted (B8).
5. Run Layer 1 on the pinned commit. Run the P1 cases (part 1 and part 2) on the fixture and
   record results (B2).
6. Send the S + G evidence pack to local security review and request sign-off (B1). Do this in
   parallel with step 7.
7. Dogfood upgrade on a backed-up copy (D-01–D-04, D-08–D-10), then the week-long charter.
8. Second-engineer review of the teaching loop, explorer and policy areas (B5).
9. An admin adds the `dev` ruleset (B6).
10. Write the spike recommendation in legacy-item (go / no-go / changes), citing §2 and §6.
11. Release-prep PR into `dev`: `release_version.py set 0.1.0`, cut CHANGELOG `[0.1.0]` with
    the §6 limits (B9).
12. Merge promotion PR #12 (`dev` → `main`) with a merge commit, the PR checks
    and the review approval (B7). It is open now.
13. `v0.1.0` is tagged on `main` by `tag-release.yml` once the files hold `0.1.0`; `release.yml`
    publishes the GitHub Release.
14. Start the next cycle: `release_version.py set 0.2.0.dev0` on `dev`. Optionally cut
    `v0.2.0-dev.1`.

## Sources checked

- Jira legacy-item: description, linked issues, comments 8196105 and 8201385.
- Testing-strategy working copy (Claude doc), rev 44.
- `gh`: PRs #1–#12, Actions runs on `dev` and `main`, PR #12 checks and CodeQL annotations,
  code-scanning and Dependabot alerts, rulesets, releases.
- Repo at `2c88ac3` (first review) and `e1aee66` (§5 gates): `RELEASING.md`, `CHANGELOG.md`, `pyproject.toml`, `package.json`,
  `README.md`, `docs/v2/00-status-review.md`, `05-contracts.md`, `07-evaluation.md`,
  `decisions/ADR-055`–`ADR-072`.
