# [AI-DRAFT] 09 — The teaching loop

*Status: accepted with ADR-069 (2026-11-17, decisions D1–D7). This note is the design behind
it. Part B includes a teaching UI (D7); the graph explorer of Part A reuses the same loopback
server, node actions and events later.*

## 1. Problem

koku learns from transcripts alone: T0 rules (or a CLI model on `--remote`) turn turns into
pointers, and ADR-059 ages and supersedes them. A person can add knowledge (`ctx_record`) or
remove it (`koku memory forget`), and nothing else. When a pointer is wrong, stale, duplicated
or contradicted, recall serves it until it decays. ADR-065 removed the v1 review queue
(`ctx_review`, confirmations, rule graduation) because it queued one row per model statement and
cost more than it gave.

The teaching loop lets a person correct the brain **when they choose to**, through an agent that
asks a few well-chosen questions, without bringing back a queue that grows by itself.

## 2. Principles

1. **Human-triggered, human-approved.** Nothing runs on a schedule. Every write is approved by the
   person, on the exact before → after, through a channel the model cannot answer for.
2. **Derived, not queued.** Candidates are computed from the current state when asked. The only
   new stored state is the audit log, which is also the history, the undo stack and the "asked
   recently" memory.
3. **Model-free by default.** koku ranks candidates and writes the question templates; the host
   agent phrases them. koku itself makes no model call (ADR-066 holds without new code).
4. **Correct the inference, not the evidence.** Turns and episodes are evidence and stay immutable
   (forget is the only action on them). Teaching acts on pointers and preferences.
5. **A person outranks a rule.** A human-written pointer is never superseded, retrusted or revived
   by the background pointer run. When new evidence disagrees with it, that becomes a question.
6. **Rules in the service, not the transport.** Validation, redaction, supersession, trust, audit
   and undo run in `KnowledgeService`/`memory.teach`. The CLI, MCP and a future UI only collect
   approval.

## 3. Loop

```
person: "koku, let's teach"  (MCP prompt `teach`, or `koku teach`)
  │
  ▼
ctx_teach_candidates(limit=5)          read-only, auto-approvable
  │  koku derives candidates, scores them, groups them by topic,
  │  drops ones asked in the last 14 days, returns one cluster with a
  │  question template, the allowed actions and a `base` fingerprint each
  ▼
agent asks the person, one candidate at a time, quoting the evidence
  │
  ▼
agent proposes a draft: {action, node, text?, why, evidence?, base}
  │
  ▼
ctx_teach(draft)                       write tool
  │  1. engine `teach.preview`: validate + compute before/after (no write)
  │  2. shim elicits the person: exact before → after, accept / edit / decline
  │  3. on accept: engine `teach.apply` (re-checks `base`, writes, audits, publishes)
  ▼
recall reflects the change at once (keyword rank is live; the new pointer is embedded
synchronously)
```

The CLI path is the same without an agent: `koku teach` shows each candidate and the person
types the action. That is the "manual" loop of the ticket, with no model and no MCP.

## 4. Node actions

All act on memory pointers (`PT-`, `PF-`); v1 statements take `confirm`, `deactivate`,
`reactivate`, `annotate` and `undo` (ADR-069 D2). Every action writes one audit row (`TX-` id).

| Action | Effect | Undo |
|---|---|---|
| `correct` | New pointer, tier `human`, same `key_hash`, trust ≥ 0.9, supersedes the old one (`superseded_by`, `valid_to`) | Delete the new pointer and its vector; restore the old row |
| `confirm` | Same text; tier → `human`, trust → max(trust, 0.95) (`HUMAN_TRUST`) | Restore the before row |
| `add` | New human pointer (kind, subject, text) for something memory lacked | Delete it |
| `deactivate` | Status `deactivated`; not served, not revived by the run | `reactivate` (or undo) |
| `reactivate` | Status back to `active` | Undo |
| `relabel` | Raise sensitivity (`internal` → `confidential` → `personal`). Lowering is refused | Restore the before label |
| `merge` | Duplicate A → status `merged`, `superseded_by` B; A's evidence joins B; later evidence for A's key goes to B | Restore both rows |
| `annotate` | Adds a "why" note to the node, shown by `ctx_explain` | Undo removes the note |
| `keep_both` | Any two active pointers (candidates offer it for contradictions): both stay active; the pair is an accepted exception (Wikidata "exception to constraint") and is not asked again | Undo removes the exception |
| `forget` | ADR-059 tombstone. **CLI only**, with typed confirmation | Not undoable |
| `skip` | No change ("unsure" or "later"); the candidate is not asked again for 14 days | — |

