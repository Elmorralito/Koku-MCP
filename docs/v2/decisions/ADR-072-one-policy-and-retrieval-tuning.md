# [AI-DRAFT] ADR-072: One declared policy, and tuning recall in the agent↔MCP loop

**Status:** Accepted (owner confirmed post-M4, 2026-12-26; D3 Presidio opt-in, D9 hashing default, D12 HNSW deferred). Original draft (2026-11-18). Answers spike Q2 (encoder), Q3 (redaction), Q4
(remote tier) and Q5 (boundary), and open question 7 (retention) of `../00-status-review.md`.
The owner decided Q4, Q5 and retention. **To confirm:** Q2 (D9), Q3 (D3) and HNSW (D12) are
the author's calls, from the measurements below. Numbers: `../07-evaluation.md` §5.
Builds on ADR-068 (service layer, `PolicyService` seam), ADR-066 (models only through three
CLIs), ADR-057 (boundary), ADR-059 (forgetting) and ADR-062 (live eval).

## Context
- The guardrails lived in at least eight places with no declared policy: the remote gate,
  `require_model_cli`, `NOT_CONNECTORS`, boundary admission, the sensitivity checks of recall,
  the explorer and the teaching protocol, the preserve gate, and the redactor. `PolicyService`
  (ADR-068) was a seam that nothing called.
- The remote gate had a per-call `allow_labels` escape hatch that let `confidential`,
  `personal` and `sealed` text leave the machine. No caller used it.
- Recall, `ctx_pointers` without a topic and `ctx_get` did not check a node's label at all;
  only the explorer and `ctx_explain` withheld a sealed node.
- Retention had no limit: koku kept redacted transcripts forever, while Claude Code deletes
  its own after 30 days.

## Decision

### D1. One declared policy (`src/koku/security/policy.py`)
Every label-dependent gate decides through one function in this module, and the policy reads as
data. The gates that do not depend on a label each have one enforcing function, kept where it
was (`require_model_cli`, `refuse_non_connector`, `looks_like_secret`, `Boundary.admits`), and
count their decisions into the same tally:

| Label | Stored | Recall (agent) | UI / `ctx_explain` | Teaching | Remote model CLI | Preserve |
|---|---|---|---|---|---|---|
| `public` | yes, redacted | yes | text | every action | only with `--remote` | yes |
| `internal` | yes, redacted | yes | text | every action | only with `--remote` | yes |
| `confidential` | yes, redacted | yes | text | every action | never | opt-in |
| `personal` | yes, redacted | yes | text | every action | never | opt-in |
| `sealed` | yes (the Me node) | only when its scope is named | placeholder | undo, unlink | never | opt-in |

- **One decision point.** `security.policy.remote`, `recallable`, `shows_text`, `teach` and
  `preserve`. Their callers: `mining.remote_gate` (remote), `memory.recall`,
  `engine.brain.list_pointers` / `get_node` (recall), `memory.graph` and `memory.teach`
  (display, teaching), `engine.preserve` (preserve), `services.me` (the sealed Me scope). A
  test fails when any other module compares a value with the sealed label.
- **Labels only go up.** `strictest` gives derived text (an episode, a session, a pointer, a
  personal-data turn) the strictest label of its sources. Ranking labels this way is labelling,
  not a gate; it lives in the policy too.
- **Fail closed.** An unknown label gets the sealed rule.
- **No escape hatch.** `allow_labels` is removed from the remote gate, the three CLI clients
  and the provider factory. `confidential`, `personal` and `sealed` never leave the machine.
- **ADR-066 stays where it is enforced.** `MODEL_CLIS` and `require_model_cli`
  (`mining/cli_provider.py`), and `NOT_CONNECTORS` (`resolvers/mcp_caller.py`), are unchanged.
  The policy holds a declared copy of `MODEL_CLIS`, and a test fails if the two differ.
