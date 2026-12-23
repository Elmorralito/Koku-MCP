"""Engine failures. The message is a code and nothing else: no paths, text or keys."""

from __future__ import annotations


class EngineError(Exception):
    """A failed engine call. ``code`` is the only text."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)
