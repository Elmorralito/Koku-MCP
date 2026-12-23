# [AI-DRAFT] legacy-item service-layer strategy

*2026-11-13. Implementation strategy for Jira legacy-item (subtask 1 of 3 under legacy-item). It is
grounded in `main` at `de0545c`. Every fact below was read from the code or measured on this
machine unless it is marked **inferred**. No source file was changed to write it. The decision
record is [ADR-068](decisions/ADR-068-service-layer.md) (Accepted 2026-11-13; decisions D1–D4 in §10).*

## 0. Implementation status (2026-11-13)

Implemented in Elmorralito/koku-mcp#4 on branch `legacy-item-…`. PRs 0–12 are one commit, and
PR 13 (storage split) is four commits on top of it. Decisions D1–D4 are made (§10); the D2
archives are follow-up PRs.

| PR | Status | Note |
|---|---|---|
| 0 Characterization tests | Done | `tests/test_engine_surface.py`, 16 tests, written and green **before** any code moved |
| 1 Runtime + EnvironmentHandles | Done | `services/runtime.py`, `services/handles.py`. The watcher and failure counts live here (see ADR-068) |
| 2 contracts | Done, changed | Standard-library dataclasses, not pydantic. Error codes kept as they are: most bad params are `CTX-QRY-002`, not `CTX-IPC-001` as §8 assumed |
| 3–9 Services | Done | One module per service under `services/`. `Engine` delegates nothing by hand: it subclasses `LocalClient` |
| 10 Event feed | Done, changed | `events.poll` is answered on a worker thread (max 8); the accept loop is serial, so a long poll there would block every request |
| 11 Policy seam | Done | `services/policy.py`, `tests/security/test_policy_matrix.py` (38 cases). The redactor has one construction point, `redact.redactor.for_home`, enforced by an AST test |
| 12 Composition root | Done | `engine/service.py` is 137 lines (was 1,561); every service is under 330 lines; the IPC table is generated |
| 13 Storage split | Done, changed | `storage/repos/{assets,statements,concepts,edges,sessions,search}.py`, plus `base.py`. `environment.py` went from 1,915 lines on `main` to 630 and keeps only the file engine. Preserved copies and the blob key went to `AssetRepo`, the query log to `SearchRepo`, extensions and scenarios to `StatementRepo`. Every caller (`services/`, 17 domain modules and two v1 test modules, call sites only) uses the repositories, so the planned deprecated forwarders were added and then removed in the same change. Schema v4 and the test suite are unchanged |
| D1–D4 | Decided 2026-11-13 | D1: keep the v1 wire names. D2: keep the Me node and the plans; archive preserve, replay and remote resolvers in follow-up PRs. D3: in-memory ring. D4: catalog confirmed as built (§10) |

**Where this differs from §3–§6, besides the rows above** (each is recorded in ADR-068):

- **No typed request models:** contracts have no per-method request or response models. Each
  method has a parser that returns a generic `Call(args, kwargs)`, and the services keep
  keyword signatures (§3 planned `req: contracts.X`).
- **Fewer service dependencies:** the service graph is smaller than the §3 sketch. There is no
  Environment → Key, Ingest → Preserve or Policy, or Scheduler → Preserve edge. The keys and
  registry keyfile sit in `EnvironmentHandles`, and there is no separate `Clock`.
- **Fewer event types:** only the summary events exist. `node.created`, `turns.ingested`,
  `vectors.embedded`, `pointer.reinforced`/`superseded` and the `emit=` hooks (§4) are left
  to legacy-item.
- **`tests/v1/` not re-homed:** its 21 tests stay in `tests/v1/`, by the old layout (§6). They run
  in the main suite.

Verification at the PR head: `poetry run pytest -m "not perf"` → **168 passed** (97 before:
16 characterization, 17 service-layer and 38 policy-matrix tests added). ruff, ruff format and
mypy `--strict` are clean. Coverage is 89.1 % with `services/` and `contracts/` in the gate. The
older perf test passes. That test calls `memory.recall` directly and asserts p95 < 2000 ms, so it says
nothing about the engine path or the 400 ms target in §9. `tests/perf/test_recall_engine.py`
(added with PR 13) closes that gap; see below.

After PR 13, at that point, the same checks gave the same result: 163 passed, ruff, ruff format
and mypy clean, coverage 88.83 %, and the perf test (`KOKU_PERF=1`) passes. Each repository was moved and
tested on its own.

Recall through the engine (2026-11-13, Apple M4, hashing encoder, 100,000 turns, 30 queries,
`tests/perf/test_recall_engine.py`). The same queries on the same file, timed three ways:

| Path | p50 | p95 |
|---|---|---|
| `memory.recall` called directly | 319 ms | 340 ms |
| `Engine.memory_recall` (service layer: lock, handles, encoder lookup, repositories) | 321 ms | 340 ms |
| `SocketClient.memory_recall` over IPC (JSON-RPC on the Unix socket) | 319 ms | 344 ms |

Every path is under the 400 ms target, and the test asserts that (p95 ≤ 400 ms on each path).
The service layer adds no measurable cost, and the socket adds about 4 ms at p95. The test also
checks that the engine and IPC paths return the same nodes. One run on one machine; the BGE-M3
encoder was not measured.

