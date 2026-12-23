"""Read one source file into an environment.

Sensitivity handling: file bytes are user content. They are parsed and stored, and they
are not logged. Failures raise :class:`MiningError` with a code and a fixed phrase.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TypedDict

from koku.graph.build import BuiltEdges, concept_terms, link_new_terms, link_statements
from koku.graph.code_refs import link_references_to
from koku.mining.adr import looks_like_adr, mine_adr, persist_adr
from koku.mining.codeowners import looks_like_codeowners, mine_codeowners, persist_codeowners
from koku.mining.config import mine_config, persist_config
from koku.mining.constraints import (
    looks_like_schema_document,
    mine_constraints,
    persist_constraints,
)
from koku.mining.csv import mine_csv, persist_csv
from koku.mining.documents import DOCUMENT_SUFFIXES, convert_document
from koku.mining.errors import MiningError
from koku.mining.facts import MAX_BYTES
from koku.mining.fingerprint import link_fingerprints
from koku.mining.glossary import looks_like_glossary, mine_glossary, persist_glossary
from koku.mining.instructions import (
    looks_like_instructions,
    mine_instructions,
    persist_instructions,
)
from koku.mining.markdown import mine_markdown, persist_markdown_mine
from koku.mining.origin import read_origin
from koku.mining.pii import raise_label
from koku.mining.quotes import fold
from koku.mining.settings import provenance_enabled
from koku.mining.symbols import persist_symbols
from koku.mining.testnames import looks_like_test_names, mine_test_names, persist_test_names
from koku.mining.tiers import source_tier_for
from koku.mining.xlsx import mine_xlsx, persist_xlsx
from koku.model.enums import AssetFormat, Sensitivity, StatementStatus
from koku.model.hashing import sha256_bytes_hex
from koku.model.records import Asset, Statement
from koku.security.trust import refresh_trust
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo, StatementRepo

_CODE = {".py", ".ts", ".tsx", ".js", ".jsx"}
_CONFIG = {".json", ".toml", ".yaml", ".yml"}
_MARKDOWN = {".md", ".mdc", ".html", ".htm"}
_SCHEMA = {".sql", ".proto"}
_LOCALE = re.compile(r"[a-z]{2}(?:-[A-Z]{2})?")


class _MineKw(TypedDict):
    uri: str
    domain: str
    sensitivity: Sensitivity
    locale: str
    source_tier: float


def ingest_file(
    env: EnvironmentFile,
    path: Path,
    *,
    domain: str,
    sensitivity: Sensitivity,
) -> int:
    """Mine ``path`` and link what changed. Returns the asset's statement count.

    Edges are rebuilt for this asset's statements and fingerprints only, so the cost of one
    file does not grow with the size of the environment. The exception is a glossary that adds
    concept names or aliases: it also relinks the statements stored earlier that name them,
    reading every active statement once. With ``extensions: [provenance]`` in the environment's
    config the operating system's download origin is read and stored with the asset (ADR-053).
    """
    asset_repo = AssetRepo(env)
    uri = path.resolve().as_posix()
    if not provenance_enabled(uri):
        return _ingest(env, path, uri=uri, domain=domain, sensitivity=sensitivity, origin="")
    origin = read_origin(path)
    count = _ingest(
        env,
        path,
        uri=uri,
        domain=domain,
        sensitivity=sensitivity,
        origin=origin.key if origin else "",
    )
    asset = asset_repo.find_asset_by_uri(uri)
    if asset is not None:
        asset_repo.set_origin(asset.id, origin.as_record() if origin else None)
    return count


def _ingest(
    env: EnvironmentFile,
    path: Path,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    origin: str,
) -> int:
    suffix = path.suffix.casefold()
    locale = _locale(path)
    tier = source_tier_for(uri)
    if suffix == ".xlsx":
        persist_xlsx(
            env,
            mine_xlsx(
                path.read_bytes(),
                uri=uri,
                domain=domain,
                sensitivity=sensitivity,
                locale=locale,
                source_tier=tier,
            ),
        )
        return len(relink_asset(env, uri))
    if suffix in DOCUMENT_SUFFIXES:
        _ingest_document(
            env, path, uri=uri, domain=domain, sensitivity=sensitivity, locale=locale, origin=origin
        )
        statements = relink_asset(env, uri)
        link_references_to(env, uri)
        return len(statements)
    text = _read(path)
    if suffix not in _CODE:
        sensitivity = raise_label(text, sensitivity, locale)
    before = _ingest_text(
        env,
        text,
        uri=uri,
        suffix=suffix,
        domain=domain,
        sensitivity=sensitivity,
        locale=locale,
        tier=tier,
        origin=origin,
    )
    statements = relink_asset(env, uri)
    link_references_to(env, uri)
    if before is not None:
        built = link_new_terms(env, before, skip={statement.id for statement in statements})
        _refresh_fingerprints(env, built, set())
    return len(statements)


def _ingest_document(
    env: EnvironmentFile,
    path: Path,
    *,
    uri: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str,
    origin: str = "",
) -> None:
    """A PDF, Word or PowerPoint file: converted to markdown, then mined as markdown (ADR-044).

    The asset's hash is the hash of the file's bytes, so freshness needs no conversion.
    """
    text = convert_document(path)
    sensitivity = raise_label(text, sensitivity, locale)
    persist_markdown_mine(
        env,
        mine_markdown(
            text,
            uri=uri,
            domain=domain,
            sensitivity=sensitivity,
            locale=locale,
            source_tier=source_tier_for(uri),
            asset_hash=sha256_bytes_hex(path.read_bytes()),
            asset_format=AssetFormat.BINARY,
            origin=origin,
        ),
    )
    known = AssetRepo(env).find_asset_by_uri(uri)
    if known is not None:
        _revalidate_prose(env, known, text)


def _ingest_text(
    env: EnvironmentFile,
    text: str,
    *,
    uri: str,
    suffix: str,
    domain: str,
    sensitivity: Sensitivity,
    locale: str,
    tier: float,
    origin: str = "",
) -> dict[str, frozenset[str]] | None:
    """Persist what ``text`` yields. A glossary returns the concept terms from before it."""
    before: dict[str, frozenset[str]] | None = None
    kw: _MineKw = {
        "uri": uri,
        "domain": domain,
        "sensitivity": sensitivity,
        "locale": locale,
        "source_tier": tier,
    }
    if suffix in _MARKDOWN:
        _persist_markdown(env, text, kw, origin)
        if looks_like_adr(text, uri):
            persist_adr(env, mine_adr(text, **kw))
        if looks_like_glossary(text, uri):
            before = concept_terms(env)
            persist_glossary(env, mine_glossary(text, **kw))
        if looks_like_instructions(uri):
            persist_instructions(env, mine_instructions(text, **kw))
    elif suffix == ".csv":
        persist_csv(env, mine_csv(text, **kw))
    elif looks_like_codeowners(uri):
        persist_codeowners(env, mine_codeowners(text, **kw))
    elif suffix in _SCHEMA:
        persist_constraints(env, mine_constraints(text, **kw))
    elif suffix in _CONFIG:
        persist_config(env, mine_config(text, **kw))
        if looks_like_schema_document(uri):
            persist_constraints(env, mine_constraints(text, **kw))
    elif suffix in _CODE:
        if looks_like_test_names(uri):
            persist_test_names(env, mine_test_names(text, **kw))
        persist_symbols(env, text, uri=uri, domain=domain, sensitivity=sensitivity, locale=locale)
    else:
        raise MiningError("CTX-MIN-043", "source type is not supported in phase 1")
    return before


def _persist_markdown(env: EnvironmentFile, text: str, kw: _MineKw, origin: str = "") -> None:
    """T0 markdown, then keep the model-read statements whose quotes survive the edit."""
    persist_markdown_mine(env, mine_markdown(text, **kw, origin=origin))
    known = AssetRepo(env).find_asset_by_uri(kw["uri"])
    if known is not None:
        _revalidate_prose(env, known, text)


def relink_asset(env: EnvironmentFile, uri: str) -> list[Statement]:
    """Rebuild the layer 1-3 edges of the active statements of ``uri`` (after any mining)."""
    asset = AssetRepo(env).find_asset_by_uri(uri)
    if asset is None:
        return []
    statements = StatementRepo(env).statements_for_asset(asset.id)
    built = link_statements(
        env,
        [statement.id for statement in statements if statement.status is StatementStatus.ACTIVE],
    )
    _refresh_fingerprints(env, built, {asset.id})
    return statements


def _refresh_fingerprints(env: EnvironmentFile, built: BuiltEdges, affected: set[str]) -> None:
    """Refresh fingerprints for ``affected`` and the assets of statements ``built`` superseded."""
    superseded = [statement_id for statement_id, _status in built.status_updates]
    for statement in StatementRepo(env).get_statements(superseded).values():
        affected.update(span.asset_id for span in statement.evidence)
    if affected:
        link_fingerprints(env, asset_ids=affected)


def _locale(path: Path) -> str:
    """``policy.es.md`` is locale ``es``. Anything else stays ``en-US``. The name is not logged."""
    code = path.stem.rsplit(".", 1)[-1]
    if code != path.stem and _LOCALE.fullmatch(code):
        return code
    return "en-US"


def _read(path: Path) -> str:
    raw = path.read_bytes()
    if len(raw) > MAX_BYTES:
        raise MiningError("CTX-MIN-042", f"asset exceeds {MAX_BYTES} bytes")
    try:
        return raw.decode("utf-8")
    except UnicodeError:
        raise MiningError("CTX-MIN-041", "source is not utf-8") from None


#: Statements a model once read from prose carry this rule (model prose mining was removed;
#: environment files may still hold such statements).
PROSE_RULE_VERSION = "prose-llm@1"


def _revalidate_prose(env: EnvironmentFile, asset: Asset, text: str) -> list[str]:
    """Mark stale the prose statements of ``asset`` whose quotes are gone from ``text``."""
    statement_repo = StatementRepo(env)
    ids = statement_repo.active_ids_of_rule(asset.id, PROSE_RULE_VERSION)
    if not ids:
        return []
    body = fold(text)
    stale = [
        statement.id
        for statement in statement_repo.get_statements(ids).values()
        if any(fold(span.text or "") not in body for span in statement.evidence)
    ]
    for statement_id in stale:
        statement_repo.set_status(statement_id, StatementStatus.STALE)
    if stale:
        refresh_trust(env, stale)
    return stale
