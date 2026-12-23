"""``implemented_in`` edges from what a document says about code (ADR-039).

A rule often names the file that enforces it: "a second approver is required
(``src/approvals.py:42``)". When the file is an
asset of the environment, the statement gets an ``implemented_in`` edge to it, with the path,
line and symbol as written, so ``modify`` on that file reaches the rule without matching names.

Only what the document states is linked: a reference that matches no asset, or more than one,
makes no edge, and a statement that names no path makes none. Nothing here reads code bodies.

Sensitivity handling: statement text and paths are read in memory and not logged. Edges carry
ids, a rule version and the locator written in the document.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath

from koku.model.enums import EdgeType, StatementStatus, StatementType
from koku.model.records import Edge, Statement
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo, EdgeRepo, SearchRepo, StatementRepo

RULE_VERSION = "code-refs@1"
#: Suffixes of the files a document cites to say where something is enforced: code and the
#: configuration a service reads. A path that names two assets, as ``package.json`` often does,
#: makes no edge.
CODE_SUFFIXES = (
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".go",
    ".java",
    ".rs",
    ".rb",
    ".sql",
    ".sh",
    ".json",
    ".yml",
    ".yaml",
    ".toml",
)
#: Statement types that are linked: every one but a question. A model reads "hardcoded at
#: ``client.ts:114``" as a fact and "do not add a switch" as a rule, and the second names no path;
#: ``modify`` brings the rule in by the fact's section (ADR-040).
LINKED_TYPES = tuple(item for item in StatementType if item is not StatementType.OPEN_QUESTION)
_SUFFIX = "|".join(re.escape(item[1:]) for item in sorted(CODE_SUFFIXES, key=len, reverse=True))
_REF = re.compile(
    rf"(?<![\w/.-])((?:[\w.-]+/)*[\w-][\w.-]*\.(?:{_SUFFIX}))"
    r"(?::(\d+)|#([A-Za-z_][\w.]*)|::([A-Za-z_][\w.]*))?(?![\w/])"
)
_MAX_REFS = 8


@dataclass(frozen=True, slots=True)
class Reference:
    """A code path as a document wrote it, with the line or symbol that followed it."""

    path: str
    line: int | None
    symbol: str


def references(text: str) -> list[Reference]:
    """Distinct code paths in ``text``, in order, at most a handful per statement."""
    found: dict[str, Reference] = {}
    for match in _REF.finditer(text):
        path = match.group(1)
        line = int(match.group(2)) if match.group(2) else None
        symbol = match.group(3) or match.group(4) or ""
        found.setdefault(path, Reference(path, line, symbol))
        if len(found) == _MAX_REFS:
            break
    return list(found.values())


def code_ref_edges(
    env: EnvironmentFile, statements: Iterable[Statement], *, created_at: datetime
) -> list[Edge]:
    """``implemented_in`` edges from active statements to the code they cite (ADR-039, ADR-040).

    A path resolves when exactly one asset's uri is that path or ends with ``/path``: a bare
    ``cubeSetup.ts`` is linked only if no other file has the name.
    """
    resolved: dict[str, str | None] = {}
    edges: list[Edge] = []
    for statement in statements:
        if statement.status is not StatementStatus.ACTIVE or statement.type not in LINKED_TYPES:
            continue
        for ref in references(statement.text):
            if ref.path not in resolved:
                assets = AssetRepo(env).assets_at_path(ref.path)
                resolved[ref.path] = assets[0].id if len(assets) == 1 else None
            target = resolved[ref.path]
            if target is None:
                continue
            locator: dict[str, object] = {"path": ref.path}
            if ref.line is not None:
                locator["line"] = ref.line
            if ref.symbol:
                locator["symbol"] = ref.symbol
            edges.append(
                Edge(
                    statement.id,
                    target,
                    EdgeType.IMPLEMENTED_IN,
                    provenance=RULE_VERSION,
                    locator=locator,
                    created_at=created_at,
                )
            )
    return edges


def link_references_to(
    env: EnvironmentFile, uri: str, *, created_at: datetime | None = None
) -> int:
    """Link the statements stored earlier that cite the code asset at ``uri``.

    Mining order must not decide the graph: a rule mined before the file it names has no edge
    until the file arrives. Only statements whose text holds the file's name are read.
    """
    if PurePosixPath(uri).suffix.casefold() not in CODE_SUFFIXES:
        return 0
    name = PurePosixPath(uri).name
    ids = SearchRepo(env).statement_ids_mentioning(name, LINKED_TYPES)
    if not ids:
        return 0
    when = created_at if created_at is not None else datetime.now(tz=UTC)
    return EdgeRepo(env).add_edges(
        code_ref_edges(env, StatementRepo(env).get_statements(ids).values(), created_at=when)
    )