**§10 risk checks** (added after review; 164 passed at that commit):

- **Lock regressions.** `tests/test_services.py::test_background_tick_yields_to_a_concurrent_ipc_request`
  runs the background `tick` over 40 slow files while an IPC `status` call arrives. The call is
  answered between files, the tick ends without deadlock, and the next tick mines the files it
  deferred. With the yield check removed from the scheduler, the test fails (`CTX-IPC-001`, the
  client timed out).
- **Daemon start-up.** Measured from spawning `koku engine` to the first answered
  `admin.ping` (Apple M4, same interpreter, 7 runs each, versions alternated):

  | Version | Empty data dir (median) | One environment (median) |
  |---|---|---|
  | Before (`de0545c`) | 453 ms | 443 ms |
  | After (service layer and repositories) | 400 ms | 397 ms |

  Both are well under the 1.5 s target (v1 G1). `tests/perf/test_engine_startup.py`
  (opt-in, `KOKU_PERF=1`) asserts a median ≤ 1,500 ms.
- **Found while testing, not caused by the refactor; fixed in the same PR.** The first file a
  process mines took about 6.5 s, because it built the Presidio analyzer (spaCy, transformers,
  torch) in `koku.mining.pii`. That happened inside the background pass, under the engine
  lock. A request that arrived then waited past the client's 2 s timeout and got `CTX-IPC-001`.
  `de0545c` behaved the same (6.3 s).
  - **Fix (commit `1de404f`, a behavior fix):** `pii.preload()` builds the analyzer
    once, guarded by its own lock. `SchedulerService.warm` calls it after the tree walks, and
    `tick` calls it before it takes the engine lock to mine. Both calls are outside the engine
    lock and happen only when an environment exists, so an engine with none never loads the
    models.
  - **Result:** with the real models in a cold process, 21 requests arriving during the first
    tick were all answered, the slowest in 153 ms. Before the fix they waited about 6.5 s.
    Start-up is unchanged, because `warm` runs after the socket listens.
  - **Tests:** three tests in `tests/test_services.py` cover the tick, the warm-up and
    concurrent preloads. With the tick preload disabled, the tick test fails (`CTX-IPC-001`).

## 1. Summary

- **The god object is mostly plumbing, not logic.** `Engine` (`src/koku/engine/service.py:144`,
  66 methods, 888 statements) already hands its domain work to function modules: `brain`, `me`,
  `push`, `preserve`, `vault`, `session`, `remote` and `replay`. Its size comes from three
  things: shared plumbing that every method needs (one `RLock`, the open-file LRU, `_require` /
  `_with`, the dirty set and the idle clock), argument shuffling, and serving as the in-process
  `Client` (`cli/common.py:62`). So the refactor is mainly extracting that plumbing into a shared
  context, then moving methods into services with no logic change.
- **Three facts in the ticket are wrong, so the plan changes:**
  1. `storage/environment.py` holds no `mem_*` tables. v2 memory already has its own repository,
     `memory/store.py:149` (`MemoryStore`), which wraps the same `EnvironmentFile`. That class
     is the pattern the v1 split should copy.
  2. `tests/v1/` is no longer quarantined. It runs in the main suite (`pyproject.toml:207`,
     ADR-062 amendment).
  3. The suite is **97 passed, 1 skipped** (49.6 s), not "139 + 397". The IPC table has
     **42** methods, not 43.
- **Biggest risk: about 25 of `Engine`'s 66 methods have no test at all** (§2.4), including the
  hook push paths, `purge`, relocation (`_move`), every Me, preserve, remote and replay method,
  and `pointers_run`. "No behavior change" cannot be proven for them yet. **PR 0 adds
  characterization tests before any code moves.**
- **Shape of the work:** 14 PRs (§8). PR 0 adds tests only. PRs 1–2 add the infrastructure and
  contracts. PRs 3–9 extract one service each, strangler-style: `Engine` keeps one-line
  delegations. PRs 10–11 add the event feed and the policy seam. PR 12 makes `Engine` a
  composition root. PR 13 splits storage. The D2 archives are separate follow-up PRs, and D1
  ruled out a wire rename.
- **Owner decisions** (§10), made 2026-11-13: no wire rename (API v1 stays); keep the Me node;
  archive preserve, replay and remote resolvers; keep the event ring in memory.

## 2. Current-state inventory

### 2.1 Shared state inside `Engine` (this becomes the infrastructure layer)

