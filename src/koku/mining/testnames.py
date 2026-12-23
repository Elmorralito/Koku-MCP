"""T0 rules stated by test names (docs/v1/19 ``test-names``).

``test_*.py`` functions and ``it`` / ``test`` titles in ``*.spec.*`` files become ``rule``
statements when the name states a norm. Other tests stay an index only. Certainty is
``asserted``.

Sensitivity handling: the name is user content. It is stored as the statement and is not
logged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from koku.mining.facts import mined_statement, prepare_asset, value_span
from koku.mining.identity import Resolution
from koku.mining.persist import persist_statements
from koku.mining.secrets import looks_like_secret
from koku.model.enums import AssetKind, EvidenceRole, Sensitivity, StatementType
from koku.model.records import Asset, Statement
from koku.storage.environment import EnvironmentFile

RULE_VERSION = "test-names@1"
_PY = re.compile(r"(?m)^[ \t]*(?:async[ \t]+)?def[ \t]+(test_[A-Za-z0-9_]+)[ \t]*\(")
# The title is a run of escape pairs or of characters that are neither the quote, a backslash nor a
# newline. The two alternatives never match the same character, so there is one way to parse any
# string and a long run of backslashes cannot backtrack exponentially (CodeQL py/redos).
_JS = re.compile(r"""(?m)(?:^|\s)(?:it|test)\(\s*(['"])(?P<title>(?:\\.|(?!\1)[^\\\n])+)\1""")
_NORMATIVE = re.compile(
    r"(?i)(?<![a-z])(?:must|should|shall|never|always|required|requires|require|cannot)(?![a-z])"
)


@dataclass(frozen=True, slots=True)
class TestNameMine:
    """One test asset and the rule-stating names it yielded."""

    asset: Asset
    statements: tuple[Statement, ...]
    rejected_secret_like: int


def looks_like_test_names(uri: str) -> bool:
    """True for ``test_*.py`` and ``*.spec.*`` (docs/v1/19)."""
    name = PurePosixPath(uri).name.casefold()
    return (name.startswith("test_") and name.endswith(".py")) or ".spec." in name


def mine_test_names(
    text: str,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str = "en-US",
    source_tier: float = 1.0,
    extracted_at: datetime | None = None,
) -> TestNameMine:
    """Mine rule-stating test names. ``source_tier`` is the tier setup assigned to this source."""
    asset, when = prepare_asset(
        text,
        uri=uri,
        domain=domain,
        sensitivity=sensitivity,
        locale=locale,
        kind=AssetKind.CODE,
        method="test-names",
        rule_version=RULE_VERSION,
        extracted_at=extracted_at,
    )
    statements: list[Statement] = []
    rejected = 0
    for index, (line_no, rendered, quote) in enumerate(_names(text, uri), start=1):
        if looks_like_secret(rendered):
            rejected += 1
            continue
        statements.append(
            mined_statement(
                asset=asset,
                type_=StatementType.RULE,
                text=rendered,
                evidence=(
                    value_span(
                        asset=asset,
                        role=EvidenceRole.VALUE,
                        text=quote,
                        locator={"table": "tests", "row": line_no, "col": index},
                    ),
                ),
                rule_version=RULE_VERSION,
                when=when,
                source_tier=source_tier,
            )
        )
    return TestNameMine(asset=asset, statements=tuple(statements), rejected_secret_like=rejected)


def persist_test_names(env: EnvironmentFile, mine: TestNameMine) -> Resolution:
    """Write one test-name mine, reusing ids this asset already has."""
    return persist_statements(
        env, mine.asset, mine.statements, RULE_VERSION, when=mine.asset.last_seen_at
    )


def _names(text: str, uri: str) -> list[tuple[int, str, str]]:
    suffix = PurePosixPath(uri).suffix.casefold()
    pattern = _PY if suffix == ".py" else _JS
    found: list[tuple[int, str, str]] = []
    for match in pattern.finditer(text):
        raw = match.group(1) if suffix == ".py" else match.group("title")
        rendered = _humanize(raw) if suffix == ".py" else raw.replace("\\'", "'").strip()
        if _NORMATIVE.search(rendered) is None:
            continue
        line = text.count("\n", 0, match.start()) + 1
        quote = text.splitlines()[line - 1].strip()
        found.append((line, rendered, quote))
    return found


def _humanize(name: str) -> str:
    text = name[5:] if name.startswith("test_") else name
    return text.replace("_", " ").strip()
