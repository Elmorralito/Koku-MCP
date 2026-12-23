# ADR-068: A service layer between the transports and the engine's modules

**Status:** Accepted (2026-11-13; decisions D1–D4 below). Implemented in Elmorralito/koku-mcp#4: the service layer and the storage split (PR 13), with no forwarders left. The
archives decided in D2 (preserve, replay, remote resolvers) are follow-up PRs (see "Not done").
The strategy and evidence are in `docs/v2/08-service-layer-strategy.md`.

## Amendment (2026-11-17, ADR-069)
- Schema v5 adds `mem_teach_log` only; the vestigial v1 tables are dropped in a migration of
  their own (ADR-069 D4), not "in the next migration that bumps the schema version".
- Knowledge now also depends on Encoders and on the new `signals` infrastructure module (the
  unanswered-recall ring), and Recall writes to `signals`. Teaching verbs and five `teach.*` IPC
  methods join Knowledge (D4 holds: Knowledge owns node-level writes). New event types are listed
  in ADR-069.

## Decisions (2026-11-13)
- **D1, wire names: keep the v1 names.** `API_VERSION` stays 1, and the IPC names are not
  renamed to `<service>.<verb>`. No per-method typed request models are planned, because they
  were to come with the rename.
- **D2, keep/cut: as recommended, and archive remote resolvers.**
  - Keep the Me node and the `assess` / `compare` plans.
  - Archive preserve (ADR-052), replay (ADR-054) and remote resolvers (ADR-051).
  - Leave the vestigial tables until the next schema bump. See "Keep / cut" below.
- **D3, event history: in memory.** The 10,000-event ring is not persisted. A client that falls
  behind sees `gap` and reloads.
- **D4, service catalog: confirmed as built.** Me, Preserve, Remote and Scheduler are separate
  services, Recall is read-only, and Knowledge owns node-level writes.

## Context
- `Engine` (`src/koku/engine/service.py`) was one class with 66 methods in 1,561 lines. Most
  of it was plumbing that every method shared: one `RLock`, an LRU of open environment files,
  `_require` / `_with`, a dirty set and an idle clock. The domain logic already lived in
  function modules (`brain`, `me`, `push`, `preserve`, `vault`, `session`, `remote`, `replay`).
- `Engine` was also the in-process implementation of the `Client` protocol
  (`cli/common.py:open_client`). The IPC server dispatched 42 hand-written handlers with mixed
  namespaces. Which methods counted as admin-only was inferred from the `"admin."` prefix.
- `storage/environment.py` mixes the file engine (encryption, migrations, transactions,
  relocation, FTS) with the v1 repositories. v2 memory already uses a separate repository
  (`memory/store.py`, `MemoryStore`).
- About 25 of `Engine`'s 66 methods had no test (baseline: 97 passed, 1 skipped).
- legacy-item needs a change feed and a node-level write service. legacy-item needs one place where
  every guardrail is visible.

## Decision
- **Layers:** transports (`shim/`, `cli/`, `engine/ipc.py`, `engine/daemon.py`) → `contracts/`
  → `services/` → domain modules → infrastructure (`storage/`, `sources/`, `vector/`,
  `mining/`, `resolvers/`, vault and keys).
- **Contracts:** `koku/contracts/` holds `METHODS`, one `MethodSpec` per IPC method: wire
  name, service, verb, the `Client` method that sends it, an explicit `admin` flag, a `parse`
  function and a result `shape`. It also holds `Event` and `API_VERSION`. The models are
  **standard-library dataclasses, not pydantic**. pydantic is not a declared dependency (it
  only arrives through `mcp`), and the parsers keep today's error codes exactly: a missing
  required string is `CTX-QRY-002`, a non-string optional string `CTX-IPC-001`. These codes are
  pinned by `tests/test_engine_surface.py`.
  - **There are no per-method request or response models.** The strategy (§3) planned a typed
    request per verb (`def memory(self, req: contracts.MemoryRecall)`). Instead each
    `MethodSpec.parse` validates the wire params and returns a generic `Call(args, kwargs)`, and
    the services keep their plain keyword signatures, which are what `LocalClient` and the
    tests call. With D1 keeping the v1 names, typed request models are not planned.
- **Services:** Environment, Key, Me, Knowledge (node-level reads and writes), Recall
  (read-only), Session (includes push), Ingest (files and sessions), Pointer, Preserve, Remote,
  Scheduler, Policy (a delegating façade over the existing gates) and Events.
