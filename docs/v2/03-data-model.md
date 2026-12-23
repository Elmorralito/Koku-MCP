# [AI-DRAFT] Data Model v2 — memory nodes

*Extends `../archive/v1/03-data-model.md`; the v1 tables (assets, statements, concepts, edges, …)
are unchanged. v2 adds schema version 4 to the same encrypted environment file (ADR-060), so the
one-writer rule, the data key, rotation and purge cover memory with no new mechanism.*

## 1. Node kinds

| Kind | Id prefix | Table | What it is |
|---|---|---|---|
| Session | `SE-` | `mem_sessions` | One conversation in one application (a Claude Code session file, a Cursor composer or chat tab) |
| Turn | `TU-` | `mem_turns` | One redacted message of a session: user text, assistant text, or a tool call reduced to name and paths |
| Episode | `EP-` | `mem_episodes` | Consecutive turns of one session about one task (split on idle gaps and on topic shift) |
| Pointer | `PT-` | `mem_pointers` | A short inference (decision, correction, open thread, who-decided, domain fact) that cites turns |
| Preference | `PF-` | `mem_pointers` (`kind = 'preference'`) | A pointer about how the user works; carries `polarity` and a strength; label `personal` |
| Statement | (v1 ids) | `statements` | v1 document knowledge; linked to episodes by `mem_links` |

Every memory node has **valid-from / valid-to** times:

| Node | `valid_from` | `valid_to` |
|---|---|---|
| Session | first turn time | last turn time |
| Turn | message time | NULL (an utterance is a point in time) |
| Episode | first turn time | last turn time |
| Pointer / Preference | time of the earliest evidence turn | set when superseded, contradicted, decayed or forgotten; NULL while current |

`valid_*` is *world* time (when it was true); `created_at` / `updated_at` are *system* time (when
koku learned it). Only pointers carry `valid_from`/`valid_to`; sessions and episodes use their
start and end times. "What did I decide about X last month" is answerable; "what did koku
believe on date D" is not, because a pointer row is updated in place and no history of it is kept.

## 2. Tables (schema v4, v5)

```
mem_sources(source PK, enabled BOOLEAN, opted_in_at TIMESTAMP, root VARCHAR, settings VARIANT)
    -- explicit opt-in per source kind (claude_code, cursor); ADR-057. root = environment root at opt-in.
mem_cursors(source, locator, size BIGINT, mtime DOUBLE, offset BIGINT, digest VARCHAR,
            updated_at TIMESTAMP, PK(source, locator))
    -- incremental reading: byte offset for JSONL, value digest for SQLite keys.
mem_sessions(id PK, source, external_id, cwd, branch, title, started_at, ended_at, turn_count,
             sensitivity, status, created_at)
mem_turns(id PK, session_id, seq INTEGER, role, kind, text VARCHAR /* redacted */,
          redactions JSON /* {kind: count} */, raw_hash VARCHAR /* sha256 of the raw span */,
          locator JSON /* {path, offset, line[, salted]} | {db, key} */, occurred_at TIMESTAMP,
          files JSON /* paths touched, relative to the root, redacted */, tool VARCHAR,
          sensitivity, episode_id, created_at)
mem_episodes(id PK, session_id, first_seq, last_seq, started_at, ended_at, title, summary,
             files JSON, sensitivity, status, pointer_pass /* prompt version done */, created_at)
mem_pointers(id PK, kind, subject, object /* chosen option of a decision */, text, polarity,
             strength DOUBLE, trust DOUBLE, tier, model, prompt_version,
             evidence JSON /* [{node_id, raw_hash, session}] — at least one */, key_hash,
             valid_from, valid_to, status, superseded_by, reinforced_at, sensitivity,
             created_at, updated_at)
mem_links(src_id, dst_id, link_type, weight DOUBLE, basis VARIANT, created_at,
          PK(src_id, dst_id, link_type))
mem_vectors(node_id, model, dim INTEGER, vec TINYINT[] /* int8, L2-normalised ×127 */,
            text_hash, created_at, PK(node_id, model))
mem_budget(day DATE, tier, runs INTEGER, tokens_in BIGINT, tokens_out BIGINT, PK(day, tier))
                                -- tier is `model`: claude and cursor tokens are counted together
mem_tombstones(raw_hash PK, node_id, reason, forgotten_at)
mem_salt(id PK, salt)   -- 32 random bytes (hex) for hashing credential-bearing spans
```

"JSON" columns are `VARCHAR` holding JSON text (simpler to bind and read than `VARIANT` from
Python; the v1 tables keep `VARIANT`). `at` is a reserved word in DuckDB's parser, hence
`occurred_at`.

