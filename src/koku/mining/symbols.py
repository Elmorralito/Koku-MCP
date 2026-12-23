"""T0 code-symbol index. Symbols are stored on the asset resolver, never as statements.

Code is not mined into the statement table (docs/v1/04 §11). ``modify`` reads this index
when the anchor is ``path#symbol``. Nested definitions are stored as ``Class.method`` so
that anchor resolves. ``implemented_in`` edges are extension group 4 and are not written
here (ADR-017). Sensitivity handling: source text is scanned in memory and is not logged;
only symbol names and line numbers are retained.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from koku.mining.facts import prepare_asset
from koku.model.enums import AssetKind, Sensitivity
from koku.model.records import Asset
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo

RULE_VERSION = "code-symbols@1"
_PY_CLASS = re.compile(r"^([ \t]*)class[ \t]+([A-Za-z_][A-Za-z0-9_]*)")
_PY_DEF = re.compile(r"^([ \t]*)(?:async[ \t]+)?def[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]*\(")
_TS_CLASS = re.compile(
    r"^([ \t]*)(?:export[ \t]+)?(?:default[ \t]+)?class[ \t]+([A-Za-z_][A-Za-z0-9_]*)"
)
_TS_FUNC = re.compile(
    r"^([ \t]*)(?:export[ \t]+)?(?:default[ \t]+)?(?:async[ \t]+)?"
    r"function[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]*\("
)
_TS_METHOD = re.compile(
    r"^([ \t]+)(?:(?:public|private|protected|static|async|readonly|get|set)[ \t]+)*"
    r"([A-Za-z_][A-Za-z0-9_]*)[ \t]*\("
)
_TS_SKIP = frozenset({"if", "for", "while", "switch", "catch", "function", "return"})


@dataclass(frozen=True, slots=True)
class Symbol:
    """One indexed definition. ``name`` is an identifier, not prose."""

    name: str
    kind: str
    line: int


def scan_symbols(text: str, *, uri: str) -> tuple[Symbol, ...]:
    """Index Python or TypeScript definitions, including methods as ``Class.method``.

    Other suffixes yield nothing. A name is qualified by the classes it is nested in.
    """
    suffix = PurePosixPath(uri).suffix.casefold()
    if suffix == ".py":
        return _scan(text.splitlines(), _py_line)
    if suffix in {".ts", ".tsx", ".js", ".jsx"}:
        return _scan(text.splitlines(), _ts_line)
    return ()


def _scan(
    lines: list[str],
    read: Callable[[str], tuple[int, str, str] | None],
) -> tuple[Symbol, ...]:
    found: list[Symbol] = []
    seen: set[tuple[str, str, int]] = set()
    classes: list[tuple[int, str]] = []
    for number, line in enumerate(lines, start=1):
        parsed = read(line)
        if parsed is None:
            continue
        indent, kind, name = parsed
        while classes and classes[-1][0] >= indent:
            classes.pop()
        qualified = ".".join([item[1] for item in classes] + [name])
        key = (kind, qualified, number)
        if key in seen:
            continue
        seen.add(key)
        found.append(Symbol(name=qualified, kind=kind, line=number))
        if kind == "class":
            classes.append((indent, name))
    return tuple(found)


def _py_line(line: str) -> tuple[int, str, str] | None:
    match = _PY_CLASS.match(line)
    if match is not None:
        return len(match.group(1)), "class", match.group(2)
    match = _PY_DEF.match(line)
    if match is None:
        return None
    return len(match.group(1)), "function", match.group(2)


def _ts_line(line: str) -> tuple[int, str, str] | None:
    match = _TS_CLASS.match(line)
    if match is not None:
        return len(match.group(1)), "class", match.group(2)
    match = _TS_FUNC.match(line)
    if match is not None:
        return len(match.group(1)), "function", match.group(2)
    match = _TS_METHOD.match(line)
    if match is None or match.group(2) in _TS_SKIP:
        return None
    return len(match.group(1)), "function", match.group(2)


def persist_symbols(
    env: EnvironmentFile,
    text: str,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str = "en-US",
    extracted_at: datetime | None = None,
) -> Asset:
    """Store a code asset and its symbol index. No statements are written."""
    symbols = scan_symbols(text, uri=uri)
    params: dict[str, object] = {
        "symbols": [{"name": item.name, "kind": item.kind, "line": item.line} for item in symbols]
    }
    asset, _when = prepare_asset(
        text,
        uri=uri,
        domain=domain,
        sensitivity=sensitivity,
        locale=locale,
        kind=AssetKind.CODE,
        method="symbols",
        rule_version=RULE_VERSION,
        extracted_at=extracted_at,
        params=params,
    )
    AssetRepo(env).upsert_asset(asset)
    return asset
