"""``koku explore``: the knowledge graph explorer in a browser.

Opens the explorer page on the same loopback-only server as ``koku teach --ui`` (127.0.0.1,
a per-launch key, Host and Origin checks, a strict CSP). The engine serves only reads to it;
a person's link or unlink goes through the teaching preview and approval.

Sensitivity handling: prints the address (with its one-time key only when no browser opens);
no node text reaches the terminal.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from koku.engine.client import Client
from koku.engine.errors import EngineError

COMMANDS = ("explore",)


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``explore`` to the top-level parser."""
    explore = sub.add_parser(
        "explore", help="see the knowledge graph in a browser: how it is built and why (ADR-071)"
    )
    explore.add_argument("--no-browser", action="store_true", help="print the address only")
    explore.add_argument("--root", default=".")


def run(client: Client, parsed: argparse.Namespace) -> int:
    """Start the explorer and wait until it stops (idle, Stop server, or Ctrl-C)."""
    env_id = client.resolve(Path(parsed.root).resolve())
    if env_id is None:
        raise EngineError("CTX-ENV-001")
    from koku.cli.teach_ui import serve  # noqa: PLC0415 - the server loads only when asked

    return serve(
        client, env_id, open_browser=not parsed.no_browser, page="/explore", name="explore"
    )