| State | Where | Used by | Target |
|---|---|---|---|
| `_lock: RLock` + `_locked` decorator | `service.py:100`, `:167` | 45 public methods | `services/runtime.py` `Runtime.locked` (one lock per engine: single-writer invariant) |
| `_last_interactive`, `_waiting`, `interactive()`, `idle_for()`, `_interactive` | `:113`, `:1219-1237` | IPC dispatcher (`ipc.py:99`), `tick` | `Runtime` |
| `_dirty: set[str]` | `:171` | `record`, `mine_path`, `_move`, `purge`, `remote_*`, `sync`, `maintain`, `tick` | `Runtime.mark_dirty / take_dirty` |
| `_cycle_failures` | `:173` | `tick`, `status` | `SchedulerService` (status reads it) |
| `_open` LRU (`OPEN_FILES = 4`), `_Held`, `_handle`, `_with`, `_release`, `_require` | `:96`, `:128`, `:1501-1548` | almost every method | `services/handles.py` `EnvironmentHandles` |
| `_registry`, `_keyfile`, `_keys` | `:176`, `:167` | env lifecycle, keys, Me | `EnvironmentHandles` (registry), `KeyService` (keys) |
| `_watcher: Watcher` | `:166` | `_move`, `purge`, `sync`, `warm`, `_unmined` | `IngestService` |
| `_remotes: Remotes` | `:162` | `remote_*`, `close` | `RemoteService` |
| `_sources`, `_embedder`, `_encoders`, `encoder()`, `_adapters()` | `:158-161`, `:1328-1343` | memory cycle, recall, status | `IngestService` (sources), shared `Encoders` provider (recall needs it too) |
| `_blob_dir`, `_blobs` | `:999-1004` | sync, preserve, maintain | `EnvironmentHandles.blobs()` |

The lock is reentrant, so nested calls between services (`refresh → sync + maintain`,
`me_wipe → purge`, `push_for_prompt → push_context`, `tick → sync/maintain/memory_cycle`) keep
working. Every service gets the same `Runtime`.

### 2.2 `Engine` methods → target service

Coverage is the line coverage of each method body in the baseline run (§9).
**0 %** = no test runs any line of it.

| Method (line) | Callers | Target service | Coverage |
|---|---|---|---|
| `setup` (178), `register` (183), `_create` (226), `_move` (252), `_refresh_identity` (290) | CLI `setup`, IPC `admin.setup`, `me_init` | Environment | `_move` **0 %**, others 68–100 % |
| `purge` (300) | CLI `purge`, `me_wipe` | Environment | **0 %** |
| `resolve` (389), `status` (401), `environments` (1214), `release` (1310), `close` (1319) | shim, CLI, daemon | Environment | `release` **0 %** |
| `rotate_master` (320), `rotate_key` (343), `issue_recovery_key` (372) | CLI | Key | 88–100 % |
| `me_init`…`me_wipe` (533–588), `_me_record` (511), `_with_me` (514) | CLI `me`, `query` | Me (or cut, §6) | **0 %** (`_with_me` 25 %) |
| `query` (426), `_answer` (458) | shim `ctx_search` / `ctx_context_for`, CLI `query` | Recall | 77 % |
| `replay_run` (476), `replay_clear` (506) | CLI `replay` | Recall (or cut, §6) | **0 %** |
| `memory_recall` (1423), `memory_pointers` (1454) | shim `ctx_recall` / `ctx_pointers`, CLI | Recall | 100 % |
| `get_statement` (592), `memory_get` (1481) | shim `ctx_get`, resource `ctx://evidence` | Knowledge | 61 %, 100 % |
| `record` (626) | shim `ctx_record`, hooks | Knowledge (routes `scope=session` to Session) | 78 % |
| `environment_map` (877), `origins` (1006) | shim `ctx://map`, CLI `origins` | Knowledge | 75 %, `origins` **0 %** |
| `memory_forget` (1492), `memory_verify` (1497) | CLI | Knowledge | 100 % |
| `session_items` (738), `session_save` (754), `session_start` (781), `_record_session` (715) | hooks, shim | Session | 88–100 % |
| `push_context` (809), `push_for_prompt` (852) | hooks `PreToolUse`, `UserPromptSubmit` | Session | **0 %** |
| `mine_path` (907), `sync` (929), `warm` (1285), `_unmined` (1278), `_unmined_inputs` (1305) | CLI `setup` / `refresh`, daemon | Ingest (files) | `sync` 58 %, `warm` 27 % |
| `memory_sources` (1345), `memory_cycle` (1356), `memory_status` (1486) | CLI `sources` / `ingest`, `tick` | Ingest (sessions) | 82–100 % |
| `pointers_run` (1392) | CLI `pointers run` | Pointer | **0 %** |
| `preserve_list` / `now` / `restore` / `forget` (1021–1143) | CLI `preserve` | Preserve (or cut, §6) | **0 %** |
| `remote_pull` (1146), `remote_recheck` (1173) | CLI `remote` | Remote (or cut, §6) | **0 %** |
| `maintain` (1188), `refresh` (1208), `tick` (1239), `idle_for`, `interactive` | daemon, CLI `refresh` | Scheduler | 75–100 % |

### 2.3 IPC surface (`engine/ipc.py:409-451`, `API_VERSION = 1` in `engine/client.py:17`)

`Client` (`engine/client.py:20`) is a Protocol implemented twice: by `SocketClient` and by
`Engine` itself, through `cli/common.py:open_client`, which falls back to an in-process
engine. Any change to a public `Engine` signature is therefore a change to the `Client`
contract.

