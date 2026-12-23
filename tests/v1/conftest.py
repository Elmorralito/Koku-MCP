"""Shared fixtures. Tests are offline (docs/v1/22): no network, no models."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import HealthCheck, settings

from koku.model import (
    Asset,
    AssetFormat,
    AssetKind,
    Certainty,
    EvidenceRole,
    EvidenceSpan,
    Provenance,
    Resolver,
    Sensitivity,
    Statement,
    StatementType,
    asset_id,
    memo_key,
    new_statement_id,
    sha256_hex,
)
from koku.security.keys import DataKey, generate_data_key
from koku.storage import EnvironmentFile

CANARY = "CANARY-7f3a-second-approver-required"

# Hypothesis profiles: `ci` is deterministic and derandomized so a flaky example cannot slip
# through; select with HYPOTHESIS_PROFILE=ci.
settings.register_profile("ci", derandomize=True, max_examples=200, deadline=None)
settings.register_profile(
    "dev", max_examples=100, suppress_health_check=[HealthCheck.too_slow], deadline=None
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))


@pytest.fixture(autouse=True)
def _private_socket_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the default socket path away from an engine running on the developer's machine."""
    monkeypatch.delenv("KOKU_SOCKET", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))


@pytest.fixture
def data_key() -> DataKey:
    return generate_data_key()


@pytest.fixture
def env_path(tmp_path: Path) -> Path:
    return tmp_path / "env" / "env.duckdb"


@pytest.fixture
def env(env_path: Path, data_key: DataKey) -> Iterator[EnvironmentFile]:
    handle = EnvironmentFile.create(env_path, data_key)
    try:
        yield handle
    finally:
        handle.close()


def make_asset(uri: str = "docs/approvals.md", **overrides: object) -> Asset:
    base: dict[str, object] = {
        "id": asset_id(uri),
        "uri": uri,
        "kind": AssetKind.DOC,
        "format": AssetFormat.SEMI,
        "locale": "en-US",
        "resolver": Resolver(method="markdown", params={"section": "Thresholds"}),
        "asset_hash": sha256_hex(uri),
        "domain": "finance",
        "sensitivity": Sensitivity.INTERNAL,
    }
    base.update(overrides)
    return Asset(**base)  # type: ignore[arg-type]


def make_provenance() -> Provenance:
    return Provenance(
        rule_version="approvals-rules@3",
        model_digest="t0",
        prompt_version="none",
        extracted_at=datetime(2026, 10, 21, 12, 0, tzinfo=UTC),
        memo_key=memo_key(
            span_hash=sha256_hex("span"), rule_version="3", model_digest="t0", prompt_version="none"
        ),
    )


def make_statement(asset: Asset, text: str = CANARY, **overrides: object) -> Statement:
    base: dict[str, object] = {
        "id": new_statement_id(),
        "type": StatementType.RULE,
        "text": text,
        "asserted_by": "E:finance-policy",
        "certainty": Certainty.ASSERTED,
        "evidence": (
            EvidenceSpan(
                role=EvidenceRole.VALUE,
                asset_id=asset.id,
                locator={"heading": "Thresholds", "line": 12},
                hash=sha256_hex(text),
                text=text,
            ),
        ),
        "domain": asset.domain,
        "sensitivity": asset.sensitivity,
        "provenance": make_provenance(),
        "trust": 0.92,
        "verified_at": datetime(2026, 10, 21, 12, 0, tzinfo=UTC),
        "verified_level": 2,
    }
    base.update(overrides)
    return Statement(**base)  # type: ignore[arg-type]


@pytest.fixture
def asset() -> Asset:
    return make_asset()


@pytest.fixture
def statement(asset: Asset) -> Statement:
    return make_statement(asset)
