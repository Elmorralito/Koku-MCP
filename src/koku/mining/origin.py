"""Where the operating system says a file came from (ADR-053; docs/v1/03 ext. 5 ``origin``).

A browser or mail client leaves a note on a file it saved: macOS writes the
``com.apple.metadata:kMDItemWhereFroms`` extended attribute, Windows an NTFS stream called
``Zone.Identifier``, and Linux desktops the ``user.xdg.origin.url`` attribute. Reading it is
opt-in (``extensions: [provenance]`` in ``.koku/config.yaml``) because a download address is
personal data. Only the scheme, host and path are kept: a query string or a user name in the
address can hold a token, so it is dropped before anything is stored. Nothing is logged.

The note is a hint a downloader wrote, not a signature: whoever saved the file, or any program
that can write attributes, can set it. It names an origin; it does not prove one.
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

_TIMEOUT_S = 5.0
_MAX_BYTES = 64 * 1024
_WHERE_FROMS = "com.apple.metadata:kMDItemWhereFroms"
_DOWNLOADED = "com.apple.metadata:kMDItemDownloadedDate"
_STREAM = ":Zone.Identifier"
_XDG_URL = "user.xdg.origin.url"
_XDG_REFERRER = "user.xdg.referrer.url"
_WEB = {"http", "https", "ftp", "ftps", "sftp", "file"}


@dataclass(frozen=True, slots=True)
class Origin:
    """A file's download origin, addresses already stripped of query and credentials."""

    download_url: str
    referrer: str = ""
    downloaded_at: datetime | None = None

    @property
    def host(self) -> str:
        """The host of the download address, lower case; empty when it has none."""
        return (urlsplit(self.download_url).hostname or "").casefold()

    @property
    def key(self) -> str:
        """A stable ``asserted_by`` key for the host: ``example.com`` becomes ``example-com``."""
        return re.sub(r"[^a-z0-9]+", "-", self.host).strip("-")

    def as_record(self) -> dict[str, str]:
        """What is stored in the asset's ``origin`` column."""
        record = {"download_url": self.download_url}
        if self.referrer:
            record["referrer"] = self.referrer
        if self.downloaded_at is not None:
            record["downloaded_at"] = self.downloaded_at.astimezone(UTC).isoformat()
        return record


def clean_url(value: str) -> str:
    """``value`` without credentials, query or fragment; empty if it is not a web address."""
    text = value.strip()
    if not text or len(text) > 2048:
        return ""
    try:
        parts = urlsplit(text)
        host = parts.hostname or ""
    except ValueError:
        return ""
    if parts.scheme.casefold() not in _WEB or not (host or parts.scheme == "file"):
        return ""
    netloc = host.casefold() + (f":{parts.port}" if parts.port else "")
    return f"{parts.scheme.casefold()}://{netloc}{parts.path}"


def parse_where_froms(data: bytes) -> list[str]:
    """The addresses in a ``kMDItemWhereFroms`` property list: the download, then the referrer."""
    try:
        loaded = plistlib.loads(data)
    except (plistlib.InvalidFileException, ValueError, OSError):
        return []
    return (
        [str(item) for item in loaded if isinstance(item, str)] if isinstance(loaded, list) else []
    )


def parse_downloaded(data: bytes) -> datetime | None:
    """The first date in a ``kMDItemDownloadedDate`` property list, as UTC."""
    try:
        loaded = plistlib.loads(data)
    except (plistlib.InvalidFileException, ValueError, OSError):
        return None
    first = loaded[0] if isinstance(loaded, list) and loaded else None
    if not isinstance(first, datetime):
        return None
    return first.replace(tzinfo=UTC) if first.tzinfo is None else first.astimezone(UTC)


def parse_zone_identifier(text: str) -> Origin | None:
    """An origin from a Windows ``Zone.Identifier`` stream (``HostUrl`` and ``ReferrerUrl``)."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        name, _, value = line.partition("=")
        fields.setdefault(name.strip().casefold(), value.strip())
    url = clean_url(fields.get("hosturl", ""))
    if not url:
        return None
    return Origin(url, clean_url(fields.get("referrerurl", "")))


def from_addresses(urls: list[str], downloaded_at: datetime | None = None) -> Origin | None:
    """An origin from addresses where the first is the download and the second the referrer."""
    cleaned = [clean_url(url) for url in urls]
    if not cleaned or not cleaned[0]:
        return None
    return Origin(cleaned[0], cleaned[1] if len(cleaned) > 1 else "", downloaded_at)


def read_origin(path: Path, *, platform: str | None = None) -> Origin | None:
    """The origin the operating system recorded for ``path``, or ``None``.

    Any failure (no attribute, an unsupported file system, a missing tool) is ``None``: the
    absence of a note says nothing about the file.
    """
    system = platform if platform is not None else sys.platform
    try:
        if system == "darwin":
            return _darwin(path)
        if system.startswith("win"):
            return _windows(path)
        return _linux(path)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _darwin(path: Path) -> Origin | None:
    where = _xattr(path, _WHERE_FROMS)
    if where is None:
        return None
    when = _xattr(path, _DOWNLOADED)
    return from_addresses(parse_where_froms(where), parse_downloaded(when) if when else None)


def _xattr(path: Path, name: str) -> bytes | None:
    """One extended attribute through the ``xattr`` tool, which every macOS has."""
    done = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["/usr/bin/xattr", "-px", name, str(path)],
        capture_output=True,
        timeout=_TIMEOUT_S,
        check=False,
    )
    if done.returncode != 0:
        return None
    hexed = "".join(done.stdout.decode("ascii", errors="ignore").split())
    if not hexed or len(hexed) > 2 * _MAX_BYTES:
        return None
    return bytes.fromhex(hexed)


def _windows(path: Path) -> Origin | None:
    with open(str(path) + _STREAM, encoding="utf-8", errors="replace") as stream:
        return parse_zone_identifier(stream.read(_MAX_BYTES))


def _linux(path: Path) -> Origin | None:
    getter = getattr(os, "getxattr", None)
    if getter is None:
        return None
    try:
        url = bytes(getter(path, _XDG_URL)).decode("utf-8", errors="replace")
    except OSError:
        return None
    try:
        referrer = bytes(getter(path, _XDG_REFERRER)).decode("utf-8", errors="replace")
    except OSError:
        referrer = ""
    return from_addresses([url, referrer])
