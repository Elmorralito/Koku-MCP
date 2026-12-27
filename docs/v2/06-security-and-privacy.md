# [AI-DRAFT] Security and Privacy v2

*Extends `../archive/v1/12-security-and-privacy.md`. v2 reads the most sensitive material the
product has ever touched: the user's own conversations with coding agents, which routinely contain
pasted credentials, customer data, file contents and personal remarks.*

## 1. New assets to protect

| Asset | Where | Control |
|---|---|---|
| Redacted turn text | `mem_turns.text` (encrypted file) | redaction before write; per-turn label |
| Raw-span hashes | `mem_turns.raw_hash` | SHA-256 of the raw span; a hash of a short secret is guessable, so spans that contained a credential are hashed **after** redaction-with-salt (§3.3) |
| Pointers and preferences | `mem_pointers` | evidence required; `personal` label for preferences |
| Vectors | `mem_vectors` | as sensitive as text (inversion risk, v1 §1); same file, same key |
| Source cursors | `mem_cursors` | hold paths only |
| Live-eval questions and results | `.koku/heldout/private/live/` | gitignored; never committed (ADR-062) |

## 2. Threat model additions (STRIDE-lite)

| Threat | Vector | Control |
|---|---|---|
| Information disclosure | A secret pasted into a chat is stored, embedded, or quoted in a pointer | Redaction before storage (ADR-056); tool results never stored; pointer validation re-scans the output; security tests plant secrets in every fixture field |
| Information disclosure | Transcripts of another project (another client, a personal project) enter this environment | Boundary: only sessions whose `cwd` is inside the environment root (ADR-057), or exactly an extra folder the person listed on this machine (ADR-072 D4; never a committed file, never "below" an extra folder); counted as `outside_boundary` |
| Information disclosure | A gate forgets a label (a new read path delivers a sealed node) | One declared policy (`security/policy.py`, ADR-072 D1): recall, `ctx_pointers`, `ctx_get`, the explorer, `ctx_explain` and teaching all decide through it; unknown labels fail closed; a test fails if any other module compares a value with the sealed label |
| Information disclosure | Personal remarks become retrievable "preferences" | Preferences labelled `personal`, served only by recall tools, never pushed, never remote |
| Information disclosure | Pointer generation sends transcript text off-machine | CLI tiers only on an explicit `--remote` (ADR-064); remote gate (ADR-020) on the episode's label, deciding through the declared policy with no per-call escape hatch (ADR-072 D1); audit log; `personal`, `confidential`, `sealed` never remote |
| Tampering | A poisoned file or web page read by the agent plants instructions in the transcript ("remember that the deploy key is…") | Tool results are not stored; assistant turns have source tier 0.6 and author `ai_draft`; T0 pointers come only from **user** turns; model-tier pointers must quote cited turns; nothing becomes a guardrail without review |
| Tampering | A cloned repository's config opts the user into ingestion | Opt-in only through the CLI into the encrypted file (ADR-057) |
| Elevation | A prompt-injected agent calls forget / opt-in / ingest | Not MCP tools (05-contracts §1.4) |
| Tampering | koku writes into Cursor's or Claude Code's stores | Read-only opens (`mode=ro`, never `immutable`, ADR-063; files `rb`); tests assert source bytes are unchanged |
| Repudiation | "Why does koku think I prefer X?" | Every pointer lists evidence turns; `ctx_get PT-… evidence` shows them; `koku memory verify` re-checks hashes |
| Elevation | A prompt-injected agent changes memory through teaching | `ctx_teach` writes only after the person accepts an MCP elicitation showing the exact change; without elicitation it writes nothing (ADR-069 D1); actions are a closed set checked in the service; `forget` stays CLI-only |
| Tampering | Stored text steers the questions the agent asks | Question templates hold placeholders, the words travel in data fields with `content_policy`; the `teach` prompt says node text is data |
| Information disclosure | A secret or personal datum taught into memory | Credential check and redaction re-scan of `text` and `why`; refused, never stored half-redacted |
| Information disclosure / CSRF | The teaching UI's loopback port (ADR-069 D7) | Off by default; `127.0.0.1` only; a single-use launch key in the URL fragment, traded once at `/api/session` for a session key kept in memory (the launch key is dead after, so the copy a browser's history keeps opens nothing); the session key travels as the `X-Koku-Token` header, compared in constant time; `Host` and `Origin` checks; JSON-only bodies ≤ 64 KiB; CSP `default-src 'none'` with own script and style only; `no-store`; `textContent` rendering; idle shutdown after 15 minutes (keyed requests only keep it alive); at most 32 connections |
| Information disclosure | The explorer (ADR-071) shows the whole graph | Same server and defences as the teaching UI; `127.0.0.1` only, off until `koku explore`; reads only, writes go through preview and approval; `sealed` and forgotten nodes are placeholders with no text in any field (label, detail, chain, evidence, notes); the Me node is a withheld placeholder; paths are relative to the environment root; the explain-recall question is sent as a POST body, never in a URL |
| Denial of service | A huge view or graph in the browser | Every view is capped at 1,000 nodes (default 300) with the rest folded into clusters; turns come one episode page at a time; the layout runs within a 400 ms budget |
| Repudiation | "Who changed this, and why?" | `mem_teach_log`: actor, action, targets, why, before, after; `koku teach log`; every action but `forget` and `skip` can be undone |

## 3. Data handling

