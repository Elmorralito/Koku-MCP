# [AI-DRAFT] 10 — The knowledge graph explorer

Decision record: `decisions/ADR-071-knowledge-graph-explorer.md`. Part B (the teaching loop and
its loopback UI) is `09-teaching-loop.md`. The explorer runs on the same server and shares its
defences.

## 1. Goal
A person should be able to see, without reading code or CLI output:
- **How the graph is built:** sessions → episodes → turns, the pointers inferred from them, the
  documents and statements beside them, and the links that join them.
- **How it works:** why a pointer has its trust, how it fades, what replaced what, what a person
  changed, and why recall answered a question the way it did.

`koku explore` opens it in the browser. It is off until that command runs, and it binds to
127.0.0.1 only.

## 2. What is shown

| Node (`group`) | Id | Comes from |
|---|---|---|
| session | `SE-` | `mem_sessions` (one Claude Code or Cursor conversation) |
| episode | `EP-` | `mem_episodes` (a consolidated stretch of a session) |
| turn | `TU-` | `mem_turns` (redacted), listed one episode page at a time |
| pointer | `PT-` / `PF-` | `mem_pointers` (decision, preference, correction, open thread, who decided, domain fact) |
| statement | `S-` | v1 `statements` (rules, constraints, facts from documents) |
| concept | `C-` | v1 `concepts` |
| file | `A-` / `path:` | v1 `assets`, or a path an episode touched that no asset holds |
| cluster | `CL:` | many nodes folded into one (level of detail) |
| me | `ME` | the Me node: always a withheld placeholder |

| Edge (`type`) | Meaning |
|---|---|
| `contains` | session → episode → turn; asset → statement |
| `next` | consecutive episodes of a session, consecutive turns of an episode |
| `touched` | episode → file |
| `cites` | episode → v1 statement whose evidence is in a touched file |
| `same_thread` | episodes of different sessions that touched the same files within 72 h |
| `evidence` | pointer → the turn (or episode) it quotes |
| `supersedes` / `merged_into` | newer pointer → the one it replaced; merged → kept |
| `human` | a person's own link (ADR-069 D5) |
| `about`, `conflicts_with`, ... | the v1 layer edges between statements and concepts |

## 3. Views and filters
- **Overview:** one cluster per source app (sessions, turns), per pointer kind, per statement
  type, plus the 25 busiest files. Edges between clusters carry counts, for example 2 preference
  pointers came from claude_code sessions.
- **Sessions** (by source app), **a session** (its episodes, the files they touched, the
  statements they cite, the threads they share with other sessions, the pointers drawn from
  them), **an episode** (its turns, a page at a time, and which pointer quotes which turn),
  **a pointer kind** (the pointers with their supersession chains and the episodes they came
  from), **a file** (the episodes that touched it, its statements and their concepts),
  **statements** (by type), **timeline** (counts per day, week or month, and the items when
  there are 300 or fewer, time running left to right).
