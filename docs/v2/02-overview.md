# [AI-DRAFT] koku v2 — Overview: a local second brain

*Design package v2.0-draft.1, 2026-11-12. Status: proposal written in the owner's absence. Every
decision taken without the owner is an ADR marked `Proposed — assumed in owner's absence`
(`decisions/`). v1 is archived unchanged in `../archive/v1/`; where v2 does not say otherwise,
v1 still applies.*

## 1. What changes

v1 was a **build cache of business context**: it mined evidence-anchored statements from one
environment's documents and served trust-scored packs. v2 keeps all of that and adds the half v1
could not see: **what the user did and decided while working**. Most decisions are taken in a
Claude Code or Cursor conversation, never written to a document, and are lost when the session is
compacted, closed or forgotten.

> koku v2 is a local, standalone long-term memory. It ingests the user's own agent sessions
> (Claude Code, Cursor) and documents inside a boundary the user defines, redacts them before
> anything is stored, links them across applications, makes cheap background "pointers" about
> the domain and about how the user works, and serves all of it to any MCP agent through
> model-free, token-budgeted, evidence-checked recall.

## 2. Principles (v1 principles kept, three added)

| # | Principle | Source |
|---|---|---|
| P1 | No memory without evidence that can be re-checked by hash | v1 §6, kept |
| P2 | No generative model on the query path; pointers are made ahead of time | v1 §6, amended by ADR-055 |
| P3 | Count every silence: withheld, sealed, unindexed, decayed items are reported | v1 §2, kept |
| P4 | One writer per file; encrypted at rest; keys in the OS keychain | ADR-002, ADR-025, kept |
| P5 | **Redact before storing**, never at display time; raw transcripts are never copied in | ADR-056, new |
| P6 | **Nothing outside the boundary**: a source is read only after explicit opt-in, and only the part of it that belongs to the environment's root | ADR-057, new |
| P7 | **Memory ages**: behavioral memory has validity intervals, decays without reinforcement, and a newer contradicting memory supersedes an older one | ADR-059, new |

## 3. Lifecycle

```
opt-in ─▶ read (incremental) ─▶ redact ─▶ store turns ─▶ consolidate episodes ─▶ link
       ─▶ embed ─▶ pointers (background, budgeted) ─▶ recall (model-free) ─▶ decay / supersede
```

1. **Opt-in.** `koku sources enable claude-code|cursor` for an environment. The opt-in lives in
   the encrypted environment file, never in a repository file a clone could carry (ADR-057).
2. **Read.** Source adapters read `~/.claude/projects/*/*.jsonl` and Cursor's SQLite stores
   read-only and incrementally (byte offsets for JSONL; row keys and value hashes for SQLite).
   Only sessions whose working directory is inside the environment's root are read.
3. **Redact.** Every text span is redacted (secrets, tokens, credentials, PII) before it reaches
   DuckDB. Tool results and model "thinking" are not stored at all; tool calls are reduced to the
   tool name and the paths they touched (ADR-056).
4. **Store.** Session → Turn rows with the redacted text, the redaction counts, the SHA-256 of the
   raw span and its locator (file, byte offset, line). The hash makes every memory re-checkable
   against the source without keeping the source.
5. **Consolidate.** Turns are grouped into Episodes (a contiguous stretch of one session about one
   task), with the files touched and a deterministic title.
6. **Link.** Episodes are linked to the documents and code they touched and to episodes in other
   applications that touched the same files in the same window (a Cursor chat, the ADR it
   produced and the Claude Code session that implemented it become one linked set).
7. **Embed.** Turns, episodes and pointers are embedded (int8) into the same encrypted file, by a
   deterministic hashing encoder by default or by BGE-M3 when the user selects it (ADR-058).
8. **Pointers.** In the background, within a per-run and per-day token budget, a pointer generator
   produces short inferences — decisions and their reasons, preferences, recurring corrections,
   open threads, who decided what, domain facts — each citing the turns it came from. Tier T0 is
   deterministic (cue rules, no model); a model pass runs only through the user's Claude Code or
   Cursor CLI on an explicit `--remote`, and only for spans whose label permits it (ADR-064).
9. **Recall.** `ctx_recall` ranks by vector similarity, fuses keyword matches,
   weights by trust, filters by validity time, and returns a token-budgeted pack whose every line
   cites evidence. No generative model runs.
10. **Age.** Pointers decay unless reinforced; a newer contradicting pointer supersedes an older
    one with `valid_to` set; the user can forget any node, and a tombstone stops re-ingestion from
    bringing it back (ADR-059).

## 4. What stays from v1

The engine/shim split, the socket IPC, encrypted per-environment DuckDB 2.0 files, the keychain
and recovery key, the statement model and query plans (`ctx_search`, `ctx_context_for`,
`ctx_get`, `ctx_record`), the Me node and the remote gate (the review queue, model prose mining
and the Phase 0 eval harness were removed, ADR-065). The v1
document miners become the **documents source** of v2; their statements are memory nodes like the
rest and are linked to episodes.

## 5. Scope of v2.0

| In | Out |
|---|---|
| One user, one machine, macOS 14+ / Linux | Teams, sync, cloud, remote access |
| Claude Code JSONL transcripts; Cursor chat/composer history (local SQLite) | Claude desktop app chats, ChatGPT, browser history, Slack DMs |
| Redaction before storage; minimization of tool output | Storing raw transcripts, tool results, thinking blocks |
| Local embeddings (BGE-M3 or the hashing fallback); FTS fallback | Remote embedding APIs |
| Background pointers: T0 rules; Claude Code or Cursor CLI on `--remote`, behind the label gate | Any model call on the query path; a local model runtime |
| `koku eval --live` on the user's own sessions, local-only | Committing real-session questions, answers or results |

## 6. Guarantees

- A memory that cannot cite at least one stored evidence row with a raw-span hash is not stored.
- No secret matched by the redaction stage reaches the database, the logs or a pointer
  (`tests/security/` plants secrets in fixtures and asserts this).
- No source is read before the user opted it in for that environment; no session outside the
  environment's root is read.
- Retrieval answers without a generative model; the only model allowed on the query path is the
  local embedding encoder of ADR-058, and recall degrades to FTS when it is not available.

## 7. Reading order

`00-status-review.md` → `01-prior-art.md` → this file → `03-data-model.md` → `04-architecture.md`
→ `05-contracts.md` → `06-security-and-privacy.md` → `07-evaluation.md` → `decisions/`.
