"""Whether the DuckDB ``fts`` extension is present (docs/v1/05, gate G1).

Loading is offline. Installing downloads the extension and is only done by ``koku doctor``.
Tests and the engine never install it.
"""

from __future__ import annotations

import duckdb


def fts_state(*, install: bool = False) -> str:
    """``loaded`` when ``LOAD fts`` works, ``installed`` after a doctor install, else ``missing``.

    ``install`` may use the network. A failure to install leaves the state ``missing``.
    """
    connection = duckdb.connect()
    try:
        if _load(connection):
            return "loaded"
        if not install:
            return "missing"
        try:
            connection.execute("INSTALL fts")
        except duckdb.Error:
            return "missing"
        return "installed" if _load(connection) else "missing"
    finally:
        connection.close()


def doctor_lines(*, install: bool = False) -> tuple[str, ...]:
    """Storage lines for ``koku doctor``: the ``fts`` state first, then migration snapshots."""
    fts = fts_state(install=install)
    detail = {
        "loaded": "fts extension is loaded",
        "installed": "fts extension was installed",
        "missing": "fts extension is not installed",
    }[fts]
    return (
        f"fts: {fts} ({detail})",
        "snapshot before migration: built (snapshots/ beside the file; they follow it through "
        "moves, rotations and purges)",
    )


def _load(connection: duckdb.DuckDBPyConnection) -> bool:
    try:
        connection.execute("LOAD fts")
    except duckdb.Error:
        return False
    return True
