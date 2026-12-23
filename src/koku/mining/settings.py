"""Per-environment mining settings from ``.koku/config.yaml`` (docs/v1/09 §3, docs/v1/19).

The first ``.koku/config.yaml`` above a file holds its environment's settings: ``sources``
for trust tiers (ADR-008), ``concepts`` for hub overrides (ADR-031) and
``mining.max_facts_per_file`` for the fact cap (ADR-026). A file
over 64 KiB, one that looks like a credential assignment, or one that does not parse is
ignored, so mining does not stop. The file is user content and is not logged.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from koku.mining.quotes import plain
from koku.mining.secrets import looks_like_secret

#: ADR-026: facts one file may yield; past it the rest is dropped and the file is queued.
DEFAULT_MAX_FACTS = 1000
_MAX_BYTES = 64 * 1024


def environment_config(uri: str) -> tuple[Path, object] | None:
    """The directory holding the first ``.koku/config.yaml`` above ``uri``, and its content.

    ``None`` for a relative ``uri`` or when no config is found; the content is ``None`` when
    the file is ignored.
    """
    path = Path(uri)
    if not path.is_absolute():
        return None
    for parent in path.parents:
        config = parent / ".koku" / "config.yaml"
        if config.is_file():
            return parent, _read(config)
    return None


def provenance_enabled(uri: str) -> bool:
    """True when ``extensions`` in the environment's config lists ``provenance`` (ADR-053)."""
    found = environment_config(uri)
    loaded = found[1] if found is not None else None
    listed = loaded.get("extensions") if isinstance(loaded, dict) else None
    return isinstance(listed, list) and "provenance" in listed


def max_facts_per_file(uri: str) -> int:
    """``mining.max_facts_per_file`` for ``uri``'s environment, or :data:`DEFAULT_MAX_FACTS`.

    Anything but a positive integer falls back to the default.
    """
    found = environment_config(uri)
    loaded = found[1] if found is not None else None
    mining = loaded.get("mining") if isinstance(loaded, dict) else None
    value = mining.get("max_facts_per_file") if isinstance(mining, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return DEFAULT_MAX_FACTS
    return value


def concept_overrides(uri: str) -> tuple[frozenset[str], frozenset[str]]:
    """``concepts.roots`` and ``concepts.keep`` of ``uri``'s environment, as folded names.

    ``roots`` names concepts that are domain hubs and never traversed (docs/v1/03 §6), whatever
    their definition says; ``keep`` names concepts that stay traversable although the
    definition reads like a hub (ADR-031). Anything but a list of strings is ignored.
    """
    found = environment_config(uri)
    loaded = found[1] if found is not None else None
    section = loaded.get("concepts") if isinstance(loaded, dict) else None
    names = section if isinstance(section, dict) else {}

    def folded(key: str) -> frozenset[str]:
        values = names.get(key)
        return (
            frozenset(plain(item) for item in values if isinstance(item, str) and item.strip())
            if isinstance(values, list)
            else frozenset()
        )

    return folded("roots"), folded("keep")


def _read(config: Path) -> object:
    try:
        raw = config.read_bytes()
    except OSError:
        return None
    if len(raw) > _MAX_BYTES or looks_like_secret(raw.decode("utf-8", errors="replace")):
        return None
    try:
        return yaml.safe_load(raw.decode("utf-8", errors="replace"))
    except yaml.YAMLError:
        return None