- **New teaching refusal.** `CTX-TCH-097`: a sealed node accepts only undo and unlink, and
  `koku memory forget` removes it. Its text is never shown, so a person cannot review an edit
  to it. Both ends of a link and the second node of merge or keep_both are checked.
- `koku policy show` prints the policy.

### D2. An audit of decisions, with codes and counts only
- Every decision is counted in a process-wide tally keyed by gate, label, outcome and a fixed
  code.
- The engine folds the tally into `<data>/audit/policy.jsonl` at most every 10 minutes from the
  scheduler, and on close. Today's counts are added to today's rows, rows older than 400 days
  are dropped, and the file is replaced atomically. That is about one row per gate and label
  per day, not one per tick.
- The folder is created 0700 and the file 0600.
- A row is `{day, gate, label, outcome, code, n}`. It holds no text, query, path or id.
- A failed write puts the counts back.
- `koku policy audit --days N` sums the file and the unsaved counts.
- The remote gate's own per-call log (`audit/remote.jsonl`) is unchanged.

### D3. Redaction (spike Q3): extra vendor formats on by default, Presidio stays opt-in
Measured on 1,500 real turns from this machine (counts only):

| Stage | Cost per turn | First ingest of 60k turns | Notes |
|---|---|---|---|
| Regex (credentials, personal data, home path) | 0.48 ms | ~30 s | the default |
| Presidio + spaCy `en_core_web_lg` | 16 ms mean (P50 3.9, P95 96 ms) | ~16 min | plus a 4.2 s model load and ~1 GB of memory |

- Presidio tagged 1,060 `PERSON` and 773 `DATE_TIME` spans in those 1,500 turns, mostly code
  identifiers and timestamps. Redacting them would cost recall.
- So the default adds `EXTRA_TOKENS`: 17 vendor token formats after the gitleaks rule set. They
  cover Atlassian, Databricks, DigitalOcean, Shopify, PyPI, Docker Hub, Linear, Postman, Doppler,
  Grafana, New Relic, Mailgun, Twilio, Square, LaunchDarkly SDK keys, Sentry DSNs and age keys.
- Each format has a fixed prefix and a bounded quantifier; a hostile input of 20,000 characters
  takes about 3 ms. Each pattern leads with its literal prefix and checks the word boundary
  behind it, so the regex engine searches for the prefix: the 17 formats add about 2 % to
  redaction time (a leading `\b` made it 65 %).
- No gitleaks binary is added; it would be a native dependency and an update channel.
- Presidio stays opt-in, as before.

### D4. Boundary (spike Q5): extra folders, per machine, by exact match
- `koku policy boundary add|remove|list FOLDER` keeps extra folders for an environment in this
  machine's encrypted registry. They are never kept in the committed `.koku/config.yaml`, so a
  cloned repository cannot widen what is read.
- A session is admitted when its folder is the root or below it (unchanged), or **exactly** one
  of the extra folders.
- "Exactly" because an extra folder is usually a parent: "below it" would admit every sibling
  project.
- Claude Code reads only the extra folder's own project directory. Cursor composers, agent
  transcripts and legacy tabs use the same rule.
- A folder that is, or lies inside, another registered environment's root is refused: its
  sessions belong to that environment, maybe under a stricter label.

### D5. Retention: 365 days by default
- Each ingest cycle forgets up to 10 whole sessions whose last turn is older than
  `max_age_days` (default 365), checking for a waiting request between them, through the
  ADR-059 forget cascade. That cascade covers:
  - text and vectors;
  - episode summaries and links;
  - citing pointers;
  - tombstones, so the source is not read back in;
  - a scrub of the teaching log.
- One teaching-log row with actor `retention` lists the sessions.
- An undated session ages from when koku first read it.
- What newer sessions still back is not lost: a person's pointer keeps its newer evidence and
  its text; a derived pointer is forgotten (its text may quote the expired turn) and the
  episodes holding its newer evidence are queued for the pointer rules, which rebuild it.