- **Neighbours:** any node's one-edge surroundings ("Open" on a node without a view of its own).
- **Filters:** status (active, superseded, decayed, deactivated, merged, forgotten), kind of node,
  label, source app, time window (the person's local days, "To" included), minimum trust.
  - An unknown value is refused, never widened.
  - An empty selection is refused in the page.
  - Context nodes (a superseded pointer shown for its chain) skip only the status and trust
    filters.

## 4. Level of detail
Every view is capped at `limit` nodes: 100, 300 (default), 600 or 1,000.
- What does not fit becomes one cluster node, for example "117 more decision pointers", and opening
  it shows the next page.
- Turns come 50 per page.
- The focus node is the only node that may exceed the cap. Clusters do not count toward it.

So a view costs the same in a 100k-turn environment as in a small one (§8).

## 5. Node detail: why it is so
- **Pointer:**
  - its trust and why (rule tier or a person, sessions seen in, the user's words or the
    assistant's);
  - how it fades: state, strength, half-life, and days until it stops being served unless seen
    again;
  - evidence turns, the supersession chain, links, every change a person made (who, when,
    why) and notes.
- **Statement:** status, trust, the person's confirm or deactivate, evidence quotes with the
  file they come from.
- **Episode:** summary, files, turn count, pointers drawn from it.
- **Turn:** its text and the pointers that quote it.
- **Session:** its source, times and episode count.

From a node, the page offers:
- **Open** (expand);
- **Link to…** (then click the other node);
- **unlink** on a person's link;
- **Teach about it**, which opens the teaching page on that node with the actions that fit it.

## 6. Explain recall
Type a question and the page shows what `ctx_recall` would answer, and why:
- **The verdict** (SUFFICIENT, LIKELY_SUFFICIENT, INSUFFICIENT) and its reasons.
- **How it ran:** the encoder and query terms, whether history mode was on, and how far the
  vector and keyword rankings agree.
- **The formula:** `score = RRF × trust_factor × strength_factor × pointer_boost`.
- **A table of every candidate:** vector rank and cosine, keyword rank and score, RRF, each factor,
  the final score, and the outcome (delivered, delivered as evidence, cut by budget).
- **The path as a graph:** query → vector ranking and keyword ranking → candidates → pack, with
  evidence turns beside their pointers.

The ranking is the same function as recall's (a test compares the ids). It is a diagnostic, so it
does not feed the teaching signals.

## 7. Live
The page long-polls the engine's event feed (ids only) through the server. On any event it
refetches the view it shows and flashes the nodes whose ids the event named. Measured: about
315 ms from the event to the redrawn view, 300 ms of which is a deliberate debounce. The ticket
asks for about 2 s.

## 8. Scale (measured 2026-11-17, MacBook M4, `tests/perf/test_graph_scale.py`)

The fixture is 100,000 turns in 500 sessions over a year:
- 5,000 episodes, 2,500 pointers (one in ten superseded);
- 300 files, with `touched`, `next` and `same_thread` links.

Server (one call each, hashing encoder):

| View | ms |
|---|---|
| overview | 11 |
| sessions of an app | 7 |
| a session | 10 |
| an episode | 10 |
| a pointer kind (cap 300) | 19 |
| a pointer kind (cap 1,000; 834 nodes) | 28 |
| a file | 7 |
| timeline | 2 |
| neighbours of a pointer | 11 |
| node detail (pointer / episode) | 6 / 5 |
| explain recall | 248 |

Loading the fixture took about 56 s. That is fixture generation, not something a person waits
for.

Browser, Chromium in the app's browser pane, measured after warm-up. Layout is a force
simulation with a Barnes–Hut quadtree (O(n log n) per step). It settles within a 400 ms budget
before the first frame and keeps settling on screen if it runs out:

| View at 100k turns | Nodes | Layout |
|---|---|---|
| overview | 34 | 260 steps in 2–6 ms |
| files | 300 | 260 steps in ~35 ms |
| sessions | 500 | 260 steps in ~100 ms |
| decision pointers, cap 1,000 | 834 | 230 steps in 400 ms (the rest on screen); server 352 ms before the N+1 fix, 28 ms after |

## 9. Security and privacy
The explorer runs on the teaching UI's server (ADR-069 D7). It inherits:
- 127.0.0.1 only;
- a single-use launch key in the URL fragment, traded once at `/api/session` for a session key kept in memory (the launch key is dead after, so the copy a browser's history keeps opens nothing); the session key travels as the `X-Koku-Token` header, compared in constant time;
- `Host` and `Origin` checks, and no CORS grant;
- JSON-only POST bodies of at most 64 KiB;
- a CSP with own script and style only and no inline code;
- `no-store`, idle shutdown (only keyed requests keep it alive), a socket timeout, at most 32
  connections at once, and no request logging.

On top of that:
- **Reads only.** A person's link or unlink is a teaching action, previewed and approved with
  `actor = "ui"` and the preview's `base`.
- **Stored text is never HTML.** It is drawn with `fillText` on the canvas or set with
  `textContent`. Every `href` is a fixed same-origin path.
- **Withheld means no text in any field.** `sealed` and forgotten nodes show none: label,
  detail, chain entries, evidence, notes and history notes. Each chain entry and evidence turn is
  checked on its own, because a visible pointer may replace a sealed one. Episodes that forget
  left blank, and sessions forgotten by id, are placeholders too.
- **The Me node** is only the `ME` placeholder.
- **Paths** are relative to the environment root.
- **The explain-recall question** goes in a POST body, never in a URL.
- **Filters** travel as JSON in a query parameter. They hold no user content and are validated
  by the engine.

**Residual risk** (as in ADR-069 R2-04): an agent with shell access can start
`koku explore --no-browser` and read the printed key. It can already read the same content
through the CLI. A link preview's `base` is a constant, because a link has no prior row, so a
holder of the key can apply a link without previewing it. Every UI write needs the key.

## 10. Acceptance criteria

| Criterion | Status | Where |
|---|---|---|
| Opens from one command, shows a fixture environment, reflects new ingest or pointer events within ~2 s | Done | `koku explore`; browser walkthrough on the fixture; event to redrawn view ~315 ms (§7, measured by hand in the browser); that a change reaches the feed: `test_a_link_is_an_event_the_explorer_sees` |
| Stays responsive on the 100k-turn perf fixture; load and render times recorded | Done | §8; `tests/perf/test_graph_scale.py` (opt-in, `KOKU_PERF=1`); every view ≤ 1,500 ms asserted |
| "Explain recall" shows the ranking factors and sufficiency reason for any query | Done | `memory.explain`; `test_explain_recall_shows_every_factor`; §6 |
| Every human action has tests (supersession, deactivate/reactivate, tombstone, audit, undo); recall reflects a correction at once | Done in Part B; `link`/`unlink` added with undo, audit and forget tests | `tests/test_teach.py`, `tests/test_graph.py` |
| End-to-end teaching session changes a recall answer, every write approved | Done in Part B | `tests/test_teach.py` |
| ADRs for the UI transport and the teaching protocol; security review of the UI surface | ADR-069, ADR-071 written. Independent code review done (§11). **independent security review: not done; requested in the PR** | |
| ADR-066 holds | Done: no model call anywhere in Part A | `test_models_only_through_the_three_clis` |

## 11. Independent review (2026-11-17)
A separate reviewer read the diff and probed it against the real engine. All 15 findings are
addressed. Each fix that could be tested has a regression test in `tests/test_graph.py`
("review regressions").

| # | Finding | Fix |
|---|---|---|
| 1 | A sealed statement's text, evidence quotes and notes appeared in node detail | Detail scrubs every text field of a withheld node |
| 2 | A sealed predecessor's text appeared in a visible pointer's chain | Each chain entry and evidence turn is scrubbed on its own |
| 3 | A forgotten episode kept its file list, its links (a person's too) and the link's audit `why` | Forget clears the files and drops every link touching forgotten nodes. Forgotten episodes are withheld. The audit scrub covers ids forgotten by name |
| 4 | Undoing an old link removed a newer one between the same nodes | The link fingerprint includes the transaction that wrote it |
| 5 | Timeline items ignored the date window | Window, status and trust are in the item SQL |
| 6 | Overflow clusters could not be paged; the file view never showed one | One paging helper for every list view; clusters carry the next `offset` |
| 7 | A phantom "more turns" cluster (tool calls counted, not shown); turns folded by a small cap were skipped | Tool calls are not counted; the next page starts at the first turn left out |
| 8 | Context nodes bypassed every filter | They skip only status and trust |
| 9 | Re-segmenting episodes deleted a person's links | `human` links are kept; the explorer skips an end that no longer exists |
| 10 | "To" excluded its own day and dates were read as UTC | Local days, with "To" included |
| 11 | Unchecking every label or kind showed everything | Refused in the page |
| 12 | Link ids split on the first `\|` | Ids containing `\|` are refused |
| 13 | A malformed `&n=` fragment stopped the teaching page's script | Decoding is guarded |
| 14 | A link preview's `base` is constant | Accepted and documented (§9) |
| 15 | Linking an `A-` id without a v1 `assets` table gave HTTP 500 | Treated as "not found" |

Found and fixed during the browser walkthrough before the review:
- the node cap was bypassed by context nodes (the 100k test caught it);
- the layout jumped under the pointer;
- clusters overlapped;
- a double-click rendered the detail twice;
- the recall table stayed open on other views;
- the timeline canvas was not laid out by time;
- the layout was O(n²) in practice (replaced by Barnes–Hut);
- the kind view made N+1 queries.

### Full audit, second round (2026-11-17)
Four independent tracks audited all of legacy-item (Parts A and B). Each confirmed defect is fixed
with a regression test (`tests/test_teach.py` and `tests/test_graph.py` "full audit regressions",
`tests/test_explore_surfaces.py`, `tests/test_teach_surfaces.py`).

| Track | Finding | Fix |
|---|---|---|
| Security | The launch key reached the browser's history on disk, and cross-page links put it back | Single-use launch key traded for an in-memory session key; links carry no key |
| Security | An approval field the client left out was filled with the agent's text | Omitted fields read as empty; the proposal is only a schema prefill |
| Security | Any web page could keep the server alive by fetching its page | Only keyed requests reset the idle clock |
| Security | No limit on open connections | At most 32 at once |
| Teaching | Undo chains deeper than 3 left the log wrong (a live confirm read as undone) | The whole chain is walked |
| Teaching, security, contracts | Removing a source left forgotten words in the audit log | `_drop_source` scrubs, including rows that cite deleted turns |
| Teaching | Merging a person's pointer into a machine one lost its protection | The kept pointer becomes a person's |
| Teaching | Redoing an undone `add` could make two live pointers on one key | Revival checks the key as the plan leaves it |
| Teaching, contracts | A person's pointers never surfaced as `fading` | Only trust and recurring-correction questions skip them |
| Teaching | The run closed a person's open thread | It no longer does |
| Explorer | `same_thread` links survived a forget | Forget and relinking drop them |
| Explorer | Episode, session and file views missed the focus node's own human links | Added |
| Explorer | The file list could not be paged | Paged, and the overview's "more files" opens the rest |
| Explorer | A live refresh threw away the person's pan and zoom; a slow answer could land under newer crumbs | Refreshes keep the view; only the latest request draws |
| Explorer | Editing the why in a link review could enable Approve with an older preview, and stuck after a refusal | One ticket per preview; any edit previews again |
| Explorer | The first live event after start was dropped | The page first reads where the feed is |
| Explorer | A forgotten episode or session could still be linked | Treated as missing |
| Explorer | A malformed evidence value crashed the views | Read as empty |
| Explorer | The kind view fetched every pointer of the kind | Paged in SQL |
| Contracts | `/koku:teach` was not a real command | The plugin ships `commands/teach.md` (same text as the MCP prompt) |
| Contracts | `ctx_explain` showed a sealed node's text | Withheld, as in the explorer |
| Contracts | A merge or keep_both accepted one node's base | Two-node changes need the whole preview's base |
| Contracts | `koku teach log` showed 5 entries; a missing id said "no node with that id" | 50 by default; `CTX-QRY-002` with a usage hint |
| Contracts | Candidate reasons, CLI dispatch and several assertions were untested or vacuous | Tests for every reason, the cooldown, ordering, the CLI, and stronger assertions |

Left as documented limits (low): undoing an `add` drops evidence the run attached to it later;
undoing a statement `confirm` restores the trust stored at confirm time until the next trust
refresh; on Linux, opening the browser passes the (single-use) launch key in process arguments;
`--no-browser` or a failed browser launch prints it.

## 12. Known limitations
- Overview per-app cluster counts and evidence edges now respect the label filter and time window
  (#18); a pointer-kind view still shows the superseded and merged pointers of its chains, so it
  can hold more than its cluster's count.
- Above about 800 nodes the layout finishes on screen rather than before the first frame.
- The canvas carries `role="img"` and a dynamic summary `aria-label`, but is not individually
  focusable per node for screen readers; the node list under it (buttons) and the detail panel are
  the accessible path.
- A link whose episode end was re-segmented away stays in the table and the audit log. The
  explorer drops it from views.
