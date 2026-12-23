# Contributing to koku

The design package under `docs/v2/` (with `docs/archive/v1/` wherever v2 does not say otherwise) is the source of truth (start at `docs/INDEX.md`). If code
must deviate from it, write an ADR; do not diverge silently.

## Setup

```bash
poetry install                   # Python 3.12 (see .python-version) in ./.venv, all dev tools
poetry run pre-commit install    # ruff, mypy, and the file checks on each commit
poetry run pytest                # offline; needs DuckDB fts installed first (poetry run koku doctor)
poetry run ruff check . && poetry run ruff format --check .
poetry run mypy                  # --strict on src/koku
```

Poetry (2.2 or later) keeps the environment in `.venv` inside the checkout (`poetry.toml`; the
folder is gitignored) and resolves every package through PyPI, the primary
`[[tool.poetry.source]]` in `pyproject.toml`. `poetry install` and `poetry lock` need your
PyPI credentials: a `machine pypi.org` entry in `~/.netrc`,
`poetry config pypi-token.pypi <user>` (the token goes to the keychain), or
`POETRY_HTTP_BASIC_PYPI_USERNAME` and `PYPI_PASSWORD` in the
environment. Never put them in a repository file. If `poetry lock` hangs before
it resolves anything, the macOS Keychain lookup is waiting: run it as
`POETRY_KEYRING_ENABLED=false poetry lock` (credentials then come from `~/.netrc`).
The `mining` and `docling` extras (torch) install only on Apple Silicon Macs (ADR-067).
`poetry sync --all-extras` installs them. transformers imports `lzma`, so a pyenv Python must
be built after `brew install xz` (check with `python -c "import lzma"`). GitHub Actions uses PyPI
context; GitHub Actions uses the org secrets `PYPI_USERNAME` and `PYPI_TOKEN`
(the Actions `PYPI_TOKEN` dates from 2023 and PyPI rejects it). Runs started by
Dependabot see only the Dependabot secret store, so `ci.yml` and `supply-chain-check.yml` switch
to the org's Dependabot `PYPI_TOKEN` with the `dependabot` user for those runs.

## Branches and releases

Branch off `dev` and open your PR against `dev`. `main` changes only through the `dev` → `main`
promotion (a merge commit) or a hotfix. Dev pre-releases (`vX.Y.Z-dev.N`) are cut on demand from
`dev`, and releases (`vX.Y.Z`) are tagged on `main`. See `RELEASING.md` and ADR-070.

## Standards (from `docs/archive/v1/25-repository-layout-and-standards.md`)

- Python 3.12 (3.11-3.13 supported). `ruff` for lint and format, `mypy --strict` on the engine
  core, type hints everywhere.
- The npx launcher (`launcher/koku-mcp.mjs`, ADR-021) is the only JavaScript: Node 18 or
  later, no dependencies, no build step, and no shell between it and the programs it runs.
  `tests/v1/test_surface.py` runs it against fake `uv`, `claude` and `koku`
  binaries and skips where Node is missing. Keep `package.json`'s version equal to
  `pyproject.toml`'s: change both with `.github/scripts/release_version.py set`, and CI checks it.
- **Module boundaries.** `src/koku/shim/` imports nothing heavy: never `koku.mining` and never
  an ML library. Enforced by ruff `banned-api` and `tests/test_engine.py`.
  Model clients (the Claude Code and Cursor CLIs, sentence-transformers, Docling, spaCy, torch)
  live only under `mining/`.
- Every public function that touches user content documents its sensitivity handling in its
  docstring (what it receives, what it logs, where it writes).
- **New core fields require an ADR and a failing stress case.** Extension groups (ADR-010) are
  enabled per domain, not added to the core.
- ADR numbering continues from ADR-063 in `docs/v2/decisions/` (v1 ADRs stay in `docs/archive/v1/02-decisions/`).
- Conventional commits (`feat(storage): …`, `fix(shim): …`, `docs: …`, `chore: …`, `test: …`).
- One `CHANGELOG.md` entry per PR.

## Invariants the tests guard

- No statement without evidence (`Statement.__post_init__`, `EnvironmentFile.insert_statement`,
  property-tested).
- No model call on the retrieval path.
- Nothing listens on the network; local models are reached on localhost only.
- Statement and query text never appear in logs, exceptions or `repr`.
- Sealed files are never attached without explicit scope.
- Packs are byte-stable for the same input (ordering, no timestamps).
- `similar_to` edges never exist.

## Test layers (`docs/archive/v1/22-testing-strategy.md`)

| Where | What | Runs |
|---|---|---|
| `tests/test_sources.py` | reading Claude Code and Cursor history, boundary, read-only | every commit |
| `tests/test_redaction.py` | secrets and personal data removed before storage | every commit |
| `tests/test_memory.py` | episodes, links, recall, sufficiency, forgetting, decay | every commit |
| `tests/test_pointers.py` | T0 rules, the CLI model tier, trust | every commit |
| `tests/test_engine.py` | engine, IPC, MCP tools, CLI, import boundaries | every commit |
| `tests/test_eval.py` | the live eval harness | every commit |
| `tests/security/` | leak paths end to end (`security` marker) | every commit |
| `tests/v1/` | v1 storage and keys, statement engine, shim/plugin/launcher | every commit |
| `tests/perf/` | `perf`, opt-in: `KOKU_PERF=1 poetry run pytest tests/perf -s` (recall at 100k turns) | on demand |

Add a test to the file of the feature it guards; prefer one test with a table of cases over
many near-identical tests.

CI has no network. Anything needing a model or a remote API uses recorded fixtures with the
model digest in the fixture name. A failing determinism test blocks merge. Coverage target:
85 % on the engine core, 100 % on checks and formulas.

## Version pins

Pins follow "supported today and >= 14 days old". DuckDB is pinned to `2.0.*`
(2.0.0 passed the 14-day rule on 2026-11-04; ADR-014 amendment). The next patch, 2.0.1 due
2026-11-18, is taken once it is 14 days old.