- `memory.retention.max_age_days` in `.koku/config.yaml` may only **lengthen** retention. A
  shorter value or `0` is ignored: a cloned repository must not be able to wipe a teammate's
  memory or turn the limit off.
- `koku policy retention DAYS|0|default` sets this machine's value (`0` off, else at least 30
  days) in the registry; it wins over the default and the config.
- **On upgrade, everything older than a year is forgotten over the next cycles**, 10 sessions
  a cycle.

### D6. Remote tier (spike Q4): confirmed unchanged
Transcript-derived text may reach a model only:
- on an explicit `--remote`;
- through the claude, cursor-agent or copilot CLI;
- when labelled `public` or `internal`.

D1 makes the last condition structural.

### D7. Recall fusion: `RRF_K` 60 → 120, `POINTER_BOOST` 1.15 → 1.4
- **How it was tuned.** A local harness built the throwaway live-eval environment once and
  scored each variant on the frozen set `frozen-v2` (78 questions: 64 answerable, 14
  unanswerable). The winner was then checked on the older `frozen-v1` set (42 of its 46
  questions still resolvable in the harness's 400-session sample; 38 in the official 200-session
  run). The
  two sets share sessions, so this is a partial check against overfitting, not an independent
  one.
- **Kept** (tuning-harness numbers; the official runs are in `../07-evaluation.md` §5):

  | Change | Hashing, recall@5 (v2 / v1) | BGE-M3, recall@5 (v2 / v1) | Keyword only, recall@1 (v2 / v1) |
  |---|---|---|---|
  | before | 0.41 / 0.57 | 0.45 / 0.60 | 0.31 / 0.37 |
  | `RRF_K` 120 and `POINTER_BOOST` 1.4 | 0.45 / 0.60 | 0.48 / 0.63 | 0.31 / 0.43 |

- **Measured and rejected:**
  - Vector weight 2–3 and keyword weight 2: within ±1 question, or worse.
  - `RRF_K` 20.
  - `CANDIDATES` 120: helped hashing on v2, hurt BGE-M3 on v1.
  - Word-start keyword matching: no gain, and P95 rose from 96 ms to 231 ms.
  - Pseudo-relevance feedback (query expansion from the top 3 or 5 nodes): no gain, and P95
    doubled.
- The fusion weights stay in `memory/recall.py` (`VECTOR_WEIGHT`, `KEYWORD_WEIGHT`, both 1.0),
  and the explain-recall formula shows them.

### D8. Abstention: the agreement check stays; a similarity threshold was measured and rejected
- **The threshold idea.** Abstain when the best vector cosine is below a per-encoder threshold.
- **On the generated questions it looked strong.** With hashing at < 0.45: 12/14 unanswerable
  abstained, against 8/64 answerable wrongly abstained.
- **It does not transfer.** With the hashing encoder, cosine is word overlap. A natural
  question in other words than the answer ("which package manager for the frontend") scores
  0.30, as low as an unanswerable one.
- **BGE-M3 does not separate either.** Unanswerable questions scored 0.64–0.69 (quartiles), and
  a quarter of the answerable ones scored below 0.68.
- **So the agreement check stays.** Today it abstains on:
  - with hashing: 6/14 unanswerable, at 8/64 answerable wrongly abstained;
  - with BGE-M3: 9–11/14 unanswerable, at 15/64 answerable wrongly abstained.
- **The ticket's ≥ 6/7 target is met by neither encoder without refusing many more answerable
  questions.** The next lever is human-paraphrased questions (`origin: human`) and the teaching
  loop's unanswered-question signal as labels.

### D9. Encoder (spike Q2): hashing stays the default, BGE-M3 is the opt-in, warmed at start
- **BGE-M3 against hashing on `frozen-v2`, with the D7 settings:**
  - recall@5: 0.48 vs 0.45;
  - hard recall@5: 0.23 vs 0.19;
  - unanswerable abstained: 9/14 vs 6/14;
  - answerable wrongly abstained: 15/64 vs 8/64;
  - P95: 116 ms vs 95 ms.

  On paired hit@5 the difference is not significant (exact McNemar p ≈ 0.7).
