"""Read a remote object through a connector: its change signal, then its text (ADR-051).

Sensitivity handling: answers from a connector are user content. The signal is a short token
kept in the asset row; the text is mined or discarded and is never logged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from koku.resolvers.spec import Anchor, ConnectorSpec

#: Where a connector's answer keeps text, in the order a reader meets it.
_TEXT_KEYS = (
    "text",
    "title",
    "summary",
    "description",
    "body",
    "storage",
    "value",
    "content",
    "comments",
    "messages",
    "message",
)


class RemoteError(Exception):
    """A connector call failed.

    ``code`` is ``CTX-RES-050`` (unreachable), ``-051`` (limit) or ``CTX-SEC-062`` (the connector
    is a model or an agent, ADR-066).
    """

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class Caller(Protocol):
    """A connection to the user's connector. ``call`` returns the decoded answer."""

    def call(self, tool: str, arguments: Mapping[str, object]) -> object:
        """Run one tool of the connector. Raises :class:`RemoteError` on failure."""
        ...

    def close(self) -> None:
        """Stop the connector."""
        ...


class Adapter:
    """One scheme's reads, counting the calls it made (G4 compares them with the signals)."""

    def __init__(
        self, spec: ConnectorSpec, caller: Caller, extra: Mapping[str, object] | None = None
    ) -> None:
        self._spec = spec
        self._caller = caller
        self._extra = dict(extra or {})
        self._seen: dict[str, object] = {}
        self.api_calls_used = 0

    def _fetch(self, anchor: Anchor) -> object:
        parts = anchor.parts
        arguments: dict[str, object] = dict(self._extra)
        for name, template in self._spec.arguments.items():
            try:
                arguments[name] = template.format(**parts)
            except KeyError:
                raise RemoteError("CTX-RES-050") from None
        self.api_calls_used += 1
        return self._caller.call(self._spec.tool, arguments)

    def change_signal(self, anchor: Anchor) -> str:
        """The token that changes when the object does; one connector call."""
        answer = self._fetch(anchor)
        found = self._signal_in(answer)
        self._seen[anchor.key] = answer  # a replay of this anchor right after costs no call
        return found

    def replay(self, anchor: Anchor) -> tuple[str, str]:
        """The object's signal and its text as markdown, from one connector call or none."""
        answer = self._seen.pop(anchor.key, None)
        if answer is None:
            answer = self._fetch(anchor)
        found = self._signal_in(answer)
        chunks = [text for path in self._spec.content if (text := flatten(dig(answer, path)))]
        if not chunks:
            raise RemoteError("CTX-RES-050")
        first, *rest = chunks
        return found, "\n\n".join([f"# {first.splitlines()[0]}", *rest])

    def _signal_in(self, answer: object) -> str:
        found = [
            str(value) for path in self._spec.signal if (value := dig(answer, path)) is not None
        ]
        if not found:
            raise RemoteError("CTX-RES-050")
        return "|".join(found)


def dig(value: object, path: str) -> object | None:
    """``a.b.0.c`` into nested dicts and lists; a negative number counts from the end."""
    current = value
    for part in path.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
        if current is None:
            return None
    return current


def flatten(value: object) -> str:
    """The prose in a connector's answer: strings, and the text of nested documents."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n\n".join(item for item in (flatten(part) for part in value) if item)
    if isinstance(value, dict):
        own = value.get("text")
        if isinstance(own, str):
            return own.strip()
        return "\n".join(
            item for key in _TEXT_KEYS if key in value and (item := flatten(value[key]))
        )
    return ""
