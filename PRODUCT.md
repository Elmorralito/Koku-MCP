# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

Visual surfaces run strictly on local loopback (`127.0.0.1`): the **Intelligent Workspace Flight Deck** (`koku deck`: Workspace Cockpit, Project Orchestration Board, Unified Graph Explorer, Inbox/Approvals & Quick-Teach, Connections & Token Economy ROI) alongside the legacy teaching/explorer pages (`koku teach --ui`, `koku explore`). They are a lightweight flight deck and review aid—never a code editor, chat app, or document wiki. The primary runtime is the `koku` daemon, CLI, and MCP surface.

## Users

Engineers working across one or more repositories with **Claude Code, Cursor, Gemini CLI, Antigravity, and GitHub Copilot** who want a shared, local, encrypted second brain and project logistics orchestrator across all their local agents without re-feeding entire repositories or repeating instructions.

## Product Purpose

koku puts a developer's and team's workspace context and project execution plan on the record:

- **3-Tier Second Brain (`brain` → `workspace` → `project`):** Mines rules, decisions, preferences, and Context Cards, anchors every statement to hash-checkable evidence, and serves compact, token-budgeted, session-deduplicated recall over MCP while stating plainly what is on record and what is not.
- **Project Logistics Orchestration:** Tracks multi-stage work items, diamond and same-workspace cross-project step dependencies, exclusive TTL step leases with advisory file warnings, and redacted agent handoffs.
- **Cross-Agent Hive Mind:** Shares approved capabilities, workspace profiles, and 3-tier external issue/PR/ticket snapshots across all local agents connected over stdio or loopback Streamable HTTP.

## Positioning

Local, encrypted, cross-platform (Linux, macOS, Windows), and yours. Every statement points back to its evidence, every memory or plan mutation waits for explicit human approval, and token efficiency is measured locally with counts-only telemetry.

## Operating Context

- Installed via `npx github:Elmorralito/koku-mcp install` or configured across all 5 hosts with `koku sync-hosts` (Linux, macOS, Windows; Python 3.11.5–3.14).
- `koku engine` runs as a single-writer local daemon over `AF_UNIX` (POSIX) or authenticated `127.0.0.1` `ipc.json` (Windows), or as a login service (`koku service install` via `systemd`, `launchd`, or Windows Task Scheduler).
- Loopback Streamable HTTP (`127.0.0.1:<port>/mcp`) serves HTTP-capable MCP hosts with per-agent SHA-256-hashed bearer tokens.
- `koku deck` opens the hardened local Flight Deck UI via a single-use `#t=` launch URL.

## Capabilities and Constraints

- Session ingestion is opt-in, read-only, incremental, boundary-fenced, and redacted before storage.
- Core `koku-mcp` carries zero model SDK dependencies and makes zero direct HTTP model API calls. Built-in CLI calls run only through the user's own `claude`, `cursor-agent`, `copilot`, or `gemini` CLI on explicit `--remote` runs gated by sensitivity labels, and optional external synthesis plugins execute strictly through `ProviderMembrane` (see `AGENTS.md`, `ADR-073`).
- Retrieval and workspace sensing stay model-free and local (optional offline ONNX embeddings/reranking with deterministic hash fallback).
- External connectors pass through `ProviderMembrane` (`Locality x Sensitivity`, outbound/inbound redaction, SSRF/redirect and read-only argv guards).

## Evidence on Hand

- Design package in `docs/v2/` (starting at `docs/v2/12-intelligent-workspace-architecture.md` and `docs/INDEX.md`) and decision records in `docs/v2/decisions/`.
- Comprehensive offline verification suites under `tests/`.
- No customers, testimonials, case studies, press, pricing, or external benchmarks exist for this product. Future work must not invent any of them.

## Product Principles

- Isolated projects with shared workspace & global second brain: zero cross-project leakage, zero duplication via `overrides` and canonical URNs.
- Every statement names its evidence, and a missing answer is stated, never filled in.
- A person approves every memory change, capability grant, and proposed project plan.
- Models run only through the user's own CLIs, and only when explicitly requested.
- Local first: nothing leaves the machine unless the user asks for it and `security/policy.py` allows it.
