"""The shape every repository shares (ADR-068, PR 13)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from koku.storage.environment import EnvironmentFile


class Repository:
    """Reads and writes of some tables of one open environment file.

    A repository holds the :class:`~koku.storage.environment.EnvironmentFile` and nothing
    else: every query goes through ``env.execute`` and every multi-statement write through
    ``env.transaction()``, so a caller's open transaction is joined, never nested.
    """

    __slots__ = ("env",)

    def __init__(self, env: EnvironmentFile) -> None:
        self.env = env