| v1 wire name | Engine method | Service | Proposed v2 name (not adopted, D1) | Shim may call |
|---|---|---|---|---|
| `admin.ping` | (dispatcher) | Runtime | `engine.ping` | yes (health) |
| `admin.setup` | `register` | Environment | `environment.register` | no |
| `admin.status` | `status` | Environment | `environment.status` | no |
| `admin.purge` | `purge` | Environment | `environment.purge` | no |
| `env.resolve` | `resolve` | Environment | `environment.resolve` | yes |
| `admin.rotate_master` / `admin.rotate_key` / `admin.recovery_key` | key methods | Key | `key.rotate_master` / `key.rotate` / `key.recovery` | no |
| `me.init` / `add` / `list` / `forget` / `wipe` | Me methods | Me | `me.*` (unchanged) | no (**inferred**: the shim never calls them) |
| `query.run` | `query` | Recall | `recall.query` | yes |
| `memory.recall` | `memory_recall` | Recall | `recall.memory` | yes |
| `memory.pointers` | `memory_pointers` | Recall | `recall.pointers` | yes |
| `replay.run` / `replay.clear` | replay | Recall | `recall.replay` / `recall.replay_clear` | no |
| `statement.get` | `get_statement` | Knowledge | `knowledge.statement` | yes |
| `memory.get` | `memory_get` | Knowledge | `knowledge.node` | yes |
| `statement.record` | `record` | Knowledge | `knowledge.record` | yes (asks first) |
| `env.map` | `environment_map` | Knowledge | `knowledge.map` | yes |
| `origin.list` | `origins` | Knowledge | `knowledge.origins` | no |
| `admin.forget` / `admin.memory_verify` | memory forget / verify | Knowledge | `knowledge.forget` / `knowledge.verify` | no |
| `session.items` / `save` / `start` | session methods | Session | `session.*` (unchanged) | hooks |
| `push.context` / `push.prompt` | push methods | Session | `session.push_context` / `session.push_prompt` | hooks |
| `admin.mine` / `admin.sync` | `mine_path` / `refresh` | Ingest | `ingest.mine` / `ingest.sync` | no |
| `admin.sources` / `admin.ingest` / `memory.status` | memory sources / cycle / status | Ingest | `ingest.sources` / `ingest.run` / `ingest.status` | no |
| `admin.pointers_run` | `pointers_run` | Pointer | `pointer.run` | no |
| `preserve.list` / `now` / `restore` / `forget` | preserve | Preserve | `preserve.*` (unchanged) | no |
| `remote.pull` / `remote.recheck` | remote | Remote | `remote.*` (unchanged) | no |

The contract doc (`docs/v2/05-contracts.md` §2) lists only the v2 memory methods. The v1 names
live only in code.

**Hidden coupling to the rename:** `tests/test_engine.py::test_shim_never_calls_admin_methods`
(`:290`) decides which methods are admin-only by the `"admin."` prefix in `client.py`. A rename
must first turn that into explicit metadata (`admin=True` on the contract), or the test stops
protecting anything. See §7.

### 2.4 Storage (`storage/environment.py`, 1,915 lines; schema v4 in `storage/schema.py`)

`EnvironmentFile` (`:173`) has three roles that are mixed together today:

1. **Engine of the file:** create, open and attach with encryption (`:209-280`), migrations
   (`:358`), `transaction()` (`:381`, nested blocks join the outer one), checkpoint, copy and
   relocation (`:1621-1750`), FTS maintenance (`:1768-1850`) and `execute` (`:1899`).
2. **v1 repositories:** assets (`:420-487`, `:1568-1620`), statements and evidence
   (`:487-1090`, `:1228-1330`), concepts (`:952-1012`), edges and graph expansion
   (`:1379-1567`, `:1851`), sessions (`:758-848`), preserved and blob keys (`:1094-1173`),
   query log (`:1175-1227`), scenarios (`:1258`).
3. **Search:** `fts_search` (`:1819`), `scan_texts` (`:986`), `text_groups` (`:1350`).

Callers that use `EnvironmentFile` directly: 37 modules (mining ×14, retrieval ×4, graph ×2,
engine ×7, memory ×2, security, resolvers, eval). `memory/store.py` already shows the target
shape: a repository class that takes an `EnvironmentFile` and joins its transactions.

**Vestigial tables** (no code reads or writes them):
- `extraction_cache`, `recheck_queue`, `rules` and `plans`.
- `review_queue` is only copied during relocation (`environment.py:1739`, `sql.py:55`). Its
  writer was removed by ADR-065.
- `adjacency` is only rebuilt during relocation copies (`sql.py:61`).

## 3. Target architecture

```
transports      shim/ (MCP, stdio) · cli/ (commands + hooks) · engine/ipc.py · engine/daemon.py
                        │ Client protocol: SocketClient (wire) | LocalClient (in-process)
contracts       koku/contracts/   pydantic request/response models + METHODS table
                                    (wire name, service, verb, admin flag); imports pydantic and
                                    koku.model only, so the shim can import it
services        koku/services/    Environment · Key · Me · Knowledge · Recall · Session ·
                                    Ingest · Pointer · Preserve · Remote · Scheduler ·
                                    Policy · Events
                  shared:           Runtime (lock, idle, dirty) · EnvironmentHandles (registry,
                                    LRU of open files, blobs) · Encoders · EventBus · Clock
domain          model/ · memory/ · pointers/ · retrieval/ · graph/ · redact/ · security/
                (functions over repositories; unchanged by this ticket)
infrastructure  storage/ (file engine + repositories) · sources/ · vector/ · mining/
                (model CLIs, ADR-066) · resolvers/ · engine/vault.py · engine/keys.py
composition     engine/service.py → Engine builds the services; LocalClient adapts them to Client
```

