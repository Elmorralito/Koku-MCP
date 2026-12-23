"""Local freshness check on the final pack set (docs/v1/04 §2.3).

A stored asset is fresh when the file at its uri still hashes to ``asset_hash``. Only absolute
local uris are checked; other uris (recorded facts, fixtures) have no file to compare. The hash
matches the miners: raw bytes for XLSX and for converted documents (PDF, DOCX, PPTX),
normalized UTF-8 text for everything else. Results are cached on ``(path, mtime_ns, size)``, so
an unchanged file is hashed once per process.

Sensitivity handling: file bytes are hashed and discarded. Paths are not logged.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from koku.mining.documents import DOCUMENT_SUFFIXES
from koku.model.hashing import sha256_bytes_hex, sha256_hex
from koku.model.records import Asset

_CACHE: dict[tuple[str, int, int], str | None] = {}
_CACHE_LIMIT = 4096


def bytes_hash(suffix: str, raw: bytes) -> str | None:
    """``asset_hash`` of a file with this ``suffix`` and these bytes; ``None`` if not UTF-8 text."""
    if suffix.casefold() == ".xlsx" or suffix.casefold() in DOCUMENT_SUFFIXES:
        return sha256_bytes_hex(raw)
    try:
        return sha256_hex(raw.decode("utf-8"))
    except UnicodeError:
        return None


def source_hash(path: Path) -> str | None:
    """Hash of the file the way the miners compute ``asset_hash``; ``None`` when unreadable."""
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (path.as_posix(), stat.st_mtime_ns, stat.st_size)
    if key in _CACHE:
        return _CACHE[key]
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    digest = bytes_hash(path.suffix, raw)
    if len(_CACHE) >= _CACHE_LIMIT:
        _CACHE.clear()
    _CACHE[key] = digest
    return digest


def is_fresh(asset: Asset) -> bool:
    """False when the asset's local file is gone or no longer matches ``asset_hash``."""
    path = Path(asset.uri)
    if not path.is_absolute():
        return True
    return source_hash(path) == asset.asset_hash


def stale_assets(assets: Iterable[Asset]) -> frozenset[str]:
    """Ids of the given assets whose local source changed or disappeared since mining."""
    return frozenset(asset.id for asset in assets if not is_fresh(asset))
