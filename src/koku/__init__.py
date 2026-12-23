"""Koku: an environment's business context, on the record.

Design source of truth: ``docs/v1/`` (start at ``docs/INDEX.md``). Module boundaries follow
``docs/v1/25-repository-layout-and-standards.md``; naming follows ADR-011.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("koku")
except PackageNotFoundError:  # pragma: no cover - source checkout without install
    __version__ = "0.0.0+unknown"

__all__ = ["__version__"]