**Changes from the ticket's proposed service catalog:**

- **Me, Preserve and Remote become separate services** (from Environment and Maintenance), so
  that each keep/cut decision (§6) removes exactly one service.
- **"Maintenance" becomes Scheduler.** It owns `tick`, `warm`, `maintain` and `refresh`, and
  the failure counters.
- **Recall stays read-only.** It covers `query`, `memory_recall`, `memory_pointers` and replay.
  **Knowledge** owns node-level reads and writes (`get`, `record`, `forget`, `verify`, `map`,
  `origins`). Knowledge is the service legacy-item extends with correct, deactivate and annotate.
- **Encoders is a shared provider.** Both Ingest (embedding) and Recall (query vectors) need the
  same encoder cache (`service.py:1331`).

**Service dependencies.** This must be a DAG; an AST test checks it (§7).

```
Runtime, EnvironmentHandles, EventBus, Policy, Encoders   (infrastructure, depend on nothing above)
Environment → Key
Me → Environment
Session
Knowledge → Session            (record scope=session)
Recall → Me                    (query mixes Me facts, service.py:514)
Preserve, Remote
Ingest → Preserve, Policy      (sync copies tracked files, service.py:929; the memory cycle
                                runs T0 pointers at function level, brain.py:164, not via
                                PointerService)
Pointer → Policy               (CLI `pointers run`, optional remote tier)
Scheduler → Ingest, Preserve   (tick = sync + maintain + memory_cycle, service.py:1239)
```

**Service shape.** Plain classes with constructor injection, and no DI framework:

```python
class RecallService:
    def __init__(
        self,
        rt: Runtime,
        handles: EnvironmentHandles,
        encoders: Encoders,
        me: MeService,
        events: EventBus,
    ) -> None: ...

    @rt_locked  # Runtime-bound replacement for _locked / _interactive
    @interactive
    def memory(self, req: contracts.MemoryRecall) -> contracts.RecallPack: ...
```

Inside a service, method bodies are the current `Engine` bodies moved as they are. Each
service file stays at or under about 500 lines; Knowledge and Ingest are the ones to watch.

## 4. Event feed

- **Bus:** `services/events.py`, `EventBus`, in-process. Each event is a frozen dataclass
  `Event(seq, ts, env_id, type, ids: tuple[str, ...], counts: Mapping[str, int])`.
  **It carries no text**, only ids, kinds and counts, so the feed passes the same rules as logs
  (`06-security-and-privacy.md`).
- **Publish after commit (outbox).** Add `EnvironmentFile.on_commit(callback)` next to
  `transaction()` (`environment.py:381`). Callbacks queue up in the outermost transaction and
  run after `COMMIT`; they are dropped on `ROLLBACK`. Services publish through
  `handles.publish_after_commit(env, event)`, so subscribers never see a write that was rolled
  back. Outside a transaction, the event is published immediately.
- **Types for legacy-item:**
  - `environment.registered`, `environment.moved`, `environment.purged`, `key.rotated`
  - `node.created`, `node.forgotten`, `node.verified`
  - `turns.ingested` (counts), `episode.created`, `link.created`, `vectors.embedded` (counts)
  - `pointer.created`, `pointer.reinforced`, `pointer.superseded`
  - `statement.recorded`, `session.saved`
- **Emission points.** Services emit from return values where those already carry ids:
  `brain.cycle` returns counts, and `record` returns the id. Deep functions that do not return
  ids (`pointers/generator.py` merges, `memory/link.py`) get an optional
  `emit: Callable[[Event], None] | None = None` parameter. The default is `None`, so behavior is
  unchanged.
- **Ring buffer:** in memory, per engine, 10,000 events, with a monotonic `seq`. Persistence
  needs a new `events` table, schema v5 and a migration. Recommendation: **defer it to
  legacy-item** and decide it there (owner decision D3; decided 2026-11-13: in memory).
- **Subscription without a new listener.** Add one IPC method, `events.poll(after_seq,
  timeout_s ≤ 25, env_id?)`. It is read-only, not admin, and long-polls on the existing Unix
  socket, so the "no network listeners" invariant holds. The change is additive and is
  documented in `05-contracts.md` §2 with no version bump. The shim does not use it.

## 5. Policy seam

`services/policy.py`, `PolicyService`, is a **delegating façade with no behavior change**. It
lists every gate in one place and gives legacy-item a single seam. Enforcement stays exactly where
the ADR-066 tests expect it.

