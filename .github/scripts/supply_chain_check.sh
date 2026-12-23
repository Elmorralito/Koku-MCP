#!/usr/bin/env bash
# Audit the locked Poetry environment.
#
# This repository has one package and a Poetry lockfile, so the check is
# `poetry check --lock` followed by pip-audit on the installed environment.

set -euo pipefail

cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

echo "Validating the Poetry lockfile..."
poetry check --lock

echo "Installing the locked environment..."
poetry install --no-interaction

echo "Auditing installed dependencies..."
poetry run python -m pip install --quiet pip-audit
poetry run pip-audit --desc on --skip-editable

echo "Supply chain checks completed."
