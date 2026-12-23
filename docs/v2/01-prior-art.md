# 01 — Prior art and source-format survey (koku v2 "second brain")

Status: research note, 2026-11-12. Scope: (1) what existing agent-memory systems do and what koku
should borrow or avoid; (2) how to read Claude Code and Cursor local history safely.

koku v2 recap (the yardstick for every "Borrow/Avoid" below): single machine, single user, no
network; ingest Claude Code JSONL + Cursor history; redact secrets/PII **before** storage; consolidate
turns into episodes; background "pointers" (short inferences citing evidence nodes) from a cheap local
model (Ollama); **model-free** query path (BGE-M3 int8 + DuckDB `vss`, FTS fallback); encrypted DuckDB.

Sources are third-party unless marked (primary). Anything I could not confirm against a primary
source is flagged inline and collected in "Claims I could not verify" at the end.

---

## Part 1 — Memory systems

### 1.1 Mem0 (library + platform)

- **What:** LLM-driven fact extraction from conversations into a vector store (optionally a graph).
  Paper: arXiv 2504.19413 (primary, https://arxiv.org/abs/2504.19413). Repo: https://github.com/mem0ai/mem0.
- **Write path (paper):** per message pair, an LLM extracts candidate facts using a rolling summary
  + recent messages; each fact is compared to top-k similar memories and an LLM tool call picks
  `ADD | UPDATE | DELETE | NOOP`. Graph variant "Mem0g" stores entity/relation triples (Neo4j) and a
  conflict resolver marks outdated relations invalid.
- **Write path (current README, "New Memory Algorithm (April 2026)"):** "single-pass ADD-only
  extraction — one LLM call, no UPDATE/DELETE"; nothing is overwritten. Retrieval is "single-pass",
  multi-signal (semantic + BM25 + entity matching). Default LLM `gpt-5-mini`, default embedder
  `text-embedding-3-small`.
- **Model at query time?** Embedding call only for plain search, per README wording; graph/rerank
  modes historically invoked an LLM for query entity extraction (verify per version).
- **Time / contradictions / forgetting:** paper used LLM-judged DELETE/UPDATE; the 2026 algorithm
  moved to append-only accumulation, i.e. contradiction handling shifts to retrieval ranking.
- **Privacy:** library is local-capable, but defaults are hosted OpenAI models.
- **License:** Apache-2.0 (README).
- **Borrow:** append-only fact store (matches koku's evidence-first design); multi-signal retrieval
  (vector + BM25 + entity) without an agentic loop; extraction context = rolling summary + recent turns.
- **Avoid:** LLM-in-the-loop UPDATE/DELETE on the write path (expensive, non-deterministic,
  destroys evidence — Mem0 itself backed away from it); hosted-model defaults.

### 1.2 OpenMemory MCP (Mem0)

- **What:** "private, local-first" MCP server on top of Mem0; tools `add_memories`, `search_memory`,
  `list_memories`, `delete_all_memories` (https://mem0.ai/blog/how-to-make-your-clients-more-context-aware-with-openmemory-mcp).
- **Storage:** Docker Compose: FastAPI+MCP (port 8765, SSE) + Qdrant + Postgres + Next.js UI.
- **Model at query time?** embedder call; extraction on write via configured LLM (Ollama possible).
- **Status:** folded into `mem0ai/mem0/openmemory`; DeepWiki describes it as "legacy"
  (https://deepwiki.com/mem0ai/mem0/15.1-openmemory-overview-and-migration). One third-party table says it
  was removed from the monorepo in 2026-07 — unverified.
- **Privacy:** local when configured with Ollama; network services exposed on localhost ports.
- **License:** Apache-2.0 (inherits mem0 repo).
- **Borrow:** the minimal 4-tool MCP surface as a sanity baseline; the dashboard idea (user can see
  and delete what is stored).
- **Avoid:** a multi-container stack (Docker + Qdrant + Postgres) for a single-user tool; SSE network
  listener; `delete_all` as an agent-callable tool.

### 1.3 Letta (formerly MemGPT)

- **What:** stateful agent platform; the agent manages its own memory via tool calls
  (https://github.com/letta-ai/letta, docs https://docs.letta.com/guides/agents/memory).
- **Design:** in-context **memory blocks** (classically `persona`, `human`; editable via
  `core_memory_append/replace`), **recall memory** (full message history, `conversation_search`),
  **archival memory** (vector store, `archival_memory_insert/search`; Postgres + pgvector when
  self-hosted). FIFO eviction from context with the model deciding what to save first.
- **Sleep-time compute:** background "sleep-time" agents reorganize memory between interactions
  (paper April 2025; later productized). Third-party notes mention a git-backed markdown "MemFS" in
  Letta Code — unverified.
- **Model at query time?** Yes — retrieval is the agent itself calling tools.
- **Time/contradictions:** whatever the agent writes; no temporal model.
- **Privacy:** self-hostable; model-agnostic.
- **License:** Apache-2.0 (repo listing). The server moved to `letta-ai/letta-code`; the V1 server is
  on an `archive` branch.
- **Borrow:** small always-loaded "core" block (koku's `context_for` digest); **sleep-time** idea =
  koku's background pointer generation; strict separation of raw history (recall) vs distilled
  memory (archival/blocks).
- **Avoid:** making the serving model responsible for memory writes (costly, drifts, unauditable);
  coupling memory to a specific agent runtime.

### 1.4 Zep / Graphiti (bi-temporal knowledge graph)

- **What:** Graphiti is a temporally-aware KG engine; Zep is the hosted service on top. Paper:
  arXiv 2501.13956 (primary, https://arxiv.org/abs/2501.13956). Repo: https://github.com/getzep/graphiti.
- **Design:** three subgraphs — **episodic** (raw episodes), **semantic entity** (entities + fact
  edges), **community** (clusters). Each fact edge is **bi-temporal**: event time (valid from / valid
  to) and ingestion time (created / expired). New edges that contradict a semantically related edge
  between the same entities **invalidate** the old edge (set its invalid time) rather than delete it;
  dedup is constrained to edges between the same entity pair. Prioritizes newer information on the
  transactional timeline.
- **Retrieval:** hybrid semantic embeddings + BM25 + graph traversal, "without reliance on LLM
  summarization" (README). Optional rerankers (some LLM-based). So query = embedder call (+ optional
  reranker), no generation.
- **Backends:** Neo4j, FalkorDB (incl. embedded "Lite"), Neptune; **Kuzu deprecated** ("no longer
  maintained"). Ollama via OpenAI-compatible client, with a README warning that small local models
  often emit schema-invalid JSON.
- **MCP:** reference `mcp_server/` — explicitly "no authentication, no authorization, and no
  prompt-injection protection".
- **Zep CE:** end of support announced 2025-04-02 (primary,
  https://www.getzep.com/blog/announcing-a-new-direction-for-zeps-open-source-strategy/); Graphiti is the
  only maintained OSS piece.
- **License:** Apache-2.0.
- **Borrow:** **bi-temporal columns** on derived facts/pointers (`valid_from/valid_to` +
  `recorded_at/superseded_at`); **invalidate, never delete**; episodes as first-class evidence nodes
  that every derived fact cites; dedup scoped to same subject pair; hybrid BM25+vector with no LLM.
- **Avoid:** LLM entity/edge extraction on the hot ingest path with a small model (schema failures);
  a separate graph DB (DuckDB tables + recursive CTEs suffice at single-user scale); Kuzu (archived).

### 1.5 Cognee

- **What:** "memory control plane" with an ECL pipeline (Extract → Cognify → Load) building a KG +
  embeddings (https://github.com/topoteretes/cognee). Older API `add/cognify/memify/search`; current
  README documents `remember/recall/improve/forget`.
- **Storage:** embedded defaults historically SQLite (relational) + LanceDB (vector) + Kuzu (graph);
  newer material mentions a Kuzu fork "Ladybug" and a single-Postgres mode (unverified).
- **Model at query time?** Without an LLM key, `recall` returns matching source text (no generation);
  with a key, completion-style search modes call the LLM. Local extraction via bundled GLiNER.
- **Forgetting:** explicit `forget`; "improve/memify" = post-hoc enrichment pass.
- **Privacy:** fully local possible (GLiNER + local embedder + Ollama). MCP server via Docker (port 8001).
- **License:** Apache-2.0.
- **Borrow:** **small non-generative extractor** (GLiNER-style NER) for entities instead of an LLM;
  explicit enrichment pass separate from ingest; "no key → return evidence, not an answer" stance.
- **Avoid:** three storage engines; search modes that silently switch to LLM completion.

### 1.6 Basic Memory

- **What:** local-first MCP KB where **Markdown files are the source of truth** and SQLite is a
  derived index (https://github.com/basicmachines-co/basic-memory, https://docs.basicmemory.com/reference/technical-information).
- **Design:** notes with observations/relations parsed from Markdown; `memory://` URLs; tools such as
  `search_notes`, `build_context`, `recent_activity`; hybrid FTS + vector (FastEmbed) ranking.
- **Model at query time?** No generation; local embedding only.
- **Privacy:** local files (`~/basic-memory`), Obsidian-compatible; optional paid cloud.
- **License:** **AGPL-3.0** — do not copy code into koku.
- **Borrow:** human-inspectable export (koku could render pointers/episodes to read-only
  Markdown); stable URI scheme for citations (`koku://episode/<id>`); `recent_activity` tool shape.
- **Avoid:** files-as-truth (conflicts with encryption-at-rest and redaction guarantees); AGPL code.

### 1.7 A-MEM (Agentic Memory, Zettelkasten)

- **What:** paper arXiv 2502.12110 (primary, https://arxiv.org/abs/2502.12110); code
  https://github.com/WujiangXu/A-mem-sys (also `agiresearch/A-mem`).
- **Design:** each memory is an atomic note with LLM-generated keywords, tags, contextual
  description and embedding. On insert: **link generation** (nearest neighbours → LLM decides links)
  and **memory evolution** (LLM may rewrite neighbours' context/tags).
- **Model at query time?** Retrieval is embedding top-k (+ linked notes); the LLM cost is on write.
- **Time/contradictions:** none explicit; evolution mutates old notes in place.
- **License:** not confirmed (see unverified list).
- **Borrow:** atomic note + explicit links = koku pointer + `cites` edges; "expand to linked
  neighbours" at retrieval time (cheap, model-free).
- **Avoid:** in-place rewriting of existing notes (destroys provenance); per-insert LLM calls.

### 1.8 Claude Code built-ins (CLAUDE.md + auto memory)

Primary: https://code.claude.com/docs/en/memory.

- **CLAUDE.md:** user/project/org instruction files, `@path` imports (max depth 4), `.claude/rules/`
  with path scoping; `AGENTS.md` read directly from v2.1.277.
- **Auto memory:** Claude writes notes to `~/.claude/projects/<project>/memory/` — `MEMORY.md` index
  (first **200 lines or 25KB** loaded every session) + one topic file per memory with a `type`
  frontmatter field (`user`, `feedback`, `project`, `reference`). Shared across worktrees of a repo;
  machine-local; settings `autoMemoryEnabled`, `autoMemoryDirectory`, env
  `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`. Observed locally: `MEMORY.md` + topic files present.
- **Retention:** transcripts are swept after `cleanupPeriodDays` (default **30**,
  https://docs.anthropic.com/claude/docs/claude-code/settings); memory dir is excluded from the sweep.
- **Model at query time?** No retrieval at all — whole index injected; topic files read on demand.
- **Borrow:** the 4-type taxonomy for pointer kinds; a hard **budget** for the always-loaded digest;
  "skip what is derivable from code/git".
- **Avoid:** relying on it as history (it is curated, lossy). **Implication:** koku must ingest
  transcripts continuously, before the 30-day sweep deletes them, and should treat
  `memory/*.md` as an additional (high-trust) source.

### 1.9 claude-mem (thedotmack)

- **What:** Claude Code plugin that captures tool activity via hooks, has a second agent compress it
  into "observations", and injects an index at session start (https://github.com/thedotmack/claude-mem).
- **Design:** hooks SessionStart, UserPromptSubmit, Pre/PostToolUse, Stop, SubagentStop, SessionEnd;
  SQLite `~/.claude-mem/claude-mem.db` (sessions, observations, summaries) + FTS5 + **Chroma** for
  semantic search; MCP search in three steps `search` → `timeline` → `get_observations`
  (progressive disclosure); Bun-managed local HTTP worker with web viewer.
- **Model:** compression uses Claude Agent SDK / OpenRouter / Gemini (cloud); search model use
  not stated.
- **Privacy:** `<private>` tags are never stored; telemetry **on by default**; opt-in cloud sync.
- **License:** Apache-2.0 per README (earlier licensing unverified).
- **Borrow:** **progressive disclosure** (index → timeline → full evidence) — maps directly to
  koku `search` → `get`; `<private>…</private>` user-controlled exclusion marker; session-start digest.
- **Avoid:** cloud-model compression of raw tool output (that is exactly what koku's redaction is
  meant to prevent); default-on telemetry; long-running HTTP worker.

### 1.10 Cursor Memories / Rules

- Memories (beta, Cursor 1.0, June 2025) were removed from the UI in **2.1.x** (staff: from 2.1.17),
  with an "Export memories" command to `.mdc`; staff statements later conflicted on whether the
  backend still runs (https://forum.cursor.com/t/are-my-memories-gone/144057). Persistent context is
  now Rules: `.cursor/rules/*.mdc` (frontmatter `description`, `globs`, `alwaysApply`), `AGENTS.md`,
  user/team rules, `~/.cursor/rules` (since 2.1, unverified).
- **Borrow:** glob-scoped rule injection idea for `context_for(path)`.
- **Avoid:** depending on Cursor's own memory store as an ingestion source (unstable, may vanish).

### 1.11 Reference MCP "memory" server

- **What:** `@modelcontextprotocol/server-memory` — KG of entities `{name, entityType,
  observations[]}` and relations `{from, to, relationType}` persisted to `memory.jsonl`
  (`MEMORY_FILE_PATH`). Tools: `create_entities`, `create_relations`, `add_observations`,
  `delete_*` (3), `read_graph`, `search_nodes`, `open_nodes`
  (https://github.com/modelcontextprotocol/servers/tree/main/src/memory).
- **Model at query time?** No; substring search. No time, no provenance, no dedup beyond names.
- **License:** MIT (third-party listing; verify).
- **Borrow:** dead-simple entity/observation vocabulary for interop/export.
- **Avoid:** whole-graph `read_graph` dumps; agent-only writes; no timestamps.

### 1.12 Supermemory

- **What:** memory/context engine + MCP + plugins for Claude Code, Cursor, etc.
  (https://github.com/supermemoryai/supermemory). Repo MIT; whether the self-hosted **engine** is
  open source is disputed (competitor posts cite docs saying the server binary is built from a
  non-public codebase). Hosted MCP at `mcp.supermemory.ai`; MCP self-host needs a Supermemory API key.
- **Borrow:** client plugins for both Claude Code and Cursor validate koku's two-source scope.
- **Avoid:** cloud dependency; vendor benchmark claims (LongMemEval #1) as evidence.

### 1.13 MemOS

- **What:** "Memory OS" (arXiv 2507.03724, https://github.com/MemTensor/MemOS): **MemCube** unit
  holding content + metadata (provenance, versioning), scheduler/operator layers, three memory types
  (plaintext, activation/KV-cache, parametric/LoRA).
- **Borrow:** treat memory units as versioned records with provenance + lifecycle state
  (`active/superseded/archived`); scheduler concept = koku's background job queue.
- **Avoid:** activation/parametric memory (irrelevant without model hosting); framework weight.

### 1.14 LangMem (LangChain)

- **What:** MIT SDK (Feb 2025, https://github.com/langchain-ai/langmem): hot-path tools
  (`create_manage_memory_tool`, `create_search_memory_tool`) + background
  `create_memory_manager` / `ReflectionExecutor` (debounced: waits for a pause before processing) +
  procedural memory via prompt optimizers. Memory types: semantic, episodic, procedural.
- **Borrow:** **debounced background reflection** (process a session after it goes idle, not per
  turn); the semantic/episodic/procedural split.
- **Avoid:** self-rewriting system prompts (memory-poisoning target, see arXiv 2605.29960 "Hijacking
  Agent Memory"); LangGraph Store coupling.

### 1.15 Cross-cutting observations

1. Every system that is cheap at query time (Graphiti, Basic Memory, Mem0 2026, A-MEM, claude-mem)
   uses **embedding + BM25 hybrid with no generation**. koku's model-free serving is mainstream.
2. The field has moved from **LLM-decided UPDATE/DELETE** (Mem0 2025, A-MEM evolution) toward
   **append-only + invalidation** (Graphiti, Mem0 2026). Provenance survives; ranking handles recency.
3. Write-time LLM cost is the main operational complaint; small local models produce invalid JSON
   (Graphiti README). koku should keep pointers tiny, schema-constrained, and retry-tolerant.
4. **Nobody in this list redacts before storage** as a first-class stage; claude-mem's `<private>`
   tag is the closest. This is koku's differentiator — and a reason not to ship raw tool output to
   any model, local or not, before redaction.
5. Memory poisoning (instructions inside stored content) is an active research topic; retrieved text
   must be returned as quoted evidence, never as instructions.

### 1.16 What koku borrows / avoids (consolidated)

| Source | Borrow | Avoid |
|---|---|---|
| Mem0 | append-only facts; multi-signal (vec+BM25+entity) one-shot retrieval | LLM UPDATE/DELETE on write; hosted defaults |
| OpenMemory | 4-tool baseline; user-visible inventory + delete | Docker/Qdrant/Postgres stack; network listener; agent `delete_all` |
| Letta | tiny always-loaded core digest; sleep-time background processing; raw vs distilled split | agent-driven memory writes at serve time |
| Graphiti/Zep | bi-temporal columns; invalidate-not-delete; episodes as evidence; scoped dedup | LLM edge extraction on hot path; separate graph DB; Kuzu |
| Cognee | non-generative NER extractor; separate enrichment pass; evidence-only answers w/o model | 3 storage engines; implicit LLM search modes |
| Basic Memory | Markdown export; `koku://` citation URIs; `recent_activity` | files-as-truth; AGPL code reuse |
| A-MEM | atomic notes + explicit links; neighbour expansion at query | in-place note evolution; per-insert LLM |
| Claude Code memory | 4 memory types; hard digest budget; ingest `memory/*.md` | treating it as history; missing the 30-day sweep |
| claude-mem | progressive disclosure (index→timeline→evidence); `<private>` marker | cloud compression of raw output; default telemetry |
| Cursor rules | glob-scoped context | depending on Cursor Memories |
| MCP memory server | entity/observation export vocabulary | full-graph dumps; no time/provenance |
| Supermemory | two-client scope validated | closed engine/cloud dependency |
| MemOS | versioned records w/ lifecycle state; job scheduler | activation/parametric memory |
| LangMem | debounced idle-time reflection; semantic/episodic/procedural | self-modifying prompts |

---

## Part 2 — Reading the sources safely

### 2.1 Observed environment (read-only inspection, 2026-11-12)

- Cursor app: **3.29.15** (`CFBundleShortVersionString`, `/Applications/Cursor.app/Contents/Info.plist`).
- `globalStorage/state.vscdb` ≈ **11 GB** (+ `-wal` ~5 MB, `-shm`, a stale `state.vscdb.backup`).
  Also `globalStorage/conversation-search.db` (+WAL). 41 `workspaceStorage/*` dirs.
- Claude Code CLI 2.1.309; transcript `version` fields seen 2.1.299 – 2.1.321.
- Only structural facts were collected (table/key/field names, counts); no message text.

### 2.2 Cursor — version history of the chat store

| Era (approx.) | Where chats live | Notes |
|---|---|---|
| ≤0.4x "Chat" | workspace `ItemTable` key `workbench.panel.aichat.view.aichat.chatdata` (JSON tabs/bubbles) | **0 of 41** local workspace DBs still have it |
| 0.4x–1.x "Composer inline" | workspace `composer.composerData` → `allComposers[]`; messages inline in `composerData.conversation[]` / `conversationMap` | `_v` ≤ ~2 |
| 1.x–2.x | global `cursorDiskKV`: `composerData:<id>` + `bubbleId:<composerId>:<bubbleId>`; workspace keeps `allComposers` index | `_v` 3+ (doc'd ~13) |
| 3.0+ | index moves to **global**; workspace `composer.composerData` keeps only selection state; `workspaceIdentifier` added | one-way migration on first 3.0 launch |
| 3.x (observed 3.29) | index in a **`composerHeaders` SQL table** (not an ItemTable key); conversation payloads also in content-addressed `agentKv:blob:<sha256>` | `_v` 16/17/18 coexist |

Sources: https://github.com/Callum-Ward/cursaves/blob/main/docs/how-cursor-stores-chats.md,
https://github.com/mikhailsal/cursor-chronicle/blob/main/README.md,
https://forum.cursor.com/t/guide-5-steps-exporting-chats-prompts-from-cursor/2825 (all third-party,
reverse-engineered).

### 2.3 Cursor 3.29.15 — what is on disk (observed)

**Both `state.vscdb` files** — tables:
`ItemTable(key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)`,
`cursorDiskKV(key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)`,
`composerHeaders(composerId TEXT PK, workspaceId, createdAt, lastUpdatedAt, isArchived, isSubagent,
recency, checkpointAt, subagentTypeName, value TEXT)` (indexed on workspaceId/isSubagent/isArchived/recency),
`remoteAgentHeaders(sessionId PK, hostKey, updatedAtMs, value TEXT)`.

**Workspace DB** (`workspaceStorage/<id>/`, plus `workspace.json` with key `folder`, `images/`):
- `cursorDiskKV` empty; `composerHeaders` empty (populated only globally).
- ItemTable AI keys: `aiService.prompts` (array; items `{commandType, text}`),
  `aiService.generations` (array, ≤50 seen; items `{generationUUID, textDescription, type, unixMs}`,
  `type` = `composer`), `composer.composerData` (keys only `hasMigratedComposerData`,
  `hasMigratedMultipleComposers`, `lastFocusedComposerIds`, `selectedComposerIds` → migrated),
  `workbench.backgroundComposer.workspacePersistentData`, `aiCodeTracking.recentCommit`.

**Global DB:**
- `composerHeaders` table: 701 rows (600 top-level, rest subagents with `subagentTypeName` e.g.
  `explore`, `general-purpose`, `shell`). `value` JSON keys include `composerId, name, subtitle,
  createdAt, lastUpdatedAt, type, unifiedMode, forceMode, isArchived, isDraft, isWorktree,
  workspaceIdentifier, trackedGitRepos, filesChangedCount, totalLinesAdded/Removed,
  numSubComposers, contextUsagePercent`.
- ItemTable: no `composer.composerHeaders` key; instead `composer.composerHeaders.version` and
  `composer.composerHeaders.tableGateEnabled` (table migration gate). No `aiService.*` or `aichat` keys.
- `cursorDiskKV` key-prefix counts: `agentKv:` 386,483 · `bubbleId:` 153,044 · `ofsContent:` 3,430 ·
  `checkpointId:` 3,275 · `codeBlockPartialInlineDiffFates:` 3,139 · `composerData:` 705 ·
  `inlineDiff:` 697 · `composerConvHeaders:` 303 · `composerRootWriterDiagnostic:` 243 ·
  `composerTranscriptHeightTailIde:` 64 · `composerDraft:` 24 · `cursorBlame:` 16 · singletons
  (`inlineDiffUndoRedo-*`, `slashMenuItems/v7/*`, `model-nudge.*`).
- `composerData:<id>`: `_v` ∈ {16: 148, 17: 53, 18: 504}; `unifiedMode` ∈ agent/chat/multitask.
  Ordering array `fullConversationHeadersOnly[]` items `{bubbleId, type, serverBubbleId, createdAt,
  startedAtMs, completedAtMs, grouping, contentHeightHint}`. Legacy `conversation[]` non-empty in 0
  rows. Other notable keys: `conversationState` (string prefixed `~`, opaque/serialized),
  `conversationMap`, `blobEncryptionKey`, `speculativeSummarizationEncryptionKey`, `headerLog`,
  `subagentComposerIds`, `modelConfig`, `context`, `todos`, `status`, `isNAL`.
  ~290 of 705 composers have an **empty** headers array (cloud/NAL, drafts, or agent-store-only).
- `bubbleId:<composerId>:<bubbleId>`: `_v` = 3; `type` 1 = user, 2 = assistant. ~80+ keys incl.
  `text`, `richText`, `createdAt`, `toolFormerData` (`{tool, name, toolCallId, params, rawArgs,
  result, status, userDecision, error, additionalData, modelCallId, toolIndex, toolCallBinary}`),
  `allThinkingBlocks`, `thinking`, `codeBlocks`, `toolResults`, `context`, `checkpointId`,
  `conversationStateBlobIdHex`, `modelInfo`, `tokenCount`, `requestId`. In the latest 5,000 bubbles,
  ~88% of assistant bubbles have empty `text` (tool-call bubbles; content in `toolFormerData`).
- `agentKv:blob:<64-hex sha256>`: content-addressed blob store. Values are either JSON messages
  `{id?, role, content, providerOptions?}` with `role` ∈ system/user/assistant/tool and content parts
  `text | reasoning | tool-call | tool-result`, or binary protobuf tree nodes (`0x0A…`) and some
  raw text. Some providers' reasoning appears as `redacted-reasoning` (CLI store).
- `conversation-search.db`: Cursor's own FTS5 index — `conversations(fts_rowid, source ∈
  local|cloud-cache, scope, id, title, branches, updated_at, is_archived, root_fingerprint,
  cache_fingerprint)` + `conversation_fts*` (593 conversations). Useful as a cheap inventory.

**`~/.cursor/` (Cursor CLI / agent):**
- `~/.cursor/chats/<md5(workspace)>/<chatId>/store.db` (+WAL): tables `blobs(id TEXT PK, data
  BLOB)` and `meta(key TEXT PK, value TEXT)`. `meta` row `0` holds **hex-encoded JSON** with keys
  `agentId, createdAt, isRunEverything, lastUsedModel, latestRootBlobId, mode, name`. `blobs` = same
  content-addressed scheme as `agentKv:blob:` (JSON messages + protobuf nodes; walk from
  `latestRootBlobId`). Only 1 chat locally (CLI barely used).
- `~/.cursor/projects/<path-slug>/agent-transcripts/<id>/<id>.jsonl` (508 files) + `…/<id>/subagents/*.jsonl`
  + `…/<id>/compaction/*.md` (54). Written for IDE agent sessions too (slugs of IDE-opened repos present). Line
  schema: `{role, message:{content:[{type:"text",text}|{type:"tool_use",name,input}]}}` or status
  lines `{type:"turn_ended", status ∈ success|error|aborted, error?}`. **No timestamps, no ids, no
  tool_result blocks.** User text embeds XML-ish tags: `<user_query>`, `<timestamp>`,
  `<git_diff_from_branch_to_main>`, `<manually_attached_skills>`, `<external_links>`, … — the only
  per-turn time is inside `<timestamp>`. Older builds wrote flat `<id>.txt`/`<id>.jsonl` (third-party).
- Also present (not chat history, ignore initially): `ai-tracking/ai-code-tracking.db`,
  `prompt_history.json` (array), `plans/`, `projects/*/terminals`, `projects/*/mcps`.

### 2.4 Cursor — recommended ingestion strategy

1. **Prefer `~/.cursor/projects/*/agent-transcripts/**/*.jsonl` as the primary Cursor source**: plain
   append-only JSONL, no SQLite locking, stable-looking schema, covers IDE agent + subagents.
   Derive `session_id` from the directory name, `turn_index` from line order, time from the
   `<timestamp>` tag (fallback: file mtime). Strip the wrapper tags but keep `<user_query>` body.
2. **Enrich from global `state.vscdb`** for titles, workspace, timestamps, model, tool results:
   `composerHeaders` table (fallback: ItemTable `composer.composerHeaders`, then per-workspace
   `allComposers`) → `composerData:<id>.fullConversationHeadersOnly` (authoritative order) →
   `bubbleId:<composerId>:<bubbleId>` by **point lookups only** (the DB is 11 GB; never full-scan
   values; `key LIKE 'prefix%'` uses the unique index).
3. Treat `agentKv:blob:*` / `store.db` blobs as **phase-2**: JSON message blobs are easy, but
   reconstructing order requires decoding the protobuf tree from `latestRootBlobId` /
   `conversationStateBlobIdHex`. Skip protobuf until an episode is otherwise empty.
4. Legacy keys (`workbench.panel.aichat.view.aichat.chatdata`, `aiService.prompts`,
   `composerData.conversation[]`, `conversationMap`) — support via small tolerant adapters keyed on
   `_v` and key presence; emit a "skipped: unknown schema v=N" counter rather than failing.
5. Never touch values whose key names contain `EncryptionKey`; do not ingest them, do not log them.

### 2.5 Safe SQLite access (Cursor DBs are live and WAL-mode)

- **Never write.** Open with Python stdlib `sqlite3.connect("file:<path>?mode=ro", uri=True)` and
  `PRAGMA query_only=ON`; short read transactions; `busy_timeout` ~2 s; retry on `SQLITE_BUSY`.
- **WAL caveat (verified locally):** `immutable=1` **ignores the WAL** — on the CLI `store.db` it
  returned 252 blob rows vs 261 with `mode=ro`. It also disables locking, so reading a file that a
  checkpoint is rewriting can yield torn pages / `SQLITE_CORRUPT`. Use `immutable=1` **only** on a
  private snapshot copy, never on the live file.
- `mode=ro` (without immutable) still maps and may update the `-shm` wal-index; it cannot create a
  missing `-wal`/`-shm` and will not checkpoint. If "zero bytes written under Cursor's directory" is a
  hard requirement, use snapshots:
  - **Snapshot path (recommended for scheduled runs):** on APFS use `cp -c` (clonefile, instant,
    copy-on-write, no extra space even for 11 GB) to clone `state.vscdb` **and** `state.vscdb-wal`
    into a `0700` temp dir, open the clone normally (WAL replays into the clone), `PRAGMA
    quick_check` on headers only, read, then delete. On non-APFS, copy main then WAL and retry on
    checksum/`quick_check` failure.
  - The temp dir is plaintext — keep it inside koku's data dir, delete immediately, never cache.
- Do not use DuckDB's sqlite scanner on the live file (no `immutable`/`query_only` guarantees we
  can verify); read via stdlib, redact, then insert into DuckDB.
- Treat all JSON as untrusted: `json.loads` with size caps (some values are multi-MB), tolerate
  missing keys, unknown `type` codes, `null` text, and non-JSON blobs (protobuf `0x0A…`, `#!` text).
- Incremental sync: key on `(composerId, bubbleId)` / blob sha; for `composerData` use
  `lastUpdatedAt` (or `composerHeaders.lastUpdatedAt`) as the high-water mark.

### 2.6 Claude Code JSONL — schema (observed field names only)

Layout: `~/.claude/projects/<path-slug>/<sessionId>.jsonl` (104 files at depth 1) and
`<sessionId>/subagents/agent-<id>.jsonl` (+ `agent-<id>.meta.json` with `agentType, description,
finished, isBuiltIn, spawnDepth, toolUseId, …`), plus `<sessionId>/tool-results/` for large outputs
and `<project>/memory/` (auto memory).

Line `type` values seen (all files): `attachment, assistant, user, last-prompt, atis-latch,
api-request, custom-title, agent-name, api-request-blob, queue-operation, mode, system,
file-history-snapshot, isolation-latch, relocated, pr-link, cost-state, file-history-delta,
api-request-shape, tools-used, permission-mode, ai-title`. **No `summary` lines** in 2.1.299–2.1.321
(older versions wrote `{type:"summary", summary, leafUuid}`; `leafUuid` now appears on `last-prompt`).
`system.subtype`: `stop_hook_summary, api_error, local_command, compact_boundary, informational,
turn_duration`.

Envelope on `user` / `assistant` / `attachment` lines: `type, uuid, parentUuid, sessionId,
timestamp, version, cwd, gitBranch, isSidechain, userType, entrypoint`; plus on assistant
`requestId, requestedModel, effort, apiBlockIndex`; on user `promptId, toolUseResult,
sourceToolAssistantUUID, permissionDecision`; compaction: `isCompactSummary, logicalParentUuid,
compactMetadata`; also `isMeta, agentId, isApiErrorMessage`.
`message` (assistant): `id, model, role, type, content, stop_reason, stop_sequence, usage, …`;
`message` (user): `role, content`. Content block types: `text, thinking, tool_use, tool_result`.

Ingestion rules: whitelist `user`/`assistant` (+ `system/compact_boundary`, `custom-title`,
`ai-title`, `pr-link` as metadata); ignore unknown types; rebuild threads via `parentUuid` (sidechains
= subagents); skip `thinking` by default (may be large and is not user-visible); redact
`tool_result` and `toolUseResult` aggressively (they carry file contents and command output).
Files are appended live: read to the last complete `\n`, store `(path, inode, byte_offset)`
checkpoints, and re-scan if size shrinks (rotation/cleanup). Run at least daily — the 30-day
`cleanupPeriodDays` sweep deletes source files.

---

## Claims I could not verify

1. Mem0 OSS SDK uses the April-2026 ADD-only algorithm (README benchmark notes suggest the platform
   differs); and that graph memory was removed from the OSS SDK.
2. OpenMemory removed from the mem0 monorepo in 2026-07 (single third-party table).
3. Letta "MemFS" git-backed markdown store; exact current sleep-time agent API.
4. Exact Graphiti timestamp field names (paper notation vs code `valid_at/invalid_at/created_at/
   expired_at`); whether default search invokes an LLM reranker.
5. Cognee's current default graph backend (Kuzu vs "Ladybug" fork) and the single-Postgres 1.0 mode.
6. A-MEM code license (believed MIT); MemOS license (believed Apache-2.0).
7. Reference MCP memory server license (MIT per listings) and duplicate-name behaviour.
8. claude-mem's prior licence (possibly AGPL earlier) and whether its search calls a model.
9. Supermemory engine openness (MIT repo vs closed self-host binary).
10. Cursor Memories backend status after 2.1 (staff statements conflict); `~/.cursor/rules` loading.
11. Cursor version boundaries in 2.2 (which release introduced `bubbleId:` keys, `_v` 13→16, the
    `composerHeaders` table, and `agentKv:blob:`) — inferred from third-party docs + one local install.
12. Whether `-shm` is modified by a `mode=ro` reader on macOS in practice (SQLite docs imply it can be);
    the snapshot approach avoids the question.
13. Claude Code `summary` line format in older versions and when it was replaced by
    `compact_boundary`/`last-prompt` — from memory, not checked against a changelog.
