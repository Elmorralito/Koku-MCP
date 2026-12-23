# [AI-DRAFT] ADR-071: A knowledge graph explorer on the loopback server

**Status:** Accepted (2026-11-17), legacy-item Part A. Design: `../10-graph-explorer.md`. Builds on
ADR-069: it reuses D7 (the loopback HTTP server) and implements D5 (`link` / `unlink`). It answers
the ticket's "UI transport" decision for the explorer. It adds no schema change.

## Context
- A person sees what koku knows only through CLI output and what agents quote. Nothing shows
  the graph as a whole, why recall picked a node, or how a pointer came to be.
- Part B (ADR-069) built a teaching page on a loopback-only server with a per-launch key, Host and
  Origin checks and a strict CSP. A second listener would double the surface to defend.
- The engine keeps only its Unix socket. The domain event feed (ADR-068) carries ids, a type and
  counts. A person's environment can hold 100k turns, more than a browser can lay out at once.

## Decision
1. **Transport: the same loopback server, a second page.** `koku explore` opens `/explore` on
   the server `koku teach --ui` uses (127.0.0.1, random port, key in the URL fragment and the
   `X-Koku-Token` header, Host and Origin checks, JSON-only bounded bodies, a strict CSP, no
   inline script, idle shutdown). The two pages link to each other. Rejected:
   - A self-contained HTML file plus a bridge. It needs the same listener or a file-system
     channel, so nothing is saved.
   - A webview shell. It adds a native dependency and an update channel.
2. **Live updates: long-poll the event feed, not SSE.** The page long-polls `events.poll` through
   the server, as the teaching page does. A browser's `EventSource` cannot send the key header, so
   SSE would put the key in a URL, where history, a proxy or a log could keep it. Events carry ids
   only. The page refetches its view after 300 ms and flashes the changed ids. Measured: about
   315 ms from the event to the redrawn view.
3. **Read models computed on demand, not stored** (`memory/graph.py`, `GraphService`). The
   projections are:
   - overview (clusters by source app, pointer kind, statement type, busiest files);
   - by source, session, episode, pointer kind, file or statement type;
   - a timeline;
   - neighbours (any node's one-edge surroundings);
   - node detail.

   Filters are kind, source app, time window, label, status (active, superseded, decayed,
   deactivated, merged, forgotten) and minimum trust. An unknown filter value is `CTX-QRY-002`,
   never a wider view. Nothing is cached, so nothing goes stale and nothing needs a migration.
4. **Level of detail on the server.** Every view returns at most `limit` nodes (default 300, at
   most 1,000). What does not fit folds into a cluster node with a count and the view that opens
   it. Turns are listed only for one episode, 50 a page. Only the focus node may exceed the cap.
   Context nodes (a superseded pointer shown for its chain) skip only the status and trust
   filters, and count against
   the cap. The cost of a view depends on its cap, not on the environment's size. Measured at
   100k turns: every view answers in 2–28 ms; explain recall in about 250 ms.
5. **Privacy: only redacted text, and placeholders where text must not show.**
   - Every label is stored text, which was redacted at ingest.
   - `sealed` nodes and forgotten nodes (pointers with status `forgotten`, turns whose text was
     erased) are placeholders with `withheld: true` and no text in any field: label, detail,
     chain, evidence.
   - The Me node appears only as the withheld `ME` placeholder.
   - `personal` nodes are shown, as recall shows them to the user's own client.
   - Paths are relative to the environment root. An absolute path names the account.
6. **Explain recall is a read with the same ranking.** `memory.explain` runs recall with
   `explain=True`. For each candidate it returns:
   - the vector rank and cosine, the keyword rank and score;
   - the RRF score, the trust and strength factors and the pointer boost;
   - the final score and the outcome (delivered, delivered as evidence, cut by budget).

   It also returns the agreement check behind the sufficiency verdict, and the formula. The
   ranking and the pack are identical to `memory.recall`. Being a diagnostic, an INSUFFICIENT
   verdict here is not kept as a teaching signal (ADR-069 D6). The UI sends it as a POST so the
   question never sits in a URL.
7. **Link and unlink are teaching actions (ADR-069 D5).**
   - A person's link is a `mem_links` row of type `human` with the pair sorted (undirected).
   - It is previewed, approved, audited in `mem_teach_log` and undoable like every other action.
   - Only a person's links can be unlinked. Derived links (`touched`, `cites`, `next`,
     `same_thread`) are rebuilt from files and order on every cycle, so removing one would not
     stick (`CTX-TCH-090`).
   - Forgetting either end drops the link (the forget cascade now drops every link touching a
     forgotten node), and an undo that would bring it back is refused (`CTX-TCH-094`).
     Re-segmenting episodes keeps a person's links.
   - The explorer offers *Link to…* and *unlink*. Other actions open the teaching page on that
     node.

## Consequences
- One listener, one set of defences, one security review covers both pages.
- The explorer adds read methods (`graph.view`, `graph.timeline`, `graph.neighbors`,
  `graph.node`, `memory.explain`) and two event types (`nodes.linked`, `nodes.unlinked`).
  `API_VERSION` stays 1.
- The explorer is a person's tool. The MCP surface gains no graph tool; an agent can already
  call `ctx_explain` and `ctx_recall`.
- **Residual risk (unchanged from ADR-069 R2-04):** an agent with shell access can run
  `koku explore --no-browser`, read the printed key, and call the read routes. It can already
  read the same content through the CLI. Writes still need a preview `base`, and a shell agent
  could approve its own preview. Only MCP elicitation is out of a model's reach.
- **Known limitations:**
  - The layout is a bounded force simulation (Barnes–Hut). Above about 800 nodes it settles only
    partly within its 400 ms budget and keeps settling on screen.
  - Cluster nodes are not themselves filtered by every filter. For example, the overview's
    per-app counts ignore the label filter.
  - A link preview's `base` is a constant (a link has no prior row), so a holder of the key can
    apply a link without previewing it.

## Full audit amendments (2026-11-17, second round)
A four-track audit (security and privacy, teaching correctness, explorer, contracts and docs)
changed:
- **The launch key is single use.** The page trades it once at `/api/session` for a session key
  the server keeps in memory. A browser stores the launch URL in its history before the page can
  strip the fragment, so only a used key can reach disk. The two pages share the session key
  through the tab's `sessionStorage`; no link between them carries a key.
- Only keyed requests keep the server alive, and connections are capped at 32.
- Views page every list in SQL or through one helper. The kind view's cost follows the cap.
- Episode, session and file views show the focus node's own human links.
- A malformed evidence value reads as empty.
- `ctx_explain` withholds a sealed node as the explorer does.

## Review amendments (2026-11-17)
An independent review found 15 issues (`../10-graph-explorer.md` §11). The ones that change this
decision:
- Withheld means no text in *any* field. Each chain entry and evidence item is checked on its
  own.
- Forgetting drops links and episode file lists.
- A link's fingerprint includes the transaction that wrote it.

## References
- legacy-item (Part A).
- ADR-068 (service layer, event feed), ADR-069 (teaching protocol, D5, D7), ADR-048 (Me node),
  ADR-058 (recall), ADR-059 (decay, supersession).
- OWASP, "Cross-Site Request Forgery Prevention Cheat Sheet" (custom request headers).
- WHATWG HTML, "Server-sent events" (`EventSource` takes no request headers).