| Gate | Where it is enforced today | Seam method | Note |
|---|---|---|---|
| Remote sensitivity gate | `mining/remote_gate.py:60` `authorize_remote`; called from `mining/providers.py:56`, `mining/cli_provider.py:180/255/327`, `mining/pointer_model.py:60` | `authorize_remote(label, tier, remote_enabled)` | `allow_labels` can let `personal`, `confidential` or `sealed` through, but every caller passes `()`. Do not expose it on the seam; legacy-item decides whether to remove it. |
| Model CLI allowlist (ADR-066) | `mining/cli_provider.py:62` `require_model_cli`, `MODEL_CLIS` | `check_model_cli(binary)` | Do not move. `test_models_only_through_the_three_clis` reads it there. |
| Not-a-connector list | `resolvers/mcp_caller.py:32` `NOT_CONNECTORS`, `:59` | `check_connector(argv)` | Do not move (same test). |
| Environment boundary (ADR-057) | inside each adapter: `sources/claude_code.py:152`, `sources/cursor.py:147/180/215/556` | `admits(cwd, root)` documented; adapters keep the check | Adapters live in `sources/` and must not import services. legacy-item can pass the predicate in. |
| Redaction before storage (ADR-056) | `Redactor(...)` built in `engine/brain.py:145`, `service.py:1415`, `eval/live.py:171` | `redactor()` factory | One construction point for the home-name list. |
| Secret check on recorded text | `mining/secrets.py:14`, used by `record` (`service.py:626`) and six T0 miners | `may_store(text)` | |
| Preserve of sensitive files | `engine/preserve.py:109` (`allow_sensitive`) | `may_preserve(label, settings)` | |
| Recall visibility | `memory/recall.py:139` `_withheld`, hard filters | `recall_filter(level)` documented | Read path; no move. |

**Test added:** a gate × sensitivity-label matrix (public, internal, confidential, personal,
sealed) asserts today's outcomes through the seam. legacy-item then changes policy against a
known baseline.

**Done in legacy-item (ADR-072).**
- The rules moved into one declared policy, `security/policy.py`, and every gate now decides
  through it.
- `allow_labels` is removed.
- The boundary is a `sources.base.Boundary` predicate passed into the adapters, with
  exact-match extra folders.
- Recall, `ctx_pointers` and `ctx_get` now apply the recall rule.
- `PolicyService` keeps the façade and adds the codes-and-counts audit.
- The ADR-066 allowlists did not move.

## 6. Keep / cut recommendations (for ADR-068; each removal is its own PR after approval)

| Path | Evidence | Recommendation |
|---|---|---|
| Me node (`engine/me.py`, ADR-048), `me.*` methods, `_with_me` in `query` | Every `me_*` method at 0 % coverage; CLI only; mixed into v1 `query` answers | **Keep, as MeService.** User-level facts across environments fit the second-brain goal. Add tests in PR 0. Revisit after legacy-item (the teaching loop could replace `me add`). |
| Preserve (`engine/preserve.py`, ADR-052), 4 methods, blob store | 0 % coverage; CLI only; not in the v2 docs; carries its own sensitivity bypass (`allow_sensitive`) | **Archive** (remove the code, keep the ADR, leave the `preserved` / `blob_key` tables until a v5 migration). **D2 decided: archive.** |
| Replay (`retrieval/replay.py`, ADR-054), `query_log` | 0 % coverage; CLI only; a developer tool for v1 plan regression | **Archive.** v2 measures recall with `eval --live` (ADR-062). **D2 decided: archive.** |
| Remote resolvers (`resolvers/`, ADR-051), `remote.*` | 0 % coverage; CLI only; the largest guardrail surface (`NOT_CONNECTORS`) | **D2 decided: archive.** Remote business context is not in scope for legacy-item. The archive PR must keep ADR-066 enforcement: `NOT_CONNECTORS`, its check and `test_models_only_through_the_three_clis` move unchanged; they are not deleted (AGENTS.md). |
| `assess` / `compare` plans (`plans/*.yaml`, `retrieval/broad.py`, ADR-050) | Reachable through `ctx_search` intents, so it is MCP contract surface; 3 v1 test references | **Keep.** Removing it changes the MCP contract, which is outside this ticket. |
| Vestigial tables (`extraction_cache`, `recheck_queue`, `rules`, `plans`, `review_queue`, `adjacency`) | §2.4 | **Leave the schema unchanged.** List them in ADR-068 and drop them in the first migration that needs a version bump (likely the events table in legacy-item). Remove the `review_queue` relocation staging code (`environment.py:1694-1750`, `sql.py:55`) when the tables are dropped. |
| `tests/v1/` | Not quarantined (21 tests in the main suite) | **Re-home** into per-service test modules as each service lands (PR 3–9). Nothing to port. |

## 7. Enforcement rules

Extend `tests/test_engine.py::test_import_and_write_boundaries` (`:258`), keeping the current
clauses, and add three new tests. ruff `banned-api` cannot express package-to-package rules here,
because 37 modules legitimately import `koku.storage`, so these rules are AST tests, like the
shim rule today.

1. **Transports call services only.** Modules under `shim/`, `cli/`, `engine/ipc.py` and
   `engine/daemon.py` may import `koku.contracts`, `koku.services` (except the shim),
   `engine.client`, `engine.errors`, `engine.paths` and `engine.keys`. They may not import
   `koku.storage`, `memory`, `retrieval`, `mining`, `pointers`, `vector` or `graph`.
   - Two exceptions today: `cli/__init__.py` imports `storage.fts.doctor_lines` and `cli/` lazily
     imports `eval.live`. Move `doctor_lines` behind `EnvironmentService.doctor()` and
     `eval --live` behind an `EvalService`, or list both in the test as named, temporary
     exceptions.
2. **Contracts stay light.** `koku/contracts/` imports only pydantic, the standard library and
   `koku.model`. The shim may import it.
3. **Services form a DAG.** The service import graph matches §3, and no service imports
   another's private module.
4. **The admin marker is explicit.** `test_shim_never_calls_admin_methods` reads `admin=True`
   from `contracts.METHODS` instead of the `"admin."` string prefix. This must land before any
   wire rename.

