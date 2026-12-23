"""PDF, Word and PowerPoint files through Docling (ADR-044).

Docling reads the layout of a document and writes it as markdown, with its tables as markdown
tables. The markdown goes through the same miners as any ``.md`` file, so a table in a PDF becomes
cell statements with row and column evidence and its prose can be read by the model pass.

Docling is an optional dependency (``pip install koku[docling]``). Without it these suffixes are
not mined and nothing fails. The asset's hash is the hash of the file's bytes, as for a
spreadsheet, so an unchanged file is recognised without converting it again; the converted text is
kept in memory for the process, keyed by path, modification time and size.

Sensitivity handling: the file and its converted text are user content, read in memory. Nothing
is logged; the converted text is not written anywhere but the encrypted environment file, as
statements and evidence.
"""

from __future__ import annotations

import importlib
import importlib.util
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

from koku.mining.errors import MiningError

DOCUMENT_SUFFIXES = frozenset({".pdf", ".docx", ".pptx"})
#: Converted documents kept for the process; a pass reads each twice (mining, then prose).
_KEEP = 8
_MAX_FILE_BYTES = 100 * 1024 * 1024

Converter = Callable[[Path], str]
_converter: Converter | None = None
_cache: OrderedDict[tuple[str, int, int], str] = OrderedDict()


def documents_available() -> bool:
    """Whether documents can be converted: a converter was set, or Docling is installed."""
    return _converter is not None or importlib.util.find_spec("docling") is not None


def convert_document(path: Path) -> str:
    """The markdown of the PDF, Word or PowerPoint file at ``path``.

    ``CTX-MIN-044`` when no converter is available, ``CTX-MIN-042`` for a file over 100 MiB and
    ``CTX-MIN-041`` when the file cannot be converted. The error never names the file's content.
    """
    try:
        stat = path.stat()
    except OSError:
        raise MiningError("CTX-MIN-041", "document cannot be read") from None
    if stat.st_size > _MAX_FILE_BYTES:
        raise MiningError("CTX-MIN-042", "document is too large")
    key = (path.as_posix(), stat.st_mtime_ns, stat.st_size)
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    text = _convert(path)
    _cache[key] = text
    while len(_cache) > _KEEP:
        _cache.popitem(last=False)
    return text


def _convert(path: Path) -> str:
    if _converter is not None:
        try:
            return _converter(path)
        except MiningError:
            raise
        except Exception:
            raise MiningError("CTX-MIN-041", "document cannot be converted") from None
    if importlib.util.find_spec("docling") is None:
        raise MiningError("CTX-MIN-044", "docling is not installed; pip install koku[docling]")
    try:
        module = importlib.import_module("docling.document_converter")
        result = module.DocumentConverter().convert(str(path))
        return str(result.document.export_to_markdown())
    except Exception:
        raise MiningError("CTX-MIN-041", "document cannot be converted") from None
