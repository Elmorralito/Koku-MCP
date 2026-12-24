# Intelligent Workspace, Hive Mind & Orchestration Architecture (M1–M4)

This document describes the implemented M1–M4 architecture of **koku-mcp**: 3-tier encrypted
vault federation, policy-enveloped provider contracts, multi-agent authorization and transports,
project logistics orchestration, 3-tier external connectors, Teaching Loop v2, and the local
Intelligent Workspace Flight Deck UI.

All invariants from `AGENTS.md` (`ADR-073`, superseding `ADR-066`) and
`src/koku/security/policy.py` (`ADR-072`) remain strictly enforced.

---

## 1. System & 3-Tier Vault Federation

Each vault (`brain`, `workspace`, `project`) is an independently encrypted DuckDB file (Schema v6)
registered in `registry.duckdb`. Cross-vault retrieval uses **Python-side federated fan-out**
(`services/recall.py` + `memory/federated.py`) under per-vault locks (`rt.vault_lock(vid)`)—never
same-process cross-connection DuckDB `ATTACH`—guaranteeing strict project isolation and zero
handle lock conflicts.

```mermaid
flowchart LR
    subgraph Agents["Connected Local Agents"]
        CC["Claude Code (stdio)"]
        CUR["Cursor (stdio)"]
        GEM["Gemini CLI (HTTP)"]
        AGY["Antigravity (HTTP)"]
        COP["Copilot (HTTP)"]
    end

    subgraph Transport["Local-Only Transports"]
        SHIM["koku-shim (Stdio / Consolidated 7-Tool MCP)"]
        HTTP["LoopbackMCPServer (127.0.0.1/mcp)"]
        DECK["FlightDeckServer (127.0.0.1 UI + API)"]
        IPC["EngineServer (AF_UNIX / ipc.json)"]
    end

    subgraph Core["Single-Writer Engine"]
        AUTHZ["AuthzService"]
        MEMB["ProviderMembrane"]
        REC["RecallService + Local ONNX/Reranker"]
        ORCH["OrchestrationService"]
        SYNC["ConnectorSyncService"]
        KNOW["KnowledgeService (Teaching v2)"]
        SCH["SchedulerService"]
    end

    subgraph Storage["Encrypted Storage (OS Keychain / fs_acl)"]
        REG["registry.duckdb"]
        BRAIN["brain.duckdb (Global)"]
        WS["workspace.duckdb (Shared)"]
        PRJA["project-a.duckdb"]
        PRJB["project-b.duckdb"]
    end

    CC & CUR --> SHIM --> IPC
    GEM & AGY & COP --> HTTP --> AUTHZ
    DECK --> AUTHZ
    IPC --> Core
    AUTHZ --> MEMB & REC & ORCH & SYNC & KNOW
    REC --> BRAIN & WS & PRJA & PRJB
    ORCH --> PRJA & PRJB & REG
    SYNC --> MEMB
    SYNC --> PRJA & PRJB
    KNOW --> BRAIN & PRJA & PRJB
    SCH --> ORCH
    AUTHZ & REC --> REG
```

### Concurrency & Lock Ordering

To prevent DuckDB `ResourceInUseException` and mid-query handle eviction across concurrent vaults:

1. Outer locks: `rt.lock` (legacy `@locked` RPCs), `rt.registry_lock`, or `rt.vault_lock(vault_id)`.
2. Handle cache lock: `EnvironmentHandles._open_lock` with active `_in_use` reference counts—LRU
   eviction only closes handles with `_in_use == 0`.
3. Leaf lock: `Registry.lock` (reentrant `threading.RLock`) guarding every SQL call on
   `registry.duckdb`. Because `Registry.lock` never acquires any outer lock, deadlock is impossible.
4. Heavy CPU work (ONNX embedding in `vector/index.py`, FlashRank reranking in `services/recall.py`,
   and redaction) executes strictly **outside** vault locks.

---

## 2. Acyclic Service DAG (AST-Enforced)

`tests/test_services.py` AST-verifies every import inside `src/koku/services/` and enforces that
transport layers (`cli/`, `shim/`) never import domain packages (`storage/`, `memory/`, `mining/`).

