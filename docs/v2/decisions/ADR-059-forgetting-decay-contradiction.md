# [AI-DRAFT] ADR-059: Behavioral memory decays, is superseded by newer contradicting memory, and can be forgotten

**Status:** Accepted (owner confirmed post-M4, 2026-12-26; originally drafted 2026-11-12). Extends ADR-008 (trust) and
v1 03 §5.1 (statuses `superseded`, `historical`).

## Context
Preferences change ("use pnpm" → "we moved to bun"), open threads close, and a decision is
reversed a week later. A memory layer that only accumulates serves stale advice with full
confidence. Prior art: Zep/Graphiti invalidates edges with bi-temporal times instead of deleting;
A-MEM evolves notes; Mem0 updates/deletes on write (`../01-prior-art.md`).

## Decision
- **Strength** of a pointer: `strength = 2^(−age_days / half_life) `, with `age` counted from
  `reinforced_at` (default half-life 45 days; preferences 90 days; `open_thread` 14 days).
  Re-observing the same `key_hash` in a new session resets `reinforced_at` and adds the turn to its
  evidence. Below 0.15 a pointer becomes `decayed` (`valid_to` = now); it stays in the file for
  history queries and `include_history`.
- **Contradiction.** Two pointers contradict when they share a `subject` key and (a) have opposite
  `polarity` (do/avoid), or (b) are decisions whose normalized object differs (T0: different
  chosen option after "use/go with/switch to"). The newer one (by `valid_from`) wins: the older
  gets `status = superseded`, `valid_to = newer.valid_from`, `superseded_by`. Equal times: both
  stay active (the pack does not yet mark the conflict).
- **Open threads** close when a turn about the same thing says it is done (T0 cue), in either
  order (see the amendment); otherwise they decay at 14 days. Closing on a commit is not built.
- **Forgetting** is explicit and CLI-only: text and vector deleted, pointers that cite only
  forgotten turns become `forgotten`, a tombstone on `raw_hash` blocks re-ingestion.
- Turns and episodes do not decay (they are the evidence) and age does not lower their rank
  (ADR-058 amendment).

## Amendment (2026-11-12, audit findings S5, C8)
- Forgetting a turn forgets **every** pointer that cites it, not only pointers left without
  evidence: pointer text, subject and object quote their turns. Their vectors are deleted; the
  key hash stays, so neither a later session nor a recurring correction revives a forgotten key.
  Forgetting a session also clears its title, folder and branch.
- Closures are stored (status `closure`, ids and subject words only, never served or embedded),
  so a thread processed after its closure (an older session ingested late, a source opted in
  afterwards) is closed when it is created.

## Consequences
- "What did I decide about X last month?" returns the decision valid then, and — if it was later
  superseded — the newer one too, with both dates.
- Decay constants are guesses; the live eval reports recall for old vs recent questions so they can
  be tuned.
