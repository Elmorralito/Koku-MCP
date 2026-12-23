"""T0 schema constraints (docs/v1/19 ``schema-constraints``).

SQL ``CREATE TABLE`` and ``ALTER TABLE`` constraints, proto2 ``required`` fields and
buf-validate field options, and OpenAPI / JSON Schema ``required``, bounds, ``pattern``
and ``enum`` become ``constraint`` statements. A column that is only a type is not a
constraint.

Sensitivity handling: source text is user content. Credential-shaped clauses are counted
and dropped. Nothing is logged.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

import yaml

from koku.mining.errors import MiningError
from koku.mining.facts import mined_statement, prepare_asset, value_span
from koku.mining.identity import Resolution
from koku.mining.persist import persist_statements
from koku.mining.secrets import looks_like_secret
from koku.model.enums import AssetKind, EvidenceRole, Sensitivity, StatementType
from koku.model.records import Asset, Statement
from koku.storage.environment import EnvironmentFile

RULE_VERSION = "schema-constraints@1"
_CREATE = re.compile(
    r"(?is)\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?([`\"\[]?[\w.]+[`\"\]]?)\s*\("
)
_ALTER = re.compile(
    r"(?is)\balter\s+table\s+([`\"\[]?[\w.]+[`\"\]]?)\s+add\s+constraint\s+\S+\s+(.+?);"
)
_TABLE_LEVEL = re.compile(
    r"(?is)^(constraint\s+\S+\s+)?(primary\s+key|unique|foreign\s+key|check)\b"
)
_IDENT = re.compile(r"^[`\"\[]?([\w.]+)[`\"\]]?")
_PROTO_MESSAGE = re.compile(r"(?m)^(\s*)message\s+(\w+)\s*\{")
_PROTO_FIELD = re.compile(
    r"(?m)^(?P<indent>\s*)(?P<mod>required|optional|repeated)?\s*"
    r"(?P<type>[\w.]+)\s+(?P<name>\w+)\s*=\s*\d+(?P<rest>[^;]*);"
)
_SKIP_KEYS = frozenset({"properties", "items", "schemas", "components", "definitions"})
_BOUND_KEYS = (
    "minimum",
    "maximum",
    "minLength",
    "maxLength",
    "exclusiveMinimum",
    "exclusiveMaximum",
)


@dataclass(frozen=True, slots=True)
class ConstraintMine:
    """One schema asset and the constraints it yielded."""

    asset: Asset
    statements: tuple[Statement, ...]
    rejected_secret_like: int


def looks_like_schema_document(uri: str) -> bool:
    """True for OpenAPI documents and files whose name starts with ``schema``."""
    path = PurePosixPath(uri)
    name = path.name.casefold()
    stem = path.stem.casefold()
    return name.startswith("openapi") or stem == "schema" or stem.startswith("schema.")


def mine_constraints(
    text: str,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str = "en-US",
    source_tier: float = 1.0,
    extracted_at: datetime | None = None,
) -> ConstraintMine:
    """Mine constraints from SQL, proto or a schema document."""
    asset, when = prepare_asset(
        text,
        uri=uri,
        domain=domain,
        sensitivity=sensitivity,
        locale=locale,
        kind=AssetKind.SCHEMA,
        method="schema-constraints",
        rule_version=RULE_VERSION,
        extracted_at=extracted_at,
        params={"parser": RULE_VERSION},
    )
    suffix = PurePosixPath(uri).suffix.casefold()
    if suffix == ".sql":
        clauses = _sql_clauses(text)
    elif suffix == ".proto":
        clauses = _proto_clauses(text)
    elif suffix in {".yaml", ".yml", ".json"}:
        clauses = _document_clauses(text, suffix)
    else:
        raise MiningError("CTX-MIN-043", "schema parser accepts sql, proto, json and yaml")
    statements: list[Statement] = []
    rejected = 0
    for index, (rendered, quote) in enumerate(clauses, start=1):
        if looks_like_secret(rendered) or looks_like_secret(quote):
            rejected += 1
            continue
        statements.append(
            mined_statement(
                asset=asset,
                type_=StatementType.CONSTRAINT,
                text=rendered,
                evidence=(
                    value_span(
                        asset=asset,
                        role=EvidenceRole.VALUE,
                        text=quote,
                        locator={"table": "schema", "row": index, "col": "constraint"},
                    ),
                ),
                rule_version=RULE_VERSION,
                when=when,
                source_tier=source_tier,
            )
        )
    return ConstraintMine(asset=asset, statements=tuple(statements), rejected_secret_like=rejected)


def persist_constraints(env: EnvironmentFile, mine: ConstraintMine) -> Resolution:
    """Write one schema mine, reusing ids this asset already has."""
    return persist_statements(
        env, mine.asset, mine.statements, RULE_VERSION, when=mine.asset.last_seen_at
    )


def _sql_clauses(text: str) -> list[tuple[str, str]]:
    sql = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    sql = re.sub(r"--[^\n]*", " ", sql)
    found: list[tuple[str, str]] = []
    for match in _CREATE.finditer(sql):
        table = _unquote(match.group(1))
        body = _balanced(sql, match.end())
        for piece in _split_commas(body):
            found.extend(_sql_piece(table, piece))
    for match in _ALTER.finditer(sql):
        table = _unquote(match.group(1))
        found.extend(_sql_piece(table, match.group(2).strip()))
    return found


def _sql_piece(table: str, piece: str) -> list[tuple[str, str]]:
    if _TABLE_LEVEL.match(piece):
        text = re.sub(r"(?is)^constraint\s+\S+\s+", "", piece).strip()
        text = re.sub(r"\s+", " ", text)
        return [(f"{table} {text}", piece)]
    name_match = _IDENT.match(piece)
    if name_match is None:
        return []
    column = name_match.group(1)
    rest = piece[name_match.end() :]
    found: list[tuple[str, str]] = []
    if re.search(r"(?is)\bnot\s+null\b", rest):
        found.append((f"{table}.{column} is not null", piece))
    if re.search(r"(?is)\bprimary\s+key\b", rest):
        found.append((f"{table}.{column} is the primary key", piece))
    elif re.search(r"(?is)\bunique\b", rest):
        found.append((f"{table}.{column} is unique", piece))
    ref = re.search(r"(?is)\breferences\s+([`\"\[]?[\w.]+)", rest)
    if ref:
        found.append((f"{table}.{column} references {_unquote(ref.group(1))}", piece))
    check = _paren_after(rest, "check")
    if check is not None:
        found.append((f"{table}.{column} check {check}", piece))
    return found


def _proto_clauses(text: str) -> list[tuple[str, str]]:
    stack: list[tuple[int, str]] = []
    found: list[tuple[str, str]] = []
    for line in text.splitlines():
        message = _PROTO_MESSAGE.match(line)
        if message:
            indent = len(message.group(1))
            while stack and stack[-1][0] >= indent:
                stack.pop()
            stack.append((indent, message.group(2)))
            continue
        if line.strip().startswith("}"):
            indent = len(line) - len(line.lstrip(" "))
            while stack and stack[-1][0] >= indent:
                stack.pop()
            continue
        field = _PROTO_FIELD.match(line)
        if field is None:
            continue
        owner = stack[-1][1] if stack else "message"
        name = field.group("name")
        quote = line.strip()
        if field.group("mod") == "required":
            found.append((f"{owner}.{name} is required", quote))
        options = _bracket(field.group("rest"))
        if options and re.search(
            r"(?i)min_len|max_len|\bpattern\b|\bconst\b|\bgt\b|\bgte\b|\blt\b|\blte\b", options
        ):
            found.append((f"{owner}.{name} {options}", quote))
    return found


def _document_clauses(text: str, suffix: str) -> list[tuple[str, str]]:
    try:
        if suffix == ".json":
            loaded = json.loads(text)
        else:
            loaded = next(iter(yaml.safe_load_all(text)), None)
    except (json.JSONDecodeError, yaml.YAMLError):
        raise MiningError("CTX-MIN-041", "schema document could not be parsed") from None
    if not isinstance(loaded, (dict, list)):
        raise MiningError("CTX-MIN-041", "schema document root must be an object or a list")
    found: list[tuple[str, str]] = []
    _walk(loaded, [], found)
    return found


def _walk(node: object, trail: list[str], found: list[tuple[str, str]]) -> None:
    if isinstance(node, list):
        for item in node:
            _walk(item, trail, found)
        return
    if not isinstance(node, dict):
        return
    subject = next((part for part in reversed(trail) if part not in _SKIP_KEYS), "schema")
    required = node.get("required")
    if isinstance(required, list):
        for name in required:
            if isinstance(name, str) and name.strip():
                found.append((f"{subject}.{name} is required", f"{name} is required"))
    properties = node.get("properties")
    if isinstance(properties, dict):
        for name, schema in properties.items():
            if isinstance(name, str) and isinstance(schema, dict):
                _bounds(subject, name, schema, found)
    for key, value in node.items():
        if isinstance(key, str):
            _walk(value, [*trail, key], found)


def _bounds(
    subject: str, name: str, schema: dict[str, object], found: list[tuple[str, str]]
) -> None:
    for key in _BOUND_KEYS:
        if key in schema and isinstance(schema[key], (int, float)):
            found.append((f"{subject}.{name} {key} {schema[key]}", f"{name} {key} {schema[key]}"))
    pattern = schema.get("pattern")
    if isinstance(pattern, str) and pattern.strip():
        found.append((f"{subject}.{name} pattern {pattern}", f"{name} pattern {pattern}"))
    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        values = ", ".join(str(item) for item in enum)
        found.append((f"{subject}.{name} enum {values}", f"{name} enum {values}"))


def _balanced(text: str, start: int) -> str:
    depth = 1
    index = start
    while index < len(text) and depth:
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
        index += 1
    return text[start : index - 1]


def _split_commas(body: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for char in body:
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        if char == "," and depth == 0:
            piece = "".join(buf).strip()
            if piece:
                parts.append(piece)
            buf = []
        else:
            buf.append(char)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _paren_after(text: str, keyword: str) -> str | None:
    match = re.search(rf"(?is)\b{keyword}\b", text)
    if match is None:
        return None
    rest = text[match.end() :].lstrip()
    if not rest.startswith("("):
        return None
    inner = _balanced(rest, 1).strip()
    if not inner:
        return None
    return f"({inner})"


def _bracket(text: str) -> str:
    match = re.search(r"\[(.*)\]", text, flags=re.S)
    if match is None:
        return ""
    return re.sub(r"\s+", " ", match.group(1)).strip()


def _unquote(name: str) -> str:
    return name.strip().strip("`").strip('"').strip("[").strip("]")
