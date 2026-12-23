"""Source trust tiers from ``.koku/config.yaml`` (docs/v1/09 §3, ADR-008).

The first matching ``sources`` entry wins. ``trusted`` is 1.0, ``semi`` is 0.6 and
``untrusted`` is 0.2. A missing config, a source that matches nothing, or a config that
looks like a credential assignment stays at ``trusted`` so mining does not stop. The file
is user content and is not logged.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from koku.mining.settings import environment_config

_TIERS = {"trusted": 1.0, "semi": 0.6, "untrusted": 0.2}


def source_tier_for(uri: str) -> float:
    """The tier for ``uri``. Relative paths and a missing config are ``trusted`` (1.0)."""
    found = environment_config(uri)
    if found is None:
        return 1.0
    root, loaded = found
    return _from_config(loaded, Path(uri), root)


def _from_config(loaded: object, source: Path, root: Path) -> float:
    sources = loaded.get("sources") if isinstance(loaded, dict) else None
    if not isinstance(sources, list):
        return 1.0
    try:
        relative = source.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return 1.0
    for entry in sources:
        if not isinstance(entry, dict):
            continue
        pattern = entry.get("match")
        trust = entry.get("trust")
        if isinstance(pattern, str) and isinstance(trust, str) and _glob(pattern, relative):
            return _TIERS.get(trust, 1.0)
    return 1.0


def _glob(pattern: str, relative: str) -> bool:
    """``**`` matches across segments; ``*`` stays inside one segment."""
    out = ["^"]
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.+/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append("[^/]*")
            index += 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    out.append("$")
    return re.fullmatch("".join(out), PurePosixPath(relative).as_posix()) is not None