- **Shared infrastructure:**
  - `Runtime`: one engine-wide reentrant lock, the idle clock, the dirty set and background
    failure counts.
  - `EnvironmentHandles`: the registry, the key store and registry keyfile, the open-file LRU,
    the watcher, blobs and the event publish hook. The keys sit here, not in KeyService
    (strategy §2.1), because opening any environment needs them; KeyService only rotates and
    issues recovery keys.
  - `Encoders` and `EventBus`. There is no separate `Clock`: the idle clock is in `Runtime`.
  - The watcher and the failure counts sit in shared infrastructure, not in Ingest and
    Scheduler. Status, recall and relocation need them too, and this keeps the service graph
    acyclic.
- **Service graph:** smaller than the strategy's §3 sketch. The import DAG in
  `services/__init__.py` (checked by `tests/test_services.py`) is: me → environment; session →
  policy; knowledge → session, policy (+ encoders, signals, ADR-069); recall → me, encoders
  (+ signals); ingest → encoders; pointer →
  policy; scheduler → ingest; environment, keys, preserve and remote use infrastructure only.
  The planned Environment → Key, Ingest → Preserve, Policy and Scheduler → Preserve edges were
  not needed. Register, move and purge make data keys with `security.keys` and write the
  registry through `EnvironmentHandles`. Sync calls the `engine.preserve` domain
  functions, not PreserveService. Ingest's gates (redaction, labels) stay in the domain code
  they guard.
- **Composition:** plain constructor injection with no framework. `engine/service.py`
  (137 lines) builds the services. `services/local.py` holds `Services` (the container) and
  `LocalClient` (the `Client` protocol over the services). `Engine` subclasses `LocalClient`, so
  in-process callers and tests keep their API. Only the four call sites that reached into
  `Engine` internals changed.
- **Storage (PR 13):** `storage/environment.py` keeps the file engine: create, open and attach,
  migrations, `transaction` and `on_commit`, checkpoint, copy and relocation, BM25 upkeep
  (`rebuild_fts`, `fts_current`, `fts_behind`, `fts_available`), `reorder_statements`,
  `counts` and raw `execute` / `executemany`. The v1 tables moved to `storage/repos/`, one
  class per aggregate in the `MemoryStore` shape (it takes an `EnvironmentFile` and joins its
  transactions, and holds no state):
  - `AssetRepo` (`assets.py`): assets, preserved copies and the blob key.
  - `StatementRepo` (`statements.py`): statements, evidence, siblings, extensions and scenarios.
  - `ConceptRepo` (`concepts.py`) and `EdgeRepo` (`edges.py`, with graph expansion).
  - `SessionRepo` (`sessions.py`): pinned items and the delivered set.
  - `SearchRepo` (`search.py`): BM25 and text lookups, text groups and the query log.
  - The lazy text index stays on the handle (`EnvironmentFile.text_index`), because a
    repository is made per call.
  - Every caller uses the repositories: `services/`, the 17 domain modules (engine, graph,
    mining, resolvers, retrieval, security) and the v1 tests. `EnvironmentFile` has no
    forwarding methods left; it is the file engine only (630 lines; 1,915 on `main`). No schema or
    behavior change: schema v4, and the suite passed unchanged. Two v1 test modules changed their call
    sites only (`env.get_asset(...)` became `AssetRepo(env).get_asset(...)`); no expected value
    changed.
- **IPC:** `engine/ipc.py` generates its dispatch table from `METHODS` and calls
  `services.<service>.<verb>`.
- **Event feed:**
  - Events are in process and carry ids, kinds and counts, never text.
  - `EnvironmentFile.on_commit` runs callbacks after the outermost transaction commits and
    drops them on rollback. Services publish through `EnvironmentHandles.publish`.
  - Events are read with the long-poll IPC method `events.poll` on the existing Unix socket,
    so no network listener is added.
  - The server answers a long poll on a worker thread, with at most 8 at once; beyond that, a
    poll answers immediately. Before, the server answered one connection at a time, so a
    25-second poll on the accept loop would have blocked every other request.
  - The ring holds 10,000 events in memory, not persisted (D3).
  - Event types are listed in `contracts.EVENT_TYPES`. The cycle and pointer runs publish one
    summary event with counts (`memory.cycled`, `pointers.generated`). Fine-grained node events
    (`episode.created`, `pointer.created`, `link.created`) are legacy-item's. So are the other
    types strategy §4 sketched: `node.created`, `turns.ingested`, `vectors.embedded`,
    `pointer.reinforced` and `pointer.superseded`. So is the `emit=` callback that §4 planned
    for `pointers/generator.py` and `memory/link.py`. Neither is in this change.
  - The Me node publishes no node events.
