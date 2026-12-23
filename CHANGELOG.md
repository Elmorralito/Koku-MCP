# Changelog

All notable changes to **Koku** (`koku-mcp`) are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-23

### Added
- Initial standalone `koku-mcp` baseline (`src/koku/`, `koku` CLI, `koku-shim` MCP bridge, `launcher/koku-mcp.mjs`).
- Canonical brand constants in `src/koku/brand.py` and **AC-2 (`Obsidian Amber Prism`)** SVG assets under `docs/brand/`.
- Cross-platform login service support (`launchd` on macOS, `systemd --user` on Linux, Task Scheduler on Windows) with unit tests.
- Python 3.14 support (`requires-python = ">=3.11.5,<3.15"`), PyPI-only lockfile, and `main`-only GitHub Actions CI matrix (Ubuntu, macOS, Windows) with tag-only `python-semantic-release`.
- Local encrypted Second Brain, recall engine, teaching loop, graph explorer, and policy/redaction guardrails.