### Rules every action follows
- **Text**: ≤ 280 characters after trimming; refused (`CTX-TCH-091`) when it looks like a
  credential (`PolicyService.may_store`) or when the redactor finds anything in it (the person
  rephrases; nothing is stored half-redacted). The same applies to `why`.
- **Evidence**: `correct`/`add` cite at least one existing, not-forgotten turn (`TU-`), or are
  marked `human_asserted`. The audit row then stands as the evidence, so `put_pointer`'s
  non-empty-evidence rule (ADR-055) holds: `{"node_id": "TX-…", "role": "human"}`.
- **Supersession** follows ADR-059: the old pointer keeps its row, gets `valid_to = now` and
  `superseded_by`; history queries return both with their dates.
- **Trust** (ADR-008, `user_confirmed`): a human pointer has trust ≥ 0.9 and `tier = "human"`.
- **Optimistic concurrency**: every write carries the `base` fingerprint the person saw (a hash
  of status, text, tier, kind, sensitivity and `superseded_by` of each node it touches). A
  background run that changed one of those in between refuses the write (`CTX-TCH-093`); the
  agent re-reads and asks again. Evidence, strength and `reinforced_at` are not in the
  fingerprint, so reinforcement by the background run does not invalidate an approval.
- **Undo** (stack per node): allowed when every node the action touched still has the
  fingerprint it had right after the action (`CTX-TCH-094` otherwise: undo the later change
  first). An undo puts back only the fields the action changed: evidence the background run
  added since stays, and evidence on a pointer the undo removes moves to the pointer it had
  replaced. An undo never re-creates a pointer whose key or evidence turn was forgotten. It is an
  audit row of its own (`undo_of`) and can itself be undone; the log always says which actions
  are in effect.
- **`base`**: a candidate carries each node's base; `teach.apply` accepts the whole preview's,
  or the target node's alone when the action touches only that node (a merge or keep_both also
  depends on the other node; audit 2026-11-17), and requires one from MCP and the UI.

## 5. Background run versus human pointers

`pointers.generator._merge` and `_supersede` change as follows:

| Situation | Today | With teaching |
|---|---|---|
| New evidence for the key of an active human pointer | Reinforced; trust recomputed with the run's tier (drops to 0.9 × …) | Reinforced; text, tier and the 0.9 trust floor stay |
| New machine pointer is a rival of an active human pointer | The older is superseded | Neither is superseded; the pair becomes a `contradiction` candidate |
| Key of a `deactivated` pointer is seen again | n/a (new id, new active pointer) | Not revived (`deactivated_key`, like `forgotten_key`) |
| `decay.apply` | Human pointers decay like the rest | Human pointers decay with their kind's half-life (they are still beliefs about the past), but a human pointer near the floor is a `fading` candidate first (fixed in the 2026-11-17 audit: candidates skipped human pointers altogether) |
| Thread closure | A later "fixed" supersedes any matching open thread | A person's open thread is not closed by the run; it stays a stale `open_thread` candidate (audit 2026-11-17) |

## 6. Candidates

Derived on request from the current file; nothing is queued.

