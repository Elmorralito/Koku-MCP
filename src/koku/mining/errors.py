"""Mining failures. The message is a stable code plus a fixed phrase, never asset text."""

from __future__ import annotations


class MiningError(Exception):
    """A T0 mining failure. ``code`` is from docs/v1/23. The message never quotes the asset."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")
