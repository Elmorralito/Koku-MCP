"""What a remote source is called, how to ask for it, and where to find its signal (ADR-051).

An anchor is a URI of the form ``jira://KEY``, ``confluence://PAGE_ID`` or
``slack://CHANNEL/TS``. A :class:`ConnectorSpec` says which tool of the user's connector reads
it, with which arguments, which fields of the answer are the change signal and which are the
content. The shipped specs are best effort for the usual connectors; ``connectors.yaml`` in the
engine's data directory overrides any part, because tool names and answer shapes differ between
connector versions.

Sensitivity handling: anchors name remote objects and are user content. They are not logged.
The specs hold no credentials; a connector is launched as the user's own command, and only the
environment variables the file names are passed to it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from koku.mining.secrets import looks_like_secret

_ANCHOR = re.compile(r"^(?P<scheme>[a-z][a-z0-9+.-]*)://(?P<ref>[^#?\s]+)(?:[#?].*)?$")
_MAX_BYTES = 64 * 1024
_KEYS = {"command", "env", "tool", "arguments", "signal", "content"}


@dataclass(frozen=True, slots=True)
class Anchor:
    """A remote object: its scheme and the reference after ``://``, without a fragment."""

    scheme: str
    ref: str

    @property
    def parts(self) -> dict[str, str]:
        """``ref`` plus ``channel`` and ``ts`` when the reference is ``CHANNEL/TS``."""
        found = {"ref": self.ref}
        if "/" in self.ref:
            channel, _, stamp = self.ref.partition("/")
            found.update(channel=channel, ts=stamp)
        return found

    @property
    def key(self) -> str:
        """One id per remote object, whatever fragment an asset uri carries."""
        return f"{self.scheme}://{self.ref}"

    def __repr__(self) -> str:
        return f"Anchor(scheme={self.scheme!r})"


def parse_anchor(uri: str) -> Anchor | None:
    """The anchor ``uri`` names, or ``None`` for a path or an unparsable uri."""
    found = _ANCHOR.match(uri.strip())
    if found is None or found.group("scheme") in {"file", "http", "https", "session", "me"}:
        return None
    return Anchor(found.group("scheme"), found.group("ref"))


@dataclass(frozen=True, slots=True)
class ConnectorSpec:
    """How one scheme is read through a connector's tool."""

    tool: str
    arguments: Mapping[str, str]
    signal: tuple[str, ...]
    content: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Connector:
    """A scheme's spec and the command that starts the user's connector (stdio)."""

    scheme: str
    spec: ConnectorSpec
    command: tuple[str, ...] = ()
    env: tuple[str, ...] = ()
    extra: Mapping[str, object] = field(default_factory=dict)


DEFAULTS: dict[str, ConnectorSpec] = {
    "jira": ConnectorSpec(
        tool="getJiraIssue",
        arguments={"issueIdOrKey": "{ref}"},
        signal=("fields.updated",),
        content=("fields.summary", "fields.description", "fields.comment.comments"),
    ),
    "confluence": ConnectorSpec(
        tool="getConfluencePage",
        arguments={"pageId": "{ref}"},
        signal=("version.number",),
        content=("title", "body"),
    ),
    "slack": ConnectorSpec(
        tool="slack_read_thread",
        arguments={"channel_id": "{channel}", "message_ts": "{ts}"},
        signal=("messages.0.edited.ts", "messages.-1.ts"),
        content=("messages",),
    ),
}


class ConnectorError(Exception):
    """``connectors.yaml`` is unusable. ``code`` is the only message."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def load_connectors(path: Path) -> dict[str, Connector]:
    """The connectors ``path`` configures; none when the file does not exist.

    Unknown keys, a credential-looking value, a file over 64 KiB or a connector without a
    ``command`` raise ``CTX-RES-052``: a half-read file must not run a half-configured command.
    """
    if not path.is_file():
        return {}
    try:
        if path.stat().st_size > _MAX_BYTES:
            raise ConnectorError("CTX-RES-052")
        raw: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        raise ConnectorError("CTX-RES-052") from None
    section = raw.get("connectors") if isinstance(raw, dict) else None
    if not isinstance(section, dict):
        raise ConnectorError("CTX-RES-052")
    return {str(name): _connector(str(name), item) for name, item in section.items()}


def _connector(scheme: str, item: object) -> Connector:
    if not isinstance(item, dict) or set(item) - _KEYS:
        raise ConnectorError("CTX-RES-052")
    command = _strings(item.get("command"))
    if not command:
        raise ConnectorError("CTX-RES-052")
    base = DEFAULTS.get(scheme)
    arguments = item.get("arguments", {})
    if not isinstance(arguments, dict):
        raise ConnectorError("CTX-RES-052")
    tool = item.get("tool", base.tool if base else None)
    signal = _strings(item["signal"]) if "signal" in item else (base.signal if base else ())
    content = _strings(item["content"]) if "content" in item else (base.content if base else ())
    if not isinstance(tool, str) or not signal or not content:
        raise ConnectorError("CTX-RES-052")
    template = dict(base.arguments) if base else {}
    fixed = {str(key): str(value) for key, value in arguments.items()}
    texts = [tool, *command, *signal, *content, *fixed.values()]
    if any(looks_like_secret(text) for text in texts):
        raise ConnectorError("CTX-RES-052")
    return Connector(
        scheme=scheme,
        spec=ConnectorSpec(tool=tool, arguments=template, signal=signal, content=content),
        command=command,
        env=_strings(item.get("env")),
        extra=fixed,
    )


def _strings(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ConnectorError("CTX-RES-052")
    return tuple(value)
