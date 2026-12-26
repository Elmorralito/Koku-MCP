# [AI-DRAFT] ADR-056: Transcripts are ingested as redacted spans plus hashes; raw text is never stored

**Status:** Accepted (owner confirmed post-M4, 2026-12-26; originally drafted 2026-11-12). Extends ADR-044 (Presidio labels)
and v1 12 §4 (secrets).

## Context
Claude Code session files (`~/.claude/projects/<encoded cwd>/<session>.jsonl`) and Cursor's
SQLite stores hold every prompt, every answer, every tool call with its full input and every tool
result: file contents, command output, pasted credentials, customer data. Storing them as-is would
copy all of that into koku, and v1's evidence model (hash-checkable spans) seems to require the
raw text.

## Decision
- **Redact before storage.** The `redact/` stage runs in the ingest transaction before any row is
  written: credential patterns, personal-data patterns (Luhn-checked cards, IBAN, SSN, e-mail,
  phone), home paths, and — when installed — Presidio spans through the ADR-044 path. Matches
  become `[REDACTED:<kind>]`. Counts per kind are stored; matched text never is.
- **Minimize.** Stored: user text, assistant text, compaction summaries, and for a tool call the
  tool name plus the paths it touched. Not stored: tool results, tool inputs beyond paths,
  thinking blocks, images, Cursor diffs and context bodies.
- **Hash, don't copy.** Each turn keeps `raw_hash = sha256(raw span)` and a locator (file, byte
  offset, line; or SQLite db, table, key). `koku memory verify` re-reads and re-hashes. A span
  that held a credential is hashed with an environment salt (06-security §3.3).
- **Labels.** A turn with personal-data hits is labelled `personal` (ADR-044 thresholds).
- **Fail closed.** If the redactor raises, the turn is skipped and counted (`redaction_failed`);
  nothing unredacted is written.

## Consequences
- koku can show what the user said, redacted, and prove where it came from, without holding the
  transcript. If the user deletes the transcript, evidence becomes `unreachable`, not invalid.
- Regex redaction has false negatives (novel token formats, free-text personal data) and false
  positives (long hex ids). Security tests pin the known formats; the rest is risk R2-01.
- The assistant's reasoning about tool output is kept only as far as it is in the assistant's
  visible text.

## Amendment (2026-11-18, legacy-item: spike Q3, redaction)
Details: ADR-072 D3.

**The answer, which is the author's call from measurements; owner to confirm:**
- **Presidio stays opt-in.** On 1,500 real turns it cost about 16 ms per turn, against 0.48 ms
  for the regex stages. Most of its `PERSON` hits were code identifiers.
- **17 vendor token formats are added** to the credential stage after the gitleaks rule set
  (`EXTRA_TOKENS`):
  - each pattern leads with its literal prefix;
  - together they add about 2 % to redaction time;
  - a hostile 20,000-character input takes about 3 ms.
- **No gitleaks binary** is added, because it would bring a native dependency and an update
  channel.

**Labels only go up.** Personal data found in a turn of a `sealed` environment leaves it
`sealed`, never `personal`. The same holds for episodes, sessions and pointers drawn from it
(`security.policy.strictest`).