- **Its cost:**
  - about 15 ms per embedded node on real turns (140 s for 9.6k nodes; a synthetic benchmark of
    longer texts gave about 50 ms), about 15 minutes for a 60k-turn
    history;
  - about 2 GB of memory;
  - the `[mining]` extra and cached weights.
- Not enough evidence to make it the default without a human-paraphrased set. **Owner to
  confirm.**
- When it is configured (`memory.encoder: bge-m3` or `auto`), the engine now loads its weights
  at start, outside the engine lock and once only (thread-safe load). Before, the first query
  paid for the load.

### D10. What the agent receives: counts, a result cache, and push against pull
- **Counts in `memory.status`, since the engine started:**
  - `recall`: calls, repeated questions, tokens delivered, INSUFFICIENT answers;
  - `push` (hooks): calls, deliveries, statements, tokens delivered.
- **Tokens the agent actually used** cannot be seen from the engine. The delivered counts are
  the upper bound.
- **The result cache.**
  - A repeated `ctx_recall` with the same arguments is answered from an in-memory cache: 64
    entries, 5 minutes, emptied by any event (a cycle, a teaching action, a forget).
  - It is per engine, not per agent session: the engine does not know sessions, and each
    answer is the same for every session of the same person.
  - An INSUFFICIENT answer from the cache still counts as an unanswered question for teaching.
- The hooks' push was already de-duplicated per host session (ADR-046).

### D11. Extraction: stage timings and template turns
- **Stage timings.**
  - Every cycle reports `timings_ms` per stage: ingest, consolidate, link, pointers, embed,
    decay, retention.
  - Ingest also reports `ms_read`, `ms_redact` and `ms_store`.
  - The slowest stage, by far, is BGE-M3 embedding. It already yields to interactive requests
    between batches, and batch size 16, 32 or 64 makes no difference.
  - Within ingest, the store step was the slowest (8.3 s for 25.8k turns: one `INSERT` per
    turn). New turns are now written in multi-row inserts of 200: store took 4.2 s, and
    ingest went from about 1,480 to about 2,230 turns per second.
- **Template turns.**
  - Before: a user turn was a template only when repeated verbatim in three sessions.
  - Now: text of 40 characters or more is a template when it is the same in three sessions up
    to UUIDs, digit-bearing hex ids, timestamps and paths. Plain numbers are kept: "use bucket
    1" and "use bucket 2" are a person speaking.
- **T0 precision is not measured here.** Pointers can be `personal`, and labelling them in a
  model session would send them off the machine. A person labels `pointers_to_label.jsonl`
  (ADR-062).

### D12. HNSW: deferred (verified 2026-12-26, #19)
- DuckDB's `vss` extension is not bundled. Verified on `duckdb 2.0.1`:
  `SELECT extension_name, installed, loaded FROM duckdb_extensions() WHERE extension_name = 'vss'`
  returns `[('vss', False, False)]`. Turning it on means `INSTALL vss`, a runtime download of
  native code from extensions.duckdb.org, and its index persistence is experimental.
- Exact search stays for `v1.0.0` (already meets P95 ≤ 400 ms at 100k turns, 100% offline, and
  cross-platform with encrypted vaults). HNSW is reconsidered past about 200k vectors, or when
  the extension can be vendored through PyPI.

## Consequences
- The policy is one file. `tests/security/test_policy.py` checks every gate for every label,
  with the expected outcomes written out by hand, so changing the policy table needs a
  deliberate test change.
- The engine writes a small audit file, of codes and counts only.
- Two new admin methods (`admin.policy`, `admin.policy_audit`) and one environment method
  (`admin.boundary`); `API_VERSION` stays 1. A registry column `extra_folders` is added by
  `ALTER TABLE`, as before for identities.
- Upgrading users lose memory older than 365 days unless they set `max_age_days: 0`.
- Recall ranks differently: a pointer weighs more and a node found by only one ranking keeps
  more of its score. On both frozen sets, no metric regressed.