Unchanged and still required: the shim clause, the "heavy libraries only in `mining/`" clause,
the read-only `sources/` clause, ruff TID251, and every ADR-066 check.

## 8. PR sequence

Each PR is mergeable on its own, keeps `poetry run pytest -q` green with no edits to existing
assertions (except where noted), and passes ruff and mypy.

| # | PR | Files | Why it is safe alone |
|---|---|---|---|
| 0 | **Characterization tests + ADR-068 (Proposed)** | `tests/test_engine_surface.py` (new), this doc, ADR-068 | Tests and docs only. Covers every 0 % method through the public `Engine` API, plus one parametrized test that dispatches every `_METHODS` entry through `ipc._dispatch` with valid and invalid params and pins the error codes. Snapshot tests pin the output of `push_context`, `preserve`, `replay`, `me`, `purge`, `_move` and `pointers_run` (T0, no remote). Also records the perf baseline. |
| 1 | `Runtime` + `EnvironmentHandles` | `services/runtime.py`, `services/handles.py`, `engine/service.py` | `Engine` keeps its attributes as properties that forward to the two objects; the decorators wrap `Runtime`. No signature changes. |
| 2 | `contracts/` package | `contracts/*.py`, `engine/ipc.py` | Models mirror today's `_need_*` validation exactly, with the same codes (mostly `CTX-QRY-002`; `CTX-IPC-001` for a non-string optional string). A test asserts `contracts.METHODS` names equal `ipc._METHODS` keys. |
| 3 | KeyService | `services/keys.py` | Least coupled; covered at 88–100 %. |
| 4 | EnvironmentService + MeService | `services/environment.py`, `services/me.py` | Needs PR 0 tests for `_move`, `purge` and Me. |
| 5 | SessionService | `services/session.py` | Push paths covered by PR 0. |
| 6 | PreserveService + RemoteService | `services/preserve.py`, `services/remote.py` | Kept separate so they can be cut cleanly (§6). |
| 7 | KnowledgeService | `services/knowledge.py` | `record` moves unchanged; `scope=session` calls SessionService. |
| 8 | RecallService + `Encoders` | `services/recall.py`, `services/encoders.py` | Run the perf test (P95 ≤ 400 ms). |
| 9 | IngestService + PointerService + SchedulerService | `services/ingest.py`, `services/pointer.py`, `services/scheduler.py` | `test_tick_survives_any_background_error` monkeypatches `engine.memory_cycle`. Keep that delegation, or patch the service in the same PR (a test-only change). |
| 10 | EventBus + `on_commit` + `events.poll` | `services/events.py`, `storage/environment.py`, `contracts`, `engine/ipc.py`, `client.py`, `05-contracts.md` | Additive. Tests check that events arrive after commit, never after rollback, and carry no text (a secret-leak style test). |
| 11 | PolicyService façade + gate matrix test | `services/policy.py`, `tests/security/test_policy_matrix.py` | Delegation only; ADR-066 checks untouched. |
| 12 | `Engine` becomes a composition root; generated IPC table; `LocalClient` | `engine/service.py` (target under ~300 lines), `engine/ipc.py`, `engine/client.py`, `cli/common.py`, tests | `open_client()` returns `LocalClient(engine)`. Tests that call `Engine` methods switch to services or `LocalClient` (call sites only, assertions unchanged). Extended boundary tests (§7) land here. |
| 13a/b | Storage split: `storage/repos/{assets,statements,concepts,edges,sessions,search}.py` | `storage/` + call sites, one package per PR | `EnvironmentFile` keeps forwarding methods (deprecated) until every caller has moved. Copy the `MemoryStore` pattern. |
| — | Follow-ups: D2 archives (preserve, replay, remote resolvers), one PR each. D1 decided: no wire rename | as decided | Intended surface changes, recorded in ADR-068 and `05-contracts.md`. |

Rough size (**inferred** from the line counts): PRs 0, 9, 12 and 13 are the large ones. The
rest are mostly moves of 100–400 lines.

## 9. Verification plan

Baseline on this machine (2026-11-13; Python 3.12.13, Poetry `.venv`):
- `poetry run pytest -q`: **97 passed, 1 skipped, 49.6 s.**
- Line coverage: `engine/service.py` 60 %, `engine/ipc.py` 64 %, `engine/client.py` 69 %,
  `storage/environment.py` 72 %.

Run on every PR:

```bash
poetry run ruff check . && poetry run ruff format --check .
poetry run mypy
poetry run pytest -q --cov --cov-report=term -m "not perf"
```

On PRs 1, 8, 9, 12 and 13, also run the perf tests. Target: recall P95 ≤ 400 ms at 100k turns.
`test_recall_scale.py` calls `memory.recall` directly (asserts < 2000 ms). Since PR 13,
`test_recall_engine.py` times the direct, engine and IPC paths and asserts ≤ 400 ms on each; last
measured 340 / 340 / 344 ms (§0).

```bash
env KOKU_PERF=1 poetry run pytest -q tests/perf -m perf
```

Coverage gates:
- Keep the v2 gate in `pyproject.toml`.
- Add `*/koku/services/*` to `[tool.coverage.run] include` in PR 12. The services must not
  fall below the coverage the PR 0 tests establish for the moved code.

