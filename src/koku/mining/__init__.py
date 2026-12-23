"""Mining: rules, T0 parsers, model clients, evaluator, checks, memo cache, fingerprints.

The only package allowed to import ML libraries or model clients (docs/v1/25). T0 covers
markdown, CSV, XLSX, JSON, TOML, YAML, templated ADRs, glossaries, instruction rules,
schemas, test names and CODEOWNERS; ``mining.fingerprint`` writes
``translation_of`` and ``rendered_from`` from number-sequence overlap. Phase 2 (ADR-014)
adds ``mining.extraction`` (the extractor contract and its deterministic checks) and
``mining.cli_provider`` (the Claude Code and Cursor CLIs, the only model clients, ADR-064).
"""

from koku.mining.errors import MiningError
from koku.mining.identity import Resolution, resolve_statements
from koku.mining.markdown import (
    RULE_VERSION,
    Heading,
    MarkdownMine,
    mine_markdown,
    persist_markdown_mine,
)

__all__ = [
    "RULE_VERSION",
    "Heading",
    "MarkdownMine",
    "MiningError",
    "Resolution",
    "mine_markdown",
    "persist_markdown_mine",
    "resolve_statements",
]