```mermaid
flowchart LR
    subgraph Infra["Infrastructure (No Service Dependencies)"]
        RT["runtime / handles / base / events / encoders / policy / signals"]
    end

    subgraph Leaf["Leaf Services"]
        ENV["environment"]
        KEYS["keys"]
        REM["remote"]
        SES["session"]
        ING["ingest"]
        PTR["pointer"]
        AUTHZ["authz"]
        PLUG["plugins"]
    end

    subgraph Domain["Composed Services"]
        ME["me"]
        KNOW["knowledge"]
        REC["recall"]
        GR["graph"]
        MEMB["membrane"]
        ORCH["orchestration"]
        SYNC["connector_sync"]
        SCH["scheduler"]
    end

    ME --> ENV
    KNOW --> SES
    REC --> ME
    GR --> ME
    MEMB --> AUTHZ & PLUG
    ORCH --> AUTHZ
    SYNC --> AUTHZ & PLUG & MEMB & ORCH
    SCH --> ING & ORCH
```

---

## 3. Interactive Multi-Agent Authorization & Grant Sharing

Agent bearer tokens are minted per host (`koku sync-hosts` or `AuthzService.register_agent`) and
stored only as **SHA-256 digests** in `authz_agents`. Raw tokens live strictly in user-local
configs written atomically with `0o600` permissions (`engine/hosts.py` + `security/fs_acl.py`).

```mermaid
sequenceDiagram
    autonumber
    participant A1 as Agent A (Claude Code)
    participant AuthZ as AuthzService / ProviderMembrane
    participant UI as Flight Deck (/inbox)
    participant User as Developer
    participant A2 as Agent B (Cursor)

    A1->>AuthZ: Invoke connector / propose_plan (vault_id)
    AuthZ->>AuthZ: Check workspace_allows_vault + authz_grants(agent OR trust_group)
    alt Active grant exists
        AuthZ-->>A1: Execute inside Locality x Sensitivity + Redactor envelope
    else No matching grant
        AuthZ->>AuthZ: Insert APR-... into authz_pending_approvals + emit authz.requested
        AuthZ-->>A1: {status: "approval_required", approval_id: "APR-..."}
        UI->>User: Display live pending approval in /inbox
        User->>UI: Click "Approve & Share with Local Hive"
        UI->>AuthZ: POST /api/authz/resolve (X-Hive-Token, share_with_hive=true)
        AuthZ->>AuthZ: Persist trust_group='trusted_local' grant + emit authz.resolved
        A2->>AuthZ: Invoke same connector in same workspace
        AuthZ-->>A2: Authorized immediately via shared trust_group grant
    end
```

### Security Invariants (`strict` Profile)

- **Single Policy Decision Point (ADR-072):** `security/policy.py:plugin_locality` owns the full
  fail-closed `Locality x Sensitivity` matrix (`SEALED` denied for all synthesis/connectors;
  `CONFIDENTIAL`/`PERSONAL` hard-denied on `REMOTE_NETWORK` with `CTX-SEC-061`; `PUBLIC`/`INTERNAL`
  remote requires explicit approval).
- **R2-04 Shell-Escape Guard:** `authz.require_interactive_tty` refuses privileged CLI writes when
  `stdin` is non-interactive unless accompanied by a valid constant-time one-time loopback UI token.
- **SSRF & Argument-Injection Hardening:**
  - `connectors/mcp_bridge.py` parses HTTP endpoints with `urlparse` (blocking host-prefix spoofing
    like `http://127.0.0.1.evil.com`), rejects userinfo, and blocks all HTTP redirects via
    `_NoRedirectHandler` (closing `fp` before raising `CTX-CONN-URL`).
  - `connectors/cli_adapters.py` enforces strict binary/subcommand allowlists (`READONLY_ALLOWLIST`)
    and validates `owner/repo` and numeric issue/PR IDs against leading-dash flag injection.
  - `engine/hosts.py` validates loopback-only `http_url` (`CTX-HTTP-LOOPBACK`), refuses to silently
    overwrite corrupt JSON (`CTX-HOST-CFG`), and writes atomically via `0o600` scratch files.