- **Policy seam:** `PolicyService` delegates to each gate where it is enforced today. Two small
  extractions keep the logic in one place: `engine.preserve.may_preserve` and
  `resolvers.mcp_caller.refuse_non_connector`. The remote gate's `allow_labels` is not exposed.
  The stored-text redactor has one construction point, `redact.redactor.for_home`. The memory
  cycle, `eval --live` and `PolicyService.redactor()` all use it, and an AST test forbids
  `Redactor(...)` anywhere else in `src/`.
  `tests/security/test_policy_matrix.py` pins every gate against every sensitivity label.
- **Boundaries:** enforced by AST tests in `tests/test_services.py`.
  - Transports import no domain or storage package. One named exception is listed:
    `cli/__init__.py` → `storage.fts` for `koku doctor`.
  - Contracts import only the standard library, `koku.model` and `engine.errors`.
  - Loading the shim pulls in no service, storage, mining or DuckDB module.
  - The service import graph matches the DAG in `services/__init__.py`.
  - Every existing rule stays, including ADR-066 enforcement in place.
- **Wire names:** the v1 IPC names stay (`API_VERSION = 1`, D1). A later move to
  `<service>.<verb>` would need `API_VERSION = 2`, a one-release alias table and a new ADR.
- **Admin flag:** `test_shim_never_calls_admin_methods` reads `admin` from `METHODS`. Besides
  the `admin.*` names, these methods are marked admin because the shim never calls them: `me.*`,
  `preserve.*`, `remote.*`, `replay.*`, `origin.list` and `memory.status`.

## Keep / cut (D2, decided 2026-11-13)
- **Keep:** the Me node (MeService); the `assess` / `compare` plans (they are MCP contract
  surface).
- **Archive:** preserve (ADR-052), replay (ADR-054) and remote resolvers (ADR-051). Each is now
  one service (replay is two Recall verbs), so each removal is one follow-up PR.
  - **What archiving means:** remove the code, the CLI commands and the IPC methods. Keep the
    ADR, marked superseded by this one. Leave their tables (`preserved` and `blob_key`
    for preserve, `query_log` for replay) for the next schema bump. Remote resolvers store
    ordinary assets, which stay.
  - **Every archive PR:** removing a method from `METHODS` is a surface change, so
    `05-contracts.md` records it.
  - **ADR-066 survives the remote PR.** `NOT_CONNECTORS` lives in `resolvers/mcp_caller.py`,
    and AGENTS.md forbids weakening it. If that module goes, `NOT_CONNECTORS`, its check and
    `tests/test_engine.py::test_models_only_through_the_three_clis` must move, unchanged in
    what they enforce, not be deleted.
- **Vestigial tables:** `extraction_cache`, `recheck_queue`, `rules`, `plans`, `review_queue`
  and `adjacency` stay in schema v4. They are dropped in the next migration that bumps the
  schema version.

## Not done
- **D2 archives:** preserve, replay and remote resolvers are removed in follow-up PRs, one per
  feature, after this PR merges.
- **Re-homing `tests/v1/`:** its 21 tests still sit in `tests/v1/`, by the old layout. They run in
  the main suite, so nothing is lost. Strategy §6 planned to move them into per-service test
  modules; that is deferred.
- **Fine-grained events:** see the event feed above.
- **Evaluation service:** `eval --live` stays behind a lazy import in `cli/evaluate.py`.
  `koku.eval` is not on the transport deny list.

## Consequences
- New features attach to one service (Knowledge for legacy-item) and to one seam (Policy for
  legacy-item) instead of to `Engine`.
- A wire rename cannot silently weaken the shim rule, because the admin flag is metadata.
- Tests grew from 97 to 168 (16 characterization, 17 service-layer, 38 policy-matrix cases), and
  coverage is 89.1 %.
  `services/` and `contracts/` are in the coverage gate. One service-layer test runs the
  background `tick` against a concurrent IPC request: the request is answered between files,
  and the deferred files are mined on the next tick.
- One behavior fix rides along (the PII models load outside the engine lock; strategy §0): a
  request no longer times out while the first file after start is mined.
- Engine start-up did not grow. Spawn to first answered `admin.ping` has a median of 400 ms after
  and 453 ms before (`de0545c`), against the 1.5 s target (v1 G1).
  `tests/perf/test_engine_startup.py` (opt-in) asserts the target.
- The service layer costs nothing measurable on the hot path. Recall at 100,000 turns has a p95 of
  340 ms called directly, 340 ms through `Engine`, and 344 ms over IPC, under the 400 ms target.
  `tests/perf/test_recall_engine.py` (opt-in, `KOKU_PERF=1`) asserts that on each path.
