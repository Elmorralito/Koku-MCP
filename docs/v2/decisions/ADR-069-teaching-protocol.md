# [AI-DRAFT] ADR-069: A human-triggered teaching protocol for memory pointers

**Status:** Accepted (2026-11-17; owner decisions D1–D7 below). legacy-item Part B. Design:
`../09-teaching-loop.md`. Amends ADR-059 (human pointers are not superseded by the background
run; a new `deactivated` status) and ADR-068 (D4 placement of node writes, the event types).
Partly reverses ADR-065: a person can again raise trust, but through a loop the person starts,
not a queue that fills itself. Records the UI transport decision the ticket asks for (D7).

## Context
- A person can add knowledge (`ctx_record`) and forget it (`koku memory forget`), nothing
  else. A wrong, stale, duplicated or contradicted pointer is served until it decays.
- ADR-065 removed the v1 review queue: one stored item per model statement, a digest and rule
  graduation. It cost more than it gave.
- The pointer run (ADR-055/059) rewrites pointers by `key_hash` on every cycle. Any human change
  that the run can overwrite is worthless.
- MCP 2026-07-28 makes a mid-call approval an elicitation that the client shows to the person;
  prompts are user-controlled and tools model-controlled; tool annotations are hints.

## Decision
1. **Trigger.** The loop runs only when the person starts it: the MCP prompt `teach`, or
   `koku teach`. Nothing is scheduled and nothing is queued.
2. **Candidates are derived, not stored.** On each call koku computes candidates from the
   current file (contradiction, low trust, recurring correction, near duplicate, stale open
   thread, fading, unanswered recall), scores them `P(wrong) × impact × reach × freshness`,
   groups them by subject, and returns one cluster of at most 5. Stored text travels in data
   fields; questions are fixed templates with placeholders.
3. **Actions** on pointers (`PT-`, `PF-`): `correct`, `confirm`, `add`, `deactivate`,
   `reactivate`, `relabel` (raise only), `merge`, `annotate`, `keep_both`, `skip`, `undo`, and
   `forget` (CLI only, ADR-059). Turns and episodes are evidence and are only forgotten.
4. **Rules, enforced in `KnowledgeService` / `memory.teach`:** text and why ≤ 280 characters,
   refused when credential-shaped or when the redactor finds anything; evidence cited (`TU-`)
   or `human_asserted` (the audit row is the evidence); ADR-059 supersession with
   `superseded_by`; ADR-008 `user_confirmed` (trust ≥ 0.9, tier `human`); optimistic
   concurrency on a `base` fingerprint; an audit row per action; undo per node, refused when a
   touched node changed since.
5. **Human outranks the run.** The run reinforces a human pointer but keeps its text, tier and
   trust floor; it never supersedes one; a rival of a human pointer stays active beside it and
   becomes a `contradiction` candidate. A `deactivated` key is not revived.
6. **Audit log** `mem_teach_log` (schema v5): actor, action, targets, before, after, why,
   `undo_of` / `undone_by`. It is the history, the undo stack and the cooldown memory. Forget
   scrubs the text of every row that held the forgotten words.
7. **Approval.** `ctx_teach` previews (no write), elicits the exact before → after from the
   person (accept with editable text, or decline), then applies with `base`. Decline and
   cancel write nothing.
8. **Model-free.** koku makes no model call in the loop; the host agent phrases questions.
   ADR-066 holds with no new code path.
9. **Events** (ids and counts only): `node.corrected`, `node.confirmed`, `node.added`,
   `node.deactivated`, `node.reactivated`, `node.relabeled`, `nodes.merged`, `node.annotated`,
   `contradiction.kept`, `nodes.linked`, `nodes.unlinked` (ADR-071), `teach.undone`.

## Owner decisions (2026-11-17)
- **D1, approval without elicitation: CLI or UI only.** When the MCP client cannot show an
  elicitation, `ctx_teach` writes nothing and returns the preview and the `koku teach …`
  command (or `koku teach --ui`).
- **D2, nodes: pointers and v1 statements.** Pointers get every action. Statements get
  `confirm`, `deactivate`, `reactivate`, `annotate` and `undo`. A statement is not corrected in
  place: its text is the quote's reading, so a person records a new fact (`ctx_record`) and
  deactivates the old one. A re-mine re-applies the person's answer (see "Statements").
- **D3, human vs machine rival: ask, don't supersede.** Both stay active; the pair is a
  `contradiction` candidate.
- **D4, schema v5: `mem_teach_log` only.** The vestigial v1 tables are dropped in their own
  migration later. This amends ADR-068, which planned to drop them in the next bump.
- **D5, `link` / `unlink`: with the Part A explorer**, where a person sees what they link.
  Implemented by ADR-071 (2026-11-17).