- **Loopback Flight Deck (`cli/ui_server.py`):** Binds strictly to `127.0.0.1`, enforces exact
  `Host` and `Origin` allowlists, returns `403` on `OPTIONS`, requires single-use `#t=` launch key
  exchange at `POST /api/session` for `X-Hive-Token`, sets strict `Content-Security-Policy` and
  `Cache-Control: no-store`, and renders exclusively via `textContent` (zero `innerHTML`, `< 4 KB`
  gzipped JS).

---

## 4. 3-Tier External Connectors & Field-Level Source of Truth

```mermaid
flowchart TD
    T1["Tier 1: McpBridgeConnector (stdio / HTTP MCP)"]
    T2["Tier 2: Host Agent Snapshot (sync_ingest MCP Tool)"]
    T3["Tier 3: Read-Only CLI Adapters (gh / glab)"]

    T1 & T3 --> MEMB["ProviderMembrane (AuthZ + Locality x Sensitivity + Redactor)"]
    MEMB --> SYNC["ConnectorSyncService.sync_ingest"]
    T2 --> SYNC

    SYNC --> RED["PolicyService.redactor() on title & body"]
    RED --> HASH["Compute SHA-256 content_hash + lookup external_uid"]
    HASH -->|"Unchanged hash & URI"| SKIP["Echo Suppressed (skipped_echo += 1)"]
    HASH -->|"New or changed"| RECON["Upsert orch_external_refs + Reconcile orch_work_items"]
    RECON --> SOT["Field-Level SoT: Remote owns title/status/URI; Local retains stage_id, priority, orch_steps"]
```

---

## 5. Schema v6 Control Plane & Vault Data Model

```mermaid
erDiagram
    registry_vaults ||--o{ registry_project_roots : "maps roots"
    authz_agents }o--o{ authz_grants : "subject / trust_group"
    authz_agents ||--o{ authz_pending_approvals : "requests"
    registry_vaults ||--o{ metrics_token_economy : "counts-only ROI"

    orch_projects ||--o{ orch_stages : "contains"
    orch_stages ||--o{ orch_work_items : "contains"
    orch_work_items ||--o{ orch_steps : "decomposes into"
    orch_steps ||--o{ orch_step_edges : "depends_on / blocks"
    orch_steps ||--o| orch_leases : "exclusive TTL lease"
    orch_steps ||--o{ orch_handoffs : "redacted handoffs"
    orch_external_refs ||--o| orch_work_items : "reconciles by external_uid"

    mem_pointers ||--o{ mem_cross_refs : "overrides / promoted_to"
    mem_context_cards }o--o{ mem_pointers : "summarizes URNs"
```

---

## 6. Consolidated 7-Tool MCP Contract & CLI Entrypoints

### Consolidated MCP Surface (`src/koku/shim/consolidated.py`)

| Tool / Resource / Prompt | Mode | Purpose |
| :--- | :--- | :--- |
| `brain_recall` | Read | 3-tier federated recall (L0 350-token default, adaptive cutoff, session dedup) |
| `brain_context` | Read | File/concept rules, decisions, conflicts, and active advisory file leases |
| `brain_get` | Read | Full detail, evidence turns, or override lineage for one URN/ID |
| `brain_write` | Write | Draft a fact/session note, propose a teaching edit, or promote a node |
| `orch_board` | Read | Topological ready frontier, blockers, active leases, or stage rollup |
| `orch_act` | Write | Claim, update, release a step, or propose a new project plan draft |
| `sync_ingest` | Write | Tier-2 redacted external snapshot ingestion reconciled by `external_uid` |
| `hive://project/map` | Resource | Byte-stable project stage and concept map |
| `hive://evidence/{urn}` | Resource | Redacted evidence payload for one URN |
| `teach`, `sync_external` | Prompts | Guided human-approved teaching and host-connector synchronization |

Total schema prompt overhead stays within the `<= 1,100`-token budget (verified offline in
`tests/test_m3_orchestration_and_connectors.py`).

### CLI Subcommands (`src/koku/cli/hive.py`)

- `koku learn <summary> [--detail ...] [--vault brain] [--kind ...] [--sensitivity ...]`
- `koku sync-hosts [--hosts ...] [--http-url http://127.0.0.1:41900/mcp] [--check] [--uninstall]`
- `koku deck [--port 0] [--no-browser] [--once]`