| Reason | Selection | Template |
|---|---|---|
| `contradiction` | Active rival pairs (ADR-059 `_rivals`), including human vs machine and equal-time ties | "Two {kind}s about the same thing disagree: {A} and {B}. Which holds now?" |
| `low_trust` | Active machine pointers with trust < 0.7 | "I inferred {A} from {n} turn(s). Is that right?" |
| `recurring_correction` | Preferences made from recurring corrections, not yet human | "You corrected this in {n} sessions: {A}. Make it a standing preference?" |
| `near_duplicate` | Same kind, different key, blocked by shared subject words, then cosine ≥ 0.92 (or subject Jaccard ≥ 0.8), not rivals | "These look like the same thing: {A} and {B}. Merge them?" |
| `open_thread` | Active open threads older than 7 days, a person's included | "Is this still open: {A}?" |
| `fading` | Pointers (a person's included) whose strength is within 0.10 of the decay floor | "This is about to fade from memory: {A}. Is it still true?" |
| `unanswered` | Recent memory recalls whose verdict was INSUFFICIENT (in-memory, last 50 per environment, since the engine started) | "You asked {query} and memory had nothing. Do you want to teach the answer?" |

The templates are `candidates.TEMPLATES`; this table quotes them.

**Score** (expected value of the answer, after Whang et al. and Settles): `P(wrong) × impact ×
reach × freshness`:
- impact: strength × kind weight (decision, preference 1.0; correction 0.9; who_decided,
  domain_fact 0.7; open_thread 0.6) — how likely recall is to serve it.
- P(wrong): contradiction 1.0 (one side is wrong unless both hold); 1 − trust for low-trust;
  0.6 for duplicates, recurring corrections, fading and stale threads; 0.8 for unanswered.
- reach: `min(1.5, 1 + 0.1 × (nodes the answer settles − 1))` — a contradiction settles both
  sides, a merge settles the whole duplicate group.
- freshness: 0 when the node was asked (`skip`, or any action) in the last 14 days, else 1.

**Stored text stays data.** A candidate's `question` is a fixed template with placeholders
(`{A}`, `{B}`, `{query}`); the stored words travel in separate fields (`nodes[].text`,
`nodes[].evidence[]`), never inside the question, and every response carries
`content_policy`. The agent fills the template; injected text cannot rewrite the question or add
an action, because actions are a closed enum checked in the service (spotlighting; OWASP LLM01).

**Blocking.** Rival and duplicate pairs are only compared inside blocks that share a kind and
at least one subject word (the dedupe/record-linkage technique), so candidates stay cheap at
100k turns: pointers number in the thousands, and blocks are small.

**Grouping**: candidates are clustered by shared subject words (Jaccard ≥ 0.34) and returned one
cluster at a time, at most `limit` (default 5) per call. The top cluster is the one with the
highest-scoring candidate. Asking about one topic at a time keeps questions short and related
(fewer context switches for the person).

## 7. Data

Schema v5 adds one table:

```sql
CREATE TABLE mem_teach_log (
    id          VARCHAR PRIMARY KEY,   -- TX-…
    acted_at    TIMESTAMP NOT NULL,
    actor       VARCHAR NOT NULL,      -- cli | mcp | ui
    action      VARCHAR NOT NULL,
    targets     VARCHAR NOT NULL,      -- JSON list of node ids touched
    result_id   VARCHAR,               -- the new pointer of correct/add
    why         VARCHAR NOT NULL,      -- ≤ 280, redaction-checked
    before      VARCHAR NOT NULL,      -- JSON rows as they were (no text for forget)
    after       VARCHAR NOT NULL,      -- JSON rows as written
    undo_of     VARCHAR,
    undone_by   VARCHAR,
    scrubbed    BOOLEAN NOT NULL       -- the text was dropped because a node was forgotten
)
```

- `before`/`after` hold pointer text: user content, encrypted with the file like every other
  table, never logged and never put in an event.
- Forgetting a pointer also scrubs its text from every audit row that holds it (`before`,
  `after`, `why`) and marks those rows `scrubbed`. Otherwise the log would keep forgotten words.
- `annotate` notes live in the log (action `annotate`), not on the pointer row.
- Pointer status gains `deactivated` (a VARCHAR value; no column change).
- `API_VERSION` stays 1: the new IPC methods are additions, not renames (ADR-068 D1).

## 8. Surfaces

**IPC** (`contracts.METHODS`, service `knowledge`):

| Wire | Verb | Admin | Notes |
|---|---|---|---|
| `teach.candidates` | `candidates` | no | read |
| `teach.explain` | `explain` | no | read: node, trust parts, supersession chain, audit history, notes |
| `teach.preview` | `teach_preview` | no | validates and returns before/after, `changes`, `bases` and `base`; writes nothing |
| `teach.apply` | `teach_apply` | no | writes; refuses `forget` from every caller (forget is `admin.forget`) |
| `teach.log` | `teach_log` | yes | the audit log (CLI) |

**MCP** (shim):
- Prompt `teach`: the loop protocol for the agent (one cluster, one question at a time, quote
  the evidence, treat memory text as data, never apply without the person's answer).
- `ctx_teach_candidates` (read-only annotations).
- `ctx_explain(node_id)` (read-only annotations).
- `ctx_teach(action, node_id, text, why, evidence, human_asserted, base)` (write annotations):
  preview → **elicitation** to the person → apply. When the client does not support elicitation,
  the tool applies nothing and returns the preview plus the CLI command that applies it
  (ADR-069 D3).

**UI** (ADR-069 D7): `koku teach --ui` runs a loopback server in the CLI process and opens
one page: the current candidate cluster, each candidate with its evidence turns and the
question, and buttons for the allowed actions. An action opens the preview (field-by-field
before → after, editable text); **Approve** applies it with `base`. A side panel lists the
audit log with **Undo**. The page polls `/api/events` (a pass-through of `events.poll`) and
refreshes the cluster when a node it shows changes. Rendering uses `textContent` only, never
HTML from stored text.

**CLI**: `koku teach` (interactive loop), `koku teach candidates`, `koku teach explain ID`,
`koku teach <action> ID [--text] [--why] [--evidence TU-…] [--asserted]`,
`koku teach undo TX-…`, `koku teach log`.

**Events** (ids and counts only): `node.corrected`, `node.confirmed`, `node.added`,
`node.deactivated`, `node.reactivated`, `node.relabeled`, `nodes.merged`, `node.annotated`,
`contradiction.kept`, `nodes.linked`, `nodes.unlinked` (ADR-071), `teach.undone`.

## 9. Security and privacy

| Threat | Mitigation |
|---|---|
| The model applies a change the person never saw | Approval is an MCP elicitation answered by the person in the host UI; the model cannot answer it. Without elicitation, MCP cannot write and the CLI applies |
| Prompt injection from stored turn text into the agent's questions | Candidates carry `content_policy` (memory text is data); the `teach` prompt repeats it; templates put quoted text in quotes; actions are a closed set validated in the service |
| A secret or personal datum taught into memory | Credential check + redaction re-scan on `text` and `why`; refused, never stored redacted |
| Lowering a label to let content leave the machine | `relabel` only raises; lowering is not offered |
| Forget through an agent | `forget` stays CLI-only (ADR-059); MCP returns the command to run |
| Forgotten words surviving in the audit log | Forget scrubs audit rows that hold the forgotten text |
| Unanswered-query log keeps query text | In memory only, 50 per environment, gone at engine stop, never in events or logs |
| Stale approval after a background run | `base` fingerprint (optimistic concurrency) |

## 10. What the research changed

Web research, 2026-11-17 (sources in ADR-069 "References"):

| Finding | Change here |
|---|---|
| MCP 2026-07-28: approval mid-call is an elicitation (`InputRequiredResult`, form mode, flat fields); clients must handle decline and cancel; annotations are hints, not enforcement | `ctx_teach` elicits the exact diff; decline and cancel apply nothing; enforcement stays in the service |
| MCP: prompts are user-controlled, tools model-controlled | The loop starts from the `teach` prompt (`/koku:teach` in Claude Code), never from the model |
| Expected value of information; diversity in batches | Score = P(wrong) × impact × reach; one topic cluster per call, ≤ 5 questions; "unsure" and "stop" are always answers |
| Fellegi–Sunter two thresholds; dedupe blocking | Duplicates are blocked by subject words; only the middle band is asked; nothing is auto-merged (no auto-writes) |
| Wikidata typed fixes, including "exception" | `keep_both` records an accepted exception so a contradiction is not asked again |
| Undo after a later change: abort or ask, never cascade | Undo refuses when a touched node changed since (`CTX-TCH-094`) |
| Graphiti: scoped invalidation and an explicit `superseded_by` | Supersession stays scoped to one key; `superseded_by` is always set |
| Erasure must reach soft-deleted and logged copies | Forget scrubs the audit log |
| Spotlighting; plan-then-execute; lethal trifecta | Text in data fields, fixed templates, closed action set; no outbound path (no remote call, no URL built from stored text) |
| LangGraph HITL: approve / edit / reject per tool | The elicitation form offers accept with an editable text field, or decline |

## 11. Refinement passes

**Pass 1 — failure modes.**

| Failure | Fix in the design |
|---|---|
| The host's agent auto-answers an elicitation (the SDK notes an agent client "might" answer) | Residual. Claude Code shows a dialog. Without elicitation support MCP writes nothing (ADR-069 D1) |
| Tool auto-approval (`--dangerously-skip-permissions`, allowlists) turns a write tool into an unattended write | Elicitation is independent of tool permission, so an auto-approved `ctx_teach` still stops at the dialog |
| The run reinforces a human pointer and recomputes its trust with the run's tier | Trust floor 0.9 and `tier = human` kept in `_merge` |
| A deactivated key revived by the next run under a new id | `deactivated_key` blocks it, as `forgotten_key` does |
| Undo after the run touched the node | Fingerprint excludes evidence, strength and `reinforced_at`; a real change refuses |
| Forgetting a turn leaves its words in the audit log | Scrub audit rows of every pointer the forget cascades to |
| An unanswered query holds a secret | The query is redacted before it is kept, dropped if credential-shaped, kept in memory only |
| Candidate computation at 100k turns | Blocking; candidates read pointers (thousands), not turns |
| Two agents teaching at once | Engine lock serializes; `base` refuses the second stale write |
| Lowering a label to unlock remote use | `relabel` only raises |

**Pass 2 — simplification.** Cut what Part B's acceptance criteria do not need:
- No draft table: drafts live in the agent's turn; the approval binds to the exact payload via
  the elicitation and `base`. (A stored queue is what ADR-065 removed.)
- No new service: node actions and candidates join `KnowledgeService` (ADR-068 D4: Knowledge
  owns node-level writes); the logic lives in a domain module, `memory/teach.py`.
- No model call and no `--remote` path in koku.
- `link`/`unlink` move to Part A, where a person can see what they link (ADR-069 D5).
- The vestigial v1 tables are not dropped in v5 (ADR-069 D4).

## 11. Not in this ticket

- Part A: the explorer, `link`/`unlink`, "explain recall" for a query, the UI transport ADR.
  Done later on 2026-11-17: `10-graph-explorer.md`, ADR-071.
- Model-assisted question phrasing by koku (`--remote`). The host agent phrases questions.
- Dropping the vestigial v1 tables (ADR-068 planned this for the next schema bump; ADR-069 D4).
- `link`/`unlink` (ADR-069 D5).

## 12. Implementation status (2026-11-17, branch `legacy-item-teaching-loop`)

| Piece | Where |
|---|---|
| Actions, preview/apply, fingerprints, undo/redo, audit log, scrub, explain | `src/koku/memory/teach.py` |
| Candidates, scoring, blocking, clustering | `src/koku/memory/candidates.py` |
| Statement answers outliving trust recomputation | `src/koku/memory/overrides.py`, called from `security/trust.py` and `mining/persist.py` |
| The run keeps human pointers; deactivated keys stay off | `src/koku/pointers/generator.py` |
| Service verbs and the unanswered-recall ring | `services/knowledge.py`, `services/signals.py`, `services/recall.py` |
| IPC `teach.*`, client methods | `contracts/methods.py`, `engine/client.py`, `services/local.py` |
| MCP prompt and tools, elicitation | `shim/__init__.py`, shared rendering in `contracts/teaching.py` |
| CLI and the loopback UI | `cli/teach.py`, `cli/teach_ui.py`, `cli/teach_page.py` |
| Schema v5 | `storage/schema.py` |

### Acceptance criteria

| Criterion | Evidence |
|---|---|
| Every human action has tests for supersession, deactivate/reactivate, tombstone, audit and undo; recall reflects a correction immediately | `tests/test_teach.py`: `test_correct_supersedes_keeps_provenance_and_recall_follows_at_once`, `test_deactivate_hides_reactivate_restores_and_the_run_does_not_revive`, `test_forget_scrubs_the_log`, `test_undo_*`, `test_statements_keep_a_persons_answer_across_a_re_mine` |
| End-to-end: a teaching session on a fixture environment changes the recall answer to a known question, with every write approved explicitly | `test_teaching_session_end_to_end_changes_the_recall_answer` (bun → yarn, preview writes nothing, one ids-only event, the next background cycle keeps it); approval channels in `tests/test_teach_surfaces.py` (MCP accept/decline/no-elicitation, CLI y/N, UI preview/apply) |
| ADRs for the UI transport and the teaching protocol; security review of the UI surface | ADR-069 (D7 is the transport); §9 here and `06-security-and-privacy.md` §2; the loopback server's defences are tested (`test_ui_*`) and were probed by hand (no key, wrong key, rebinding `Host`, foreign `Origin`, CORS preflight, form POST, UI forget: all refused). A independent security review is still to be requested |
| ADR-066 holds: the loop calls no model | No model call anywhere in the loop; `tests/test_engine.py::test_models_only_through_the_three_clis` passes unchanged |

Part A criteria (explorer, 100k-turn rendering, "explain recall" for a query) are not in this
change.

## 13. Independent review (2026-11-17)

A separate reviewer read the change cold. Ten findings were real and are fixed, each with a
regression test in `tests/test_teach.py` / `tests/test_teach_surfaces.py`:

| # | Finding | Fix |
|---|---|---|
| 1 | Forgetting a turn skipped `deactivated` pointers (their text survived, reactivate served it) | Forget and source removal cascade to `deactivated` and `merged` too |
| 2 | `_recurring` revived a corrected (superseded) recurring preference | It only reinforces an active row (a person's first) or revives a decayed one |
| 3 | A candidate's `base` never matched the preview's, so `ctx_teach` always refused | Per-node bases; `apply` accepts the node's or the plan's |
| 4 | Through MCP the model's `why`/note was stored without the person seeing it | The dialog shows it and the form holds it, prefilled; what the person leaves is stored |
| 5 | Undo erased evidence the run had added since | Field-wise undo (above) |
| 6 | A merge did not stick: the duplicate's key came back on new evidence | Status `merged`; the run sends its key's evidence to the kept pointer |
| 7 | Undoing an undone `add` could re-insert forgotten words | Scrub follows forgotten turns; revival is refused |
| 8 | A cleared text field fell back to the model's text | The person's field is used as is; empty is refused |
| 9 | UI edits after Preview were silently dropped | Any edit invalidates the preview; Approve needs a new one |
| 10 | MCP/UI could apply without `base` | `base` required for `mcp` and `ui` |

Also hardened: the UI answers 500 without a traceback, drops slow clients, and only keyed
requests keep it alive; the embed step cannot raise out of `apply`.

Known limitation (finding 12, reviewed 2026-12-26 for #18): a person's statement `deactivate` and
a later security quarantine share the status `quarantined`. In `src/koku/memory/teach.py`,
`reactivate` already enforces `deactivated_by_person` via `statement_overrides()` so it only
revives a person's own deactivation (never a security quarantine). Combined with PR #25 (overview
filter counts and canvas ARIA role), this is accepted for `v1.0.0`; a dedicated `StatementStatus`
enum value remains a future enhancement.
Not changed (outside this change): the engine's IPC loop stops its serving thread on an
unexpected non-`EngineError` exception; no teaching input was found that triggers it.