- **D6, unanswered recalls: in memory only**, redacted, 50 per environment, lost at restart.
- **D7, UI transport: loopback HTTP, off by default.** `koku teach --ui` starts a server in
  the CLI process (not in the engine, which keeps only its Unix socket), bound to `127.0.0.1`
  on a random port, Python standard library only. It opens the browser with a per-launch token
  in the URL fragment; every API call sends it in a header. The server checks the `Host` and
  `Origin` headers (against DNS rebinding and cross-site requests), sends a strict
  `Content-Security-Policy` (no external source, no inline script), `no-store` caching and
  `X-Frame-Options: DENY`, serves one bundled page with no third-party code, and exits after
  15 idle minutes or on `/api/quit`. The UI is the `ui` actor; it does not offer `forget`.

## Statements
- `confirm`: trust ≥ 0.9 (ADR-008 `user_confirmed`). `deactivate`: status `quarantined`, the
  ADR-008 zero-trust status that retrieval already filters. `reactivate` and `undo` restore the
  status and trust in the audit row's `before`.
- Since ADR-065 nothing kept a person's answer across a re-mine: `persist_statements` rewrites
  the row. Now `persist_statements` and `refresh_trust` re-apply the live (not undone)
  `confirm` and `deactivate` rows of the audit log to the ids they touch.

## Review amendments (2026-11-17)
An independent review led to these rules, now part of the decision (details in
`../09-teaching-loop.md` §13): undo restores only the fields an action changed and never revives
forgotten words; a merged duplicate has status `merged` and its key feeds the kept pointer;
`ctx_teach` shows and lets the person edit every stored field, `why` included; MCP and the UI
must pass a `base`. Known limitation: a person's statement deactivation and a security
quarantine share `quarantined`.

## Residual risk: an agent with a shell
Every local channel (CLI, Unix socket, loopback UI) ends at the same engine, and the engine
cannot tell a person from an agent that runs `koku teach …` through its shell tool. Only a
host-rendered elicitation is out of the model's reach. The UI's launch key rides in the
URL fragment, and a browser records that URL in its history on disk before the page can strip
it. So the launch key is single use: the page trades it at once for a session key held in
memory and the tab's `sessionStorage` (audit 2026-11-17, ADR-071). An agent reading files finds
only a used key, but one that drives the shell with the person's approval can still act. A user-presence
check at apply time (a keychain item that needs Touch ID or the password) would close this; it
is not built here.
## Alternatives considered
- **Revive the ADR-041 queue.** Rejected: it stored one item per statement and grew without the
  person; derived candidates need no storage and no cleanup.
- **A stored draft table.** Rejected (pass 2): the approval binds to the exact payload through
  the elicitation and `base`; nothing outlives the call.
- **koku phrases questions with a CLI model on `--remote`.** Rejected for now: templates are
  enough, and a remote call would route pointer text through the sensitivity gate for little gain.
- **Edit pointers in place.** Rejected for `correct`: supersession keeps what was believed and
  when (bitemporal reading, ADR-059). Kept for `confirm`, `relabel`, `deactivate`, where the
  audit row holds the before state.
- **A new TeachService.** Rejected (pass 2): ADR-068 D4 puts node writes in Knowledge.

## Consequences
- Recall changes at once after a correction: keyword ranking reads the live rows, and the new
  pointer is embedded in the same call.
- Human pointers still decay with their kind's half-life; they surface as `fading` first. A
  person's open thread is not closed by the run. Merging into a machine pointer makes the kept
  pointer a person's (audit 2026-11-17).
- The audit log holds pointer text (encrypted with the file, never logged or evented).
- Hosts without elicitation (unverified for Cursor) teach through the CLI or the UI (D1).
- A localhost port exists while `koku teach --ui` runs; the engine itself still listens on
  nothing but its Unix socket.

## References
- MCP 2026-07-28: changelog, tools, elicitation, schema — https://modelcontextprotocol.io/specification/2026-07-28/
- Claude Code MCP (elicitation dialogs, prompts as commands) — https://code.claude.com/docs/en/mcp
- Settles, Active Learning Literature Survey — https://burrsettles.com/pub/settles.activelearning.pdf
- Whang et al., Question selection for crowd entity resolution (VLDB 2013) — http://www.vldb.org/pvldb/vol6/p349-whang.pdf
- Fellegi & Sunter, record linkage — https://isi-web.org/sites/default/files/import/files-2011/450070.pdf
- dedupe docs (active learning, blocking) — https://docs.dedupe.io/
- Wikidata single-value constraint fixes — https://www.wikidata.org/wiki/Help:Property_constraints_portal/Single_value
- Fowler, Bitemporal History — https://martinfowler.com/articles/bitemporal-history.html
- Graphiti invalidation issue — https://github.com/getzep/graphiti/issues/1728
- OWASP Top 10 for LLM Applications 2025 (LLM01) — https://owasp.org/www-project-top-10-for-large-language-model-applications/
- Hines et al., Spotlighting — https://arxiv.org/abs/2403.14720
- Beurer-Kellner et al., Design Patterns for Securing LLM Agents — https://arxiv.org/abs/2506.08837
- LangChain human-in-the-loop — https://docs.langchain.com/oss/python/langchain/human-in-the-loop

Some sources were read only in part or through secondary pages (the Settles survey, Fowler,
the OWASP PDF); Cursor's elicitation support was not verified.
