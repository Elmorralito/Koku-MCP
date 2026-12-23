# [AI-DRAFT] ADR-067: Poetry manages the Python environment; the launcher keeps uv for installs

**Status:** Accepted (owner, 2026-11-12).

## Context
`uv lock` stalled for over 20 minutes on the owner's machine after the dependency removals in
ADR-064 and ADR-065. The lock covers every platform, so it reads the Linux CUDA wheels that
torch brings in through the `docling` and `mining` extras, and PyPI serves no
separate wheel metadata, so each of those multi-hundred-MB wheels is downloaded. The owner chose
Poetry for the development environment, knowing that Poetry's lock is also cross-platform.

## Decision
- Poetry 2.2 or later manages the development environment: `poetry install` builds `.venv`
  inside the checkout (`poetry.toml`, `virtualenvs.in-project = true`; `.venv/` is gitignored),
  and `poetry.lock` replaces `uv.lock`.
- `pyproject.toml` keeps the PEP 621 `[project]` table, the PEP 735 `dev` group and the hatchling
  build backend; Poetry reads all three. PyPI is the only package source
  (`[[tool.poetry.source]]`, `priority = "primary"`, which also turns PyPI off).
- CI (GitHub Actions), the supply-chain check, pre-commit's mypy hook and Dependabot
  (`pip` ecosystem, which reads `poetry.lock`) run through Poetry. Credentials come from
  `~/.netrc`, `poetry config pypi-token.pypi` or `PYPI_TOKEN`.
- The torch extras (`mining`, `docling`) are for Apple Silicon only: their requirements carry
  `sys_platform == 'darwin' and platform_machine == 'arm64'`. PyPI's torch index
  (checked 2026-11-12) has macOS arm64 wheels for every release up to 2.15.0 (macOS 14+, cp311 to
  cp314); Intel Macs stop at 2.2.2 and Linux needs the CUDA wheels. The lock therefore never
  resolves the CUDA or Intel branches. Elsewhere the extras install nothing: recall uses the
  hashing encoder and document parsing reports `CTX-MIN-044`.
- The `docling` extra also bounds `huggingface-hub<2`, which every docling 2.x needs through
  `docling-ibm-models`. Without it the resolver picks hub 2.x for sentence-transformers and then
  backtracks through every docling release.
- The npx launcher (ADR-021) still installs koku for end users with `uv tool install`; Poetry
  has no tool installer. It pins uv to the runtime (`main` group) versions it reads from
  `poetry.lock`.

## Consequences
- Poetry reads wheel metadata with HTTP range requests, so locking does not download whole
  wheels; the first lock still makes many small requests through PyPI.
- On Linux and Intel Macs, BGE-M3 embeddings and docling need a separate install; widening the
  markers brings the CUDA branch back into the lock.
- Poetry's macOS Keychain lookup can hang `poetry lock`; with credentials in `~/.netrc`, run it with
  `POETRY_KEYRING_ENABLED=false`.
- End users still need uv; contributors need Poetry.
