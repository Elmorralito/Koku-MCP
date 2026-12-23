"""T0 config miner for JSON, TOML and YAML. Each scalar leaf is one fact.

YAML is read with ``yaml.safe_load`` (no tags, no object construction); a multi-document file
yields the leaves of its first document. Sensitivity handling: values are user content.
Credential-shaped keys or values are counted and dropped. Nothing is logged.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

import yaml

from koku.mining.attribution import attribution_of
from koku.mining.errors import MiningError
from koku.mining.facts import mined_statement, prepare_asset, value_span
from koku.mining.identity import Resolution
from koku.mining.persist import persist_statements
from koku.mining.secrets import looks_like_secret
from koku.model.enums import AssetKind, Certainty, EvidenceRole, Sensitivity, StatementType
from koku.model.records import Asset, Statement
from koku.security.trust import REPORTED_TIER
from koku.storage.environment import EnvironmentFile

RULE_VERSION = "config-leaves@2"


@dataclass(frozen=True, slots=True)
class ConfigMine:
    """One config asset and the scalar facts it yielded."""

    asset: Asset
    statements: tuple[Statement, ...]
    rejected_secret_like: int


def mine_config(
    text: str,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str = "en-US",
    source_tier: float = 1.0,
    extracted_at: datetime | None = None,
) -> ConfigMine:
    """Mine a JSON, TOML or YAML document addressed by ``uri``. The suffix selects the parser."""
    suffix = PurePosixPath(uri).suffix.casefold()
    parsed = _parse(text, suffix)
    asset, when = prepare_asset(
        text,
        uri=uri,
        domain=domain,
        sensitivity=sensitivity,
        locale=locale,
        kind=AssetKind.CONFIG,
        method="config",
        rule_version=RULE_VERSION,
        extracted_at=extracted_at,
    )
    statements: list[Statement] = []
    rejected = 0
    for index, (path, value) in enumerate(_leaves(parsed, ""), start=1):
        if looks_like_secret(path) or looks_like_secret(f"{path}={value}"):
            rejected += 1
            continue
        locator: dict[str, object] = {
            "table": "config",
            "table_index": 0,
            "row": index,
            "col": path,
        }
        evidence = (
            value_span(asset=asset, role=EvidenceRole.VALUE, text=value, locator=locator),
            value_span(
                asset=asset,
                role=EvidenceRole.COLUMN_HEADER,
                text=path,
                locator={**locator, "row": 0},
            ),
        )
        reported = attribution_of(value)
        statements.append(
            mined_statement(
                asset=asset,
                type_=StatementType.FACT,
                text=f"{path}: {value}",
                evidence=evidence,
                rule_version=RULE_VERSION,
                when=when,
                source_tier=source_tier,
                asserted_by=f"E:{reported.key}" if reported and reported.key else None,
                certainty=Certainty.UNVERIFIED if reported and reported.key else Certainty.ASSERTED,
                asserter_tier=REPORTED_TIER if reported and reported.key else None,
            )
        )
    return ConfigMine(asset=asset, statements=tuple(statements), rejected_secret_like=rejected)


def persist_config(env: EnvironmentFile, mine: ConfigMine) -> Resolution:
    """Write one config mine, reusing ids this asset already has."""
    return persist_statements(
        env, mine.asset, mine.statements, RULE_VERSION, when=mine.asset.last_seen_at
    )


def _parse(text: str, suffix: str) -> dict[str, object] | list[object]:
    loaded: object
    try:
        if suffix == ".toml":
            loaded = tomllib.loads(text)
        elif suffix == ".json":
            loaded = json.loads(text)
        elif suffix in {".yaml", ".yml"}:
            loaded = next(iter(yaml.safe_load_all(text)), None)
        else:
            raise MiningError("CTX-MIN-043", "config parser accepts .json, .toml and .yaml")
    except (tomllib.TOMLDecodeError, json.JSONDecodeError, yaml.YAMLError):
        raise MiningError("CTX-MIN-041", "config could not be parsed") from None
    if isinstance(loaded, list):
        return loaded
    if not isinstance(loaded, dict):
        raise MiningError("CTX-MIN-041", "config root must be an object or a list")
    return {str(key): value for key, value in loaded.items()}


def _leaves(value: object, prefix: str) -> list[tuple[str, str]]:
    if isinstance(value, dict):
        found: list[tuple[str, str]] = []
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            found.extend(_leaves(item, path))
        return found
    if isinstance(value, list):
        found = []
        for index, item in enumerate(value):
            found.extend(_leaves(item, f"{prefix}[{index}]"))
        return found
    return [(prefix or "value", _render(value))]


def _render(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    return str(value)