Manual smoke test after PR 12: start the daemon (`koku engine`), connect Claude Code through
the shim, and call `ctx_recall`, `ctx_get` and `ctx_record`. Then fire each hook: SessionStart,
PreCompact, PreToolUse, UserPromptSubmit and SessionEnd.

**Smoke-test result (2026-11-13).** Run on a throwaway data directory with a test key:
- **CLI through the daemon:** `koku engine` answered `setup`, `mine`, `status`, `query define`
  and `memory status`. `recall` returned `CTX-MEM-101`, which is correct with no source opted in.
- **Over IPC:** `events.poll` returned events after commit, carrying ids and counts only. A
  ping sent during a 5 s long poll answered in under 1 ms.
- **MCP shim over stdio:** it listed the six tools and served `ctx://map`. `ctx_record` stored a
  fact and published `statement.recorded`, and it rejected credential-shaped text with
  `CTX-REC-030`. `ctx_search`, `ctx_context_for` and `ctx_pointers` answered normally. The
  test called the tools directly; it did not connect through Claude Code.
- **Hooks:** not run. They need a live Claude Code or Cursor session.

## 10. Risks and open questions

| Risk | Mitigation |
|---|---|
| Untested paths change silently | PR 0 first; no service PR before its methods are covered. |
| Lock regressions: deadlock, or background work stops yielding | One shared `RLock` in `Runtime`. Services never take another lock. `interactive()` stays on the dispatcher. A test runs `tick` against a concurrent IPC call. **Done:** see §0. |
| Single-writer invariant (ADR-060) breaks if a second `Engine` is built | Only the composition root builds services. `LocalClient` is used only when the socket does not answer (unchanged `open_client` logic). |
| Daemon start-up time grows (target 1.5 s cold start, v1 G1) | Services are built cheaply; heavy objects (encoders, adapters) stay lazy, as they are today. Measure `koku engine` start before and after PR 12. **Done:** 453 → 400 ms median (§0). |
| Shim import weight grows through `contracts/` | `contracts/` imports pydantic only; the MCP SDK already brings pydantic. Add a test that the shim's import closure has no `koku.services` or `koku.storage`. |
| Validation changes error codes | PR 0 pins the code of every method with empty and filled params; the contracts keep the v1 checks (no pydantic). |
| Storage split touches 37 modules | Forwarding methods on `EnvironmentFile`; one package per PR (13a, 13b, ...). |

**Owner decisions** (decided 2026-11-13; recorded in ADR-068):

- **D1, wire names. Decided: keep the v1 names.** The options were to keep them (recommended:
  zero risk) or to move to `<service>.<verb>` with `API_VERSION = 2` and a one-release alias
  table. `API_VERSION` stays 1. Typed per-method request models, which were to come with the
  rename, are not planned.
- **D2, keep/cut. Decided: as recommended in §6, and archive remote resolvers.** Keep the Me
  node and the `assess` / `compare` plans. Archive preserve, replay and remote resolvers, each
  in a follow-up PR.
- **D3, event ring persistence. Decided: in memory.** No `events` table, and no schema v5 for
  this.
- **D4, catalog adjustments. Decided: confirmed as built.** Me, Preserve, Remote and Scheduler
  are separate services, Recall is read-only, and Knowledge owns node writes (§3).

## 11. Acceptance-criteria trace

| Ticket item | Covered in |
|---|---|
| Scope 1: service catalog | §2.2, §3 (with adjustments D4) |
| Scope 2: composition root, simple DI | §3 (service shape), PR 12 |
| Scope 3: typed contracts, generated IPC table, `<service>.<verb>`, api_version policy | §2.3, PR 2, PR 12. D1 decided to keep the v1 names, so there is no `<service>.<verb>` rename and no typed request models |
| Scope 4: domain event feed, ring buffer | §4, PR 10, D3 |
| Scope 5: split `environment.py` by aggregate | §2.4, PR 13 (corrected: memory tables already split out) |
| Scope 6: simplify, keep/cut ADR, port or retire v1 tests | §6, ADR-068. D2 decided: archive preserve, replay and remote resolvers (follow-ups). `tests/v1` is not quarantined, and re-homing it is deferred |
| AC: no behavior change, suites green, ruff and mypy clean, P95 ≤ 400 ms | §8 (PR 0 first), §9; measured through the engine and over IPC in §0 (344 ms worst p95). One deliberate exception: the PII models now load outside the engine lock, a fix for a bug that predates this ticket (§0) |
| AC: `Engine` under ~300 lines, services under ~500 | §3, PR 12 |
| AC: import boundaries enforced; transports → services only | §7 |
| AC: ADR-066 enforcement untouched | §5 (no moves), §7 |
| AC: MCP names unchanged, or documented with a bump | §2.3, D1 (MCP tool names never change; only IPC wire names might) |
| AC: new ADR; `04-architecture.md` updated | ADR-068 (Accepted 2026-11-13); `04-architecture.md` §1 shows the service layer (PR 12) and `storage/repos/` (PR 13) |

**Gaps:** none in scope. Two ticket figures are corrected in §1. Updating `docs/INDEX.md` is
left for PR 0, because this planning change touches only this doc and ADR-068.
