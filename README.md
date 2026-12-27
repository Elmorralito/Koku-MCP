<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/koku-lockup-dark.svg">
    <img src="docs/brand/koku-lockup.svg" alt="Koku — Carved in local obsidian. Shared across every agent." width="260">
  </picture>
</p>

# Koku (`koku-mcp`)

> **Carved in local obsidian. Shared across every agent.**

Koku is a standalone, encrypted, local-first **Second Brain** and **Multi-Agent Project Logistics Orchestrator** exposed over MCP. It serves distilled knowledge, context cards, and project orchestration state across Claude Code, Cursor, Gemini CLI, Antigravity, and GitHub Copilot—cutting token overhead while keeping your data local and encrypted.

## Status

Pre-alpha (`v0.1.0`). **Milestones M0–M4 completed:**
- **M0:** Clean `koku` rebrand, **AC-2 (`Obsidian Amber Prism`)** brand system (`docs/brand/`), Python 3.14 support, PyPI-only lockfile, Windows/macOS/Linux login services, and `main`-only GitHub Actions CI.
- **M1:** Control-plane `registry.duckdb` extensions, Schema v6 migration (drops vestigial v1 tables, adds `orch_*` DAG tables, `mem_context_cards`, and `mem_cross_refs`), per-vault locks, Python-side 3-tier federated recall (`project > workspace > global`) with adaptive cutoff and session delta dedup, and optional cross-platform ONNX backends (`fastembed` / `flashrank`).
- **M2:** Policy-enveloped plugin architecture (`ADR-073`, `services/membrane.py`, `services/plugins.py`), interactive multi-agent AuthZ & R2-04 guards (`services/authz.py`), 5-host × 3-OS ingestion & `koku sync-hosts`, Windows loopback IPC (`ipc.json`), and local Streamable HTTP MCP transport (`127.0.0.1/mcp`).
- **M3:** `OrchestrationService` DAG frontier/TTL leases/handoffs, consolidated 7-tool MCP contract (`shim/consolidated.py`), and 3-tier external connectors (MCP bridge, `sync_ingest` host snapshots, read-only `gh`/`glab` CLI adapters) with field-level source of truth.
- **M4:** Teaching Loop v2 (`koku learn`), `koku deck` Flight Deck loopback UI (`cli/ui_server.py` + `ui_dist/`), and end-to-end architecture doc (`docs/v2/12-intelligent-workspace-architecture.md`).

## Architecture

<p align="center">
  <img src="docs/brand/koku-architecture.svg" alt="Koku Full System Architecture" width="100%">
</p>

> For flow-highlighting (**Token-Economy Recall**, **Hive Mind & AuthZ**, **Project Orchestration**, **Session Ingest & Teach**) and a clickable node inspector, open [docs/architecture.html](docs/architecture.html) locally in any browser.

## Install

Requires **Python 3.12–3.14**, [Poetry](https://python-poetry.org/) or [uv](https://docs.astral.sh/uv/), and **Node 18+**. Runs on **Linux, macOS, and Windows**.

```bash
# Development environment
poetry install
poetry run koku doctor

# Or install via npx launcher
npx github:Elmorralito/Koku-MCP install
```

## Development Checks

```bash
poetry run ruff check .
poetry run mypy
poetry run pytest -q -m "not perf"
```

## License

[Apache-2.0](LICENSE)