Schema v5 (ADR-069) adds `mem_teach_log (id TX-…, acted_at, actor cli|mcp|ui, action, targets
JSON, result_id, why, before JSON, after JSON, undo_of, undone_by, scrubbed)`: the audit log of a
person's teaching actions, the undo stack and the "asked recently" memory.

No foreign keys (v1 §7); the engine enforces them. ART indexes on `mem_turns(session_id)`,
`mem_turns(raw_hash)`, `mem_pointers(key_hash)`, `mem_links(dst_id)`.

## 3. Enumerations

- `source`: `claude_code`, `cursor`, `documents` (the v1 miners), `record` (`ctx_record`).
- `role`: `user`, `assistant`, `tool`.
- `kind` (turn): `text`, `tool_call`, `summary` (a Claude Code compaction summary line).
- `kind` (pointer): `decision`, `preference`, `correction`, `open_thread`, `who_decided`,
  `domain_fact`.
- `polarity` (preference): `do`, `avoid`.
- `status` (pointer): `active`, `superseded`, `contradicted`, `decayed`, `deactivated` (a person
  switched it off; not served, not revived by the pointer run; ADR-069), `merged` (a person merged
  it into `superseded_by`; new evidence for its key goes there; ADR-069), `forgotten`.
- `link_type`: `touched` (episode → file asset or path), `same_thread` (episode ↔ episode across
  applications), `derived_from` (pointer → turn), `about` (pointer → v1 concept), `cites`
  (episode → v1 statement), `next` (episode → following episode of the same session), `human`
  (a person's own link between any two nodes, the pair sorted; written only by the teaching
  `link` action, kept when episodes are re-segmented, dropped when either end is forgotten;
  ADR-071).
- `tier`: `T0` (rules), `claude` (Claude Code CLI), `cursor` (Cursor CLI), `copilot` (GitHub
  Copilot CLI) (ADR-064, ADR-066), `human` (written or confirmed by a person, ADR-069).
- Evidence `role` `human`: a person's own words; the entry's `node_id` is the `TX-` audit row
  (ADR-069), so a human-asserted pointer still has non-empty evidence (ADR-055).

## 4. Evidence and checking

A memory node's evidence is a list of `{node_id, raw_hash}`; each `node_id` is a turn, and the
turn's `raw_hash` is the SHA-256 of the raw source span (the JSONL line, or the SQLite value of a
bubble) **before** redaction. `koku memory verify` re-reads the span at the locator, hashes it
and compares, so a pointer can be checked against its sources while the raw text is never stored.
A source file that was rotated or deleted makes the evidence `unreachable`, not wrong (v1 §7).

## 5. Trust for memory nodes (ADR-008 applied)

`ADR-008`'s formula is reused with these inputs:

| Input | Turn | Pointer T0 | Pointer claude/cursor | Preference |
|---|---|---|---|---|
| source_tier | 1.0 user turn, 0.6 assistant turn | min of evidence | min of evidence | min of evidence |
| author_kind | human (user) / ai_draft (assistant) | ai_reviewed 0.9 (deterministic rule over user words) | ai_draft 0.5 | as its tier |
| independent_origins | 1 | distinct sessions in evidence | distinct sessions | distinct sessions |
| verification | raw hash re-checked → 1.0; unreachable → 0.7 | min over evidence | min over evidence | min over evidence |

A `human` pointer (ADR-069) has trust at least 0.95 (ADR-008 `user_confirmed`, set just above
the best T0 reading); the pointer run reinforces it without lowering that or changing its text,
and never supersedes it. A confirmed v1 statement keeps trust at least 0.9 across re-mines.

`trust × strength` (strength from ADR-059 decay) is the pointer's ranking weight. A pointer never
gains guardrail authority (`rule`/`constraint`) — memory is informational. (Promotion through the
review queue, ADR-045, was removed with the queue, ADR-065.)

## 6. Sensitivity

Turns inherit the environment's label and are raised to `personal` when the redaction stage found
personal data in them (ADR-044 rule). Preferences are at least `personal`. A label is only ever
raised: an episode, session or pointer gets the strictest label of what it was drawn from, so a
`sealed` environment's turns stay `sealed` (`security.policy.strictest`, ADR-072).

Outside the environment file (ADR-072): the encrypted registry keeps, per environment, this
machine's `extra_folders` (JSON list, admitted by exact match) and `max_age_days` (retention, or
`NULL` for the default); `<data>/audit/policy.jsonl` keeps one row per day, gate, label, outcome
and code with a count, for 400 days, and no content. A `personal` node is
served only through `ctx_recall` / `ctx_pointers`, never pushed by hooks, never in a digest, and
never sent to a remote tier.
