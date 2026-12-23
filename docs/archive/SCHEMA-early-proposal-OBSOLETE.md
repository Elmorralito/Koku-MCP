# [AI-DRAFT] ctxgraph — schema proposal (needs your approval before ingestion is built)

This is the deliverable for steps 1–3 of the spike prompt. Nothing past this point (ingestion,
retrieval, MCP tools) is built until you approve or amend the decisions below.

## Decisions that change the earlier plan

**D1. One encrypted DuckDB file per access group, instead of encrypting individual content fields.**
Search needs plaintext embeddings, a plaintext keyword index and plaintext metadata. If content is
encrypted field by field, those still leak it. Giving each access group its own file, encrypted
with its own key, protects all of it: content, embeddings, keyword index, edges and metadata.
A query spans only the groups whose keys the caller holds, by attaching those files.
Consequences:
- Chunk text is stored as a plain column *inside* the encrypted file.
- DuckDB compresses that column itself, so there is no separate zstd step. Compressing ~1 KB
  chunks individually would gain little and would prevent keyword search.
- Edges between files of different groups are not stored. If that turns out to matter, a
  separate low-sensitivity "shared" file can hold them later.

**D2. Shared details become entity nodes, not pairwise similarity edges.**
Your "connected by shared details" idea is kept, but in a different shape. Suppose 40 documents
mention ticket `ABC-123`. Linking each pair directly would take 780 edges. Instead there is one
`entity` node for `ABC-123` with 40 `mentions` edges to it, and two documents that share the ticket
are two hops apart. Similarity between texts is computed by the vector search when a query runs
and is never stored as edges (`similar_to` exists in the vocabulary but stays off unless the evals
justify turning it on).

**D3. Node IDs come from a position in the document's structure, not from character offsets.**
The ID is a hash of source, URI and anchor, where the anchor is a heading path, a code symbol name,
or a session turn number. Character spans are stored as fields that can change. With
offset-based IDs, editing one line near the top of a document would change every ID below it and
break its edges.

## What gets stored and why

| Data | Stored? | Why |
|---|---|---|
| Source content (full files, pages) | No | Referenced by `uri` and fetched on demand by `get` |
| Chunk text (`nodes.body`) | Yes | Needed by the keyword index and for fast `get` on remote sources. It's a cache: `content_hash` detects when the source has changed |
| Embeddings | Yes | Vector search. Must be stored; regenerating them per query is too costly |
| Title, summary, metadata | Yes | Ranking and compact result packs (progressive disclosure) |
| Edges | Yes | Graph expansion |
| Validity times (`valid_from` / `valid_to`) | Yes | Stale decisions and session facts drop out of results instead of being retrieved as if current |

## Node types

| Type | Example |
|---|---|
| `document` | A markdown file or Confluence page |
| `chunk` | A heading section or a code symbol |
| `session` | One agent session transcript |
| `decision` | A recorded decision, extracted from a session or a document |
| `entity` | A ticket key, service name, or person |
| `file` | A code file (for `imports` and `touched`) |

## Edge types (all derived by rules, not by an LLM; `provenance` records which rule)

| Type | From → To | Derived from |
|---|---|---|
| `contains` | document → chunk | Chunker |
| `next` | chunk → chunk | Reading order |
| `links_to` | any → document | Markdown / HTML links resolved to known URIs |
| `imports` | file → file | Import statements |
| `mentions` | any → entity | Regex for ticket keys, service names from an allowlist |
| `touched` | session → file | Tool calls in the session transcript |
| `supersedes` | decision → decision | Explicit marker, or a newer decision on the same entity |
| `authored_by` | any → entity(person) | **Off by default.** People data is sensitive; enable it deliberately |
| `similar_to` | — | **Never materialized** unless the evals show a gain (D2) |

Graph expansion caps how many neighbors it follows from each node per hop (default 25).
Otherwise a widely mentioned entity, such as a ticket referenced 500 times, pulls in hundreds of
nodes at once.

Illustrative expansion query (not yet run, since DuckDB isn't available in the sandbox where this
was drafted):

```sql
WITH RECURSIVE expand(node_id, depth) AS (
    SELECT unnest($seed_ids), 0
    UNION
    SELECT CASE WHEN e.src_id = x.node_id THEN e.dst_id ELSE e.src_id END, x.depth + 1
    FROM expand x
    JOIN edges e ON x.node_id IN (e.src_id, e.dst_id)
    WHERE x.depth < 2
      AND e.edge_type IN ('contains', 'links_to', 'mentions', 'touched', 'supersedes')
)
SELECT node_id, min(depth) AS depth FROM expand GROUP BY node_id;
-- Neighbor cap and valid_to filter are applied in the retrieval layer.
```

## DuckDB constraints this design works around

- **No foreign keys** (integrity is enforced in ingestion code). DuckDB restricts updates and
  deletes on rows that foreign keys reference, which makes re-indexing awkward.
- **The keyword index doesn't update itself.** It's rebuilt after each ingestion batch.
- **No HNSW index during the spike.** Vector search starts as a brute-force
  `array_cosine_distance` scan. HNSW is added only if latency requires it. In that case it is
  either built in memory at startup, or persisted with the experimental flag after
  `scripts/verify_setup.py` confirms it works with encryption turned on.
- **The embedding dimension is fixed in the table definition** (`FLOAT[{EMBED_DIM}]`). Changing
  the embedding model means re-embedding into a new table.

## Open decisions (answer these to unblock step 4)

1. **First source type.** My suggestion is repo markdown docs plus your Claude Code session
   transcripts. That combination is where grep is weakest and where `touched` and `mentions` edges
   pay off.
2. **Embedding model and dimension.** Local (e.g. via Ollama or onnxruntime) or an approved API?
   This also decides `embed_dim`.
3. **Access groups.** Is it a single group (just you) or several? With a single group, D1 reduces
   to "one encrypted file".
4. **Eval questions.** 30–50 real questions in `evals/questions.jsonl`, each with the location where
   its answer lives.
5. **Language and repo location.** Python is assumed. Where should this live?