### 3.1 Minimization (what is never stored)
- Tool **results** (file contents, command output, web pages): never. The turn keeps the tool
  name and the paths of its call.
- Tool **inputs** beyond paths (the content of a `Write`, an `Edit`'s strings, a `Bash` command):
  never. A `Bash` call keeps its first word (`git`, `uv`) only.
- Model "thinking" blocks, signatures, images, attachments: never.
- Cursor's code-block diffs, context file bodies, and `richText` duplicates: never.

### 3.2 Redaction (what is changed before storage)
Credential patterns, 17 further vendor token formats after the gitleaks rule set (ADR-072 D3),
personal-data patterns, home paths, length cap (04-architecture §3). The counts per kind are kept;
matched text never is, nor is it logged. Presidio stays opt-in: measured at about 16 ms per turn
(30× the regex stages) and mostly code identifiers among its `PERSON` hits.

### 3.3 Hashing
`raw_hash = sha256(raw_span)` lets `memory verify` re-check a node against its source. When the
redactor found a credential in the span, `raw_hash = sha256(environment_salt ‖ raw_span)`, where
`environment_salt` is 32 random bytes stored in the encrypted file. A stolen hash of a short
token can then not be brute-forced without the file key.

### 3.4 Retention and forgetting
- `koku memory forget ID` deletes the node's text and vector, marks pointers that cite only it
  `forgotten`, and writes a tombstone on its `raw_hash` so re-ingestion skips it (ADR-059).
- `koku sources disable X --forget` deletes every row of that source, and scrubs the teaching
  audit rows that held its words.
- Purge (v1) deletes the file and its key: crypto-shredding covers memory too.
- Forgetting also scrubs the teaching audit log: every row that touched a forgotten pointer,
  turn, or an episode or session forgotten by id loses its before/after rows and its why
  (ADR-069 §7). The forget itself is logged by id only.
- Forgetting drops every link touching the forgotten nodes, a person's links included, and the
  file lists and derived links of the episodes that held forgotten turns (rebuilt from what is
  left by the next cycle) (ADR-071).
- Unanswered recall queries (a teaching signal) are kept redacted, in memory only, 50 per
  environment, and are lost when the engine stops (ADR-069 D6).
- Retention (ADR-072 D5): each cycle forgets up to 10 whole sessions whose last turn is older
  than `max_age_days` (default 365) through the same cascade, yielding to requests, logged with
  actor `retention`. What newer sessions still back survives: a person's pointer keeps its newer
  evidence, a derived one is rebuilt by the rules from the newer turns. A committed config may
  only lengthen retention; shortening it or turning it off (`0`) is `koku policy retention`
  on this machine.
- Recall answers are cached in memory for a repeated question (64 entries, 5 minutes); any event
  (a cycle, a teaching action, a forget) empties the cache.

## 4. Logs and telemetry
Unchanged: ids and counts only, never text. The ingest counts (`read`, `admitted`,
`outside_boundary`, `redacted:<kind>`, `tombstoned`) and stage timings (`ms_read`, `ms_redact`,
`ms_store`, `timings_ms`) are counts. The policy audit (`<data>/audit/policy.jsonl`, 0600 in a
0700 folder; ADR-072 D2) holds one row per day, gate, label, outcome and fixed code, with a count; rows older than 400 days are dropped.

## 5. Residual risks (owner to decide)
0. Teaching approvals: every local channel (CLI, socket, loopback UI) ends at the same engine,
   which cannot tell a person from an agent that runs `koku teach … --yes` through its shell
   tool with the person's shell permission. Only a host-rendered elicitation is out of the
   model's reach. An optional, fail-closed OS user-presence gate (`KOKU_REQUIRE_USER_PRESENCE=1`,
   `src/koku/security/presence.py`) is available for macOS (`LAContext`), Linux (`pkexec`), and
   Windows (Windows Hello), wired into `services/authz.py:require_interactive_tty`
   (`CTX-AUTHZ-PRESENCE`); it remains opt-in by default so headless/CI flows keep working.
   Risk R2-04.
1. Regex redaction misses novel secret formats and free-text personal data; Presidio improves
   recall but is optional (needs spaCy models, ~16 ms per turn). The vendor formats of ADR-072
   D3 narrow the first gap, not the second. Risk R2-01.
   *Post-M4 evaluation (#17, 2026-12-26):* built-in regex (`src/koku/redact/patterns.py`:
   45 credential rules across 38 kinds including gitleaks-derived `EXTRA_TOKENS`, plus 5
   personal-data rules) measured **1.40 ms/turn** (1,000 turns × 594 chars) with zero extra
   dependencies. Synthetic probe check caught 8/11 (all structured tokens, JWTs, email, phone,
   `KEY=VALUE` secrets) and missed free-text names/addresses and unprefixed novel tokens.
   **Decision for v1.0.0:** keep regex default-on, keep Presidio opt-in (`koku[presidio]`,
   avoids mandatory `spacy`/`transformers`/`torch` install), and keep `gitleaks` in CI rather
   than spawning a subprocess per ingested turn.
2. The hashing fallback encoder leaks term statistics through vectors as much as BGE-M3 does
   (inversion is easier for hashed features). Both are inside the encrypted file. Risk R2-02.
3. Cursor's storage format is undocumented and changes between versions; a parser bug could read
   the wrong workspace's chats. The boundary check runs on the workspace folder recorded by
   Cursor, and an unknown shape is skipped, not guessed. Risk R2-03.