- **Two of the ticket's proposed targets are not met:** hard recall@5 ≥ 0.85 and abstention
  ≥ 6/7 (`../07-evaluation.md` §5.5). The next levers are human-paraphrased questions and
  labelled pointers, which only a person can provide.

## Audit amendments (2026-11-18)
A four-track audit (security and privacy, correctness, performance, consistency) of this change
found the issues below. Each was confirmed against the code and fixed, with a test.

| # | Severity | Finding | Fix |
|---|---|---|---|
| 1 | High | Retention forgot a pointer that newer sessions still back, and nothing rebuilt it | D5: a person's pointer keeps its newer evidence; a derived one is re-derived from the newer episodes |
| 2 | High | A committed config could shorten retention to 30 days (irreversible, tombstoned) or turn it off | D5: config may only lengthen; shortening and off are `koku policy retention`, per machine |
| 3 | High | The first retention run after upgrade held the engine lock for ~1 minute | 10 sessions a cycle, stops for a waiting request; tombstones and the citing-pointer lookup in one statement each |
| 4 | High | Template detection re-scanned every user turn in Python on every idle cycle (1.5 s at 100k turns, under the lock) | Incremental per file (only new turns), hashes instead of text, and skipped when no episode waits |
| 5 | High | A sealed environment's turns became `personal` (and recallable); pack evidence lines and `ctx_get` on a session skipped the label check | Labels only go up (`strictest`); the session roll-up never lowers `sealed`; both read paths gated |
| 6 | High | An extra folder could be another environment's root, ingesting its sessions under a weaker label | D4: refused |
| 7 | Medium | The teaching gate missed link/unlink and the second node of merge and keep_both | Every target is checked |
| 8 | Medium | A malformed or non-UTF-8 audit file lost counts and made engine close raise; the temp file followed links; the folder kept a loose mode; two flushes could race | Bad rows skipped, counts restored on any failure, `O_EXCL\|O_NOFOLLOW`, folder chmod 0700, a flush lock; the remote audit log is created 0600 too |
| 9 | Medium | `sources disable --forget` left dropped text in the recall cache; every idle cycle published an event and emptied the cache | `memory.source_set` event; a cycle is an event only when memory changed |
| 10 | Medium | The vendor token patterns added 65 % to redaction time | Literal-first patterns: about 2 % |
| 11 | Medium | "Every gate decides and is counted in one place" did not hold: boundary, model-CLI, connector and most credential checks were uncounted; the Me scope decided on its own; the sealed rule named `redo` (not an action) and `forget` (not a teaching action) | The gates count themselves; boundary refusals are counted at ingest; the Me scope asks the policy; sealed accepts undo and unlink |
| 12 | Low | A forgotten session got its title back from the source and was expired again each cycle; 7+-digit numbers were read as hex ids; `audit --days N` covered N+1 days; stale docs and a stale matrix test | Fixed; the old matrix test now checks the enforcing gates directly |

**Push delivery gap (closed after the audit).**
- **Why push was never tested.** The push tests used an approval table, which is mined as a
  `fact`. The `modify` plan pushes only rules, constraints and decisions, so every push in those
  tests was empty, and their delivery checks never ran. This predates legacy-item.
- **The new fixture.** The tests now mine a SQL schema, whose `NOT NULL` and `CHECK` clauses
  become constraints. They assert:
  - delivery, and once per session;
  - the `push` counts in `memory.status`;
  - the prompt fallback, by relative and by absolute name;
  - re-delivery after compaction.
- **What it caught.** The prompt fallback (`push.paths_in`) never recognised an absolute path,
  so a pasted `/Users/…/schema.sql` pushed nothing. It now does; URLs and numbers stay out.

## References
- legacy-item; `../00-status-review.md` §10; `../06-security-and-privacy.md`; `../07-evaluation.md`.
- gitleaks default rule set (MIT), for the token prefixes in D3.
