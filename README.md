<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/koku-lockup-prealpha-dark.svg">
    <img src="docs/brand/koku-lockup-prealpha.svg" alt="koku — que koku" width="420">
  </picture>
</p>

# koku-mcp

[![Maintainer](https://img.shields.io/badge/Maintainer-team--data--products--pm--and--qs-orange)](https://github.com/Elmorralito/koku-mcp

Koku puts your environment’s business context on the record. It mines rules, decisions and definitions from docs, tickets and threads, anchors every statement to hash-checkable evidence, and serves verified, trust-scored context to AI agents over MCP, saying plainly what is on record and what isn’t. Local, encrypted, yours. Que koku.

## Status

Pre-alpha. koku is now a **local second brain** (design v2, `docs/v2/`; the v1 design is
archived in `docs/archive/v1/`). It builds on the v1 engine: the encrypted per-environment store,
the deterministic (T0) miners, the `define`/`why`/`modify`/`compare`/`assess` plans, session
memory, the Me node, remote resolvers, preserve mode and record-and-replay. The review queue,
model-based prose mining and the Phase 0 eval harness have been removed (ADR-065). v2 adds:

- opt-in ingestion of your own **Claude Code** transcripts and **Cursor** chat/agent history,
  read-only, incremental, fenced to the environment's folder and **redacted before storage**;
- episodes linked across applications through the files they touched;
- background **pointers** (decisions and why, preferences, recurring corrections, open threads,
  who decided) from deterministic rules; a model pass through your own Claude Code, Cursor or
  Copilot CLI runs only when you ask for it (`--remote`) and is gated by sensitivity labels. koku
  never connects to any other model or agent (ADR-066, `AGENTS.md`);
- model-free, token-budgeted **recall** over int8 vectors (hashing encoder, or BGE-M3 when
  installed) fused with keyword search, through the MCP tools `ctx_recall` and `ctx_pointers`.
  If none of the top vector results also rank near the top in keyword search, recall answers
  `INSUFFICIENT`;
- `koku eval --live`, a local-only recall evaluation on your own sessions (ADR-062).

The owner has accepted ADR-064 to ADR-067: models only through the three CLIs, the removals
above, and Poetry. ADR-055 to ADR-063 are still marked "Proposed — assumed in owner's absence"
(`docs/v2/decisions/`). Recall still struggles with reworded questions, and the spike legacy-item
weighs whether to take koku further. Start at `docs/v2/00-status-review.md` for what is built,
what has been measured and what is still open.

## Install

Needs macOS or Linux, [uv](https://docs.astral.sh/uv/) and Node 18 or later. Run it from the
project koku should serve:

```bash
npx github:Elmorralito/koku-mcp install   # from GitHub; the package is not on a registry yet
npx /path/to/koku-mcp install         # from a checkout: installs that working tree, editable
koku engine                           # then start the engine and leave it running
```

`install` installs koku with `uv tool install` at the versions in `poetry.lock`, installs
DuckDB's `fts` extension (`koku doctor`), runs `koku setup` for the project (the git top
level by default), and registers the MCP server with Claude Code and Cursor when they are
installed. The read-only tools `ctx_search`, `ctx_context_for`, `ctx_get`, `ctx_recall` and
`ctx_pointers` run without a prompt; `ctx_record` always asks.

| `--scope` | Writes | For |
|---|---|---|
| `local` (default) | Claude Code's local scope and `.claude/settings.local.json`; `.cursor/mcp.json`. Files in the project are kept out of git | you, in this project |
| `project` | `.mcp.json`, `.claude/settings.json`, `.cursor/mcp.json` and `.cursor/cli.json`, to commit | everyone who clones it |
| `user` | `~/.claude.json`, `~/.claude/settings.json` and `~/.cursor/mcp.json` | you, in every project |

`--dry-run` prints every change without making it, and `--host claude|cursor|all|none` picks
the hosts. `--service` starts the engine at login (`koku service install`), so you don't
keep `koku engine` open in a terminal. With `--scope user`, one registration serves every
project; each project still needs `koku setup`. `uninstall` takes the same options and
removes only koku's entries; the encrypted data stays in
`~/Library/Application Support/koku` (macOS) or `~/.local/share/koku`. Details:
`docs/archive/v1/02-decisions/ADR-021-npx-launcher.md` and `ADR-023-login-service-and-user-scope.md`.

## Usage

With koku installed, run these without `poetry run`; in a checkout, keep it.

```bash
poetry run koku engine                      # foreground; owns the socket, watches and mines
poetry run koku setup ~/work/finance-docs --domain finance
poetry run koku status --root ~/work/finance-docs
poetry run koku query why --text "second approver" --root ~/work/finance-docs
poetry run koku mine --root ~/work/finance-docs   # sync now instead of waiting for idle
poetry run koku purge --env env-1234abcd --yes    # delete one environment and its key
poetry run koku recovery-key                      # issue the recovery key; it is shown once
poetry run koku rotate-keys --master              # new keychain master; --env <id> for one file
```

Second brain (docs/v2/05-contracts.md §3). Nothing is read until you opt a source in, and only
sessions whose folder is inside the environment's root are read:

```bash
poetry run koku sources enable claude-code --root ~/work/ledgerly   # and/or: cursor
poetry run koku ingest --root ~/work/ledgerly        # read now (the engine also does it at idle)
poetry run koku recall "what did I decide about the package manager and why?" --since 60d
poetry run koku pointers list --kind preference      # --history adds superseded and decayed ones
poetry run koku memory status | verify | forget TU-…  # counts; re-check hashes; forget a node
poetry run koku sources disable cursor --forget      # stop reading and delete what was read
poetry run koku eval --live --sessions 40            # local-only recall eval on your sessions
```

`.koku/config.yaml` may tune memory (`memory.encoder`, `memory.pointers.tier|model|budget_run|
budget_day`, `memory.episodes.idle_gap_minutes`); it can never opt a source in.

In a git repository, koku mines only the files git does not ignore. A moved repository keeps
its environment: run `koku setup` in the new location (`--env <id>` names the environment
when koku cannot tell).

Keys come from the OS keychain; set `KOKU_MASTER_KEY` (64 hex characters) to use a fixed key
instead. Keep the recovery key in a password manager: if the keychain entry is lost,
`koku recover` reads it and restores access (ADR-025). `KOKU_DATA_DIR` and `KOKU_SOCKET` override the default locations. The MCP shim
(`koku-shim`, stdio) connects to the same socket and serves the environment registered for
`KOKU_ROOT`, else Claude Code's `CLAUDE_PROJECT_DIR`, else its working directory.

## Development

```bash
poetry install                # .venv inside the checkout (poetry.toml); runtime and dev tools
poetry run pre-commit install
poetry run pytest
poetry run ruff check . && poetry run ruff format --check . && poetry run mypy
```

Development uses [Poetry](https://python-poetry.org/) 2.2 or later. It resolves packages through
PyPI, so `poetry install` and `poetry lock` need your PyPI credentials.
See `CONTRIBUTING.md` for where they go, and for standards and module boundaries.
