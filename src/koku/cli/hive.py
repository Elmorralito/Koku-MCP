"""CLI subcommands for M2-M4 hive workflows: ``koku learn``, ``koku sync-hosts``, ``koku deck``.

Imports only CLI helpers, engine facades, and stdlib (zero direct ``koku.storage`` or
``koku.memory`` imports — verified by ``tests/test_services.py``).

Sensitivity handling: ``learn`` outputs node/tx IDs and counts only; ``sync-hosts`` writes
bearer tokens only to user-local host config files (mode 0600 on POSIX) and never prints raw
tokens to stdout/stderr.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
import webbrowser
from pathlib import Path
from types import FrameType

from koku.cli.common import fail, local_engine, open_client
from koku.cli.ui_server import FlightDeckServer
from koku.engine import daemon
from koku.engine import hosts as host_sync
from koku.engine.client import SocketClient
from koku.engine.errors import EngineError
from koku.engine.paths import socket_path
from koku.engine.service import Engine

COMMANDS: tuple[str, ...] = ("learn", "sync-hosts", "deck")
DEFAULT_HTTP_URL = "http://127.0.0.1:41900/mcp"


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``learn``, ``sync-hosts``, and ``deck`` subparsers."""
    learn_p = sub.add_parser("learn", help="Proactively teach koku a standing fact or preference")
    learn_p.add_argument("summary", help="Concise standing fact or preference (<= 280 chars)")
    learn_p.add_argument("--detail", default="", help="Optional supporting detail (<= 2000 chars)")
    learn_p.add_argument("--vault", default="brain", help="Target vault id (default: brain)")
    learn_p.add_argument(
        "--kind",
        default="domain_fact",
        choices=["domain_fact", "preference", "decision", "correction", "open_thread"],
    )
    learn_p.add_argument(
        "--sensitivity",
        default="internal",
        choices=["internal", "confidential", "personal"],
    )

    sync_p = sub.add_parser(
        "sync-hosts", help="Sync or verify koku MCP config across all 5 supported local hosts"
    )
    sync_p.add_argument(
        "--hosts",
        nargs="+",
        choices=list(host_sync.ALL_HOSTS),
        default=list(host_sync.ALL_HOSTS),
        help="Subset of hosts to sync (default: all 5)",
    )
    sync_p.add_argument("--http-url", default=DEFAULT_HTTP_URL, help="Loopback Streamable HTTP URL")
    sync_p.add_argument("--home", default="", help="Override user home directory")
    sync_p.add_argument("--check", action="store_true", help="Drift check only (no writes)")
    sync_p.add_argument("--uninstall", action="store_true", help="Remove only koku entries")

    deck_p = sub.add_parser("deck", help="Launch the Intelligent Workspace Flight Deck UI")
    deck_p.add_argument("--port", type=int, default=0, help="Local 127.0.0.1 port (0 = random)")
    deck_p.add_argument("--no-browser", action="store_true", help="Do not auto-open the browser")
    deck_p.add_argument(
        "--once",
        action="store_true",
        help="Start, print launch URL, and exit immediately (smoke/check mode)",
    )


def run(parsed: argparse.Namespace) -> int:
    """Dispatch ``learn``, ``sync-hosts``, or ``deck``."""
    if parsed.command == "learn":
        return _run_learn(parsed)
    if parsed.command == "sync-hosts":
        return _run_sync_hosts(parsed)
    if parsed.command == "deck":
        return _run_deck(parsed)
    return 2


def _run_learn(parsed: argparse.Namespace) -> int:
    try:
        client = open_client()
    except EngineError as exc:
        return fail(exc)
    try:
        res = client.learn(
            str(parsed.vault),
            summary=str(parsed.summary),
            detail=str(parsed.detail),
            kind=str(parsed.kind),
            sensitivity=str(parsed.sensitivity),
        )
    except EngineError as exc:
        return fail(exc)
    finally:
        if isinstance(client, Engine):
            client.close()
    sys.stdout.write(json.dumps(res, sort_keys=True) + "\n")
    return 0


def _extract_existing_tokens(hosts: list[str], home: Path | None) -> dict[str, str]:
    paths = host_sync.host_config_paths(home=home)
    tokens: dict[str, str] = {}
    for host in hosts:
        cfg_path = paths.get(host)
        if cfg_path is None or not cfg_path.is_file():
            continue
        try:
            doc = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        servers = doc.get("mcpServers")
        if not isinstance(servers, dict):
            continue
        entry = servers.get("koku")
        if not isinstance(entry, dict):
            continue
        env = entry.get("env")
        if isinstance(env, dict) and isinstance(env.get("KOKU_AGENT_TOKEN"), str):
            tokens[host] = env["KOKU_AGENT_TOKEN"]
            continue
        headers = entry.get("headers")
        if isinstance(headers, dict) and isinstance(headers.get("Authorization"), str):
            auth = headers["Authorization"]
            if auth.lower().startswith("bearer "):
                tokens[host] = auth[7:].strip()
    return tokens


def _run_sync_hosts(parsed: argparse.Namespace) -> int:
    home = Path(parsed.home) if parsed.home else None
    hosts = list(parsed.hosts)
    if parsed.uninstall:
        res = host_sync.uninstall_hosts(hosts=hosts, home=home)
        sys.stdout.write(json.dumps(res, sort_keys=True) + "\n")
        return 0
    if parsed.check:
        tokens = _extract_existing_tokens(hosts, home)
        res = host_sync.sync_hosts(
            tokens=tokens,
            http_url=str(parsed.http_url),
            hosts=hosts,
            home=home,
            check_only=True,
        )
        sys.stdout.write(json.dumps(res, sort_keys=True) + "\n")
        return 0 if bool(res["ok"]) else 1

    try:
        client = open_client()
    except EngineError as exc:
        return fail(exc)
    try:
        minted: dict[str, str] = {}
        for host in hosts:
            registered = client.register_agent(
                host,
                display_name=host.replace("_", " ").title(),
                host_kind=host,
            )
            raw_token = registered.get("token")
            if isinstance(raw_token, str) and raw_token:
                minted[host] = raw_token
        res = host_sync.sync_hosts(
            tokens=minted,
            http_url=str(parsed.http_url),
            hosts=hosts,
            home=home,
            check_only=False,
        )
    except EngineError as exc:
        return fail(exc)
    finally:
        if isinstance(client, Engine):
            client.close()
    sys.stdout.write(json.dumps(res, sort_keys=True) + "\n")
    return 0 if bool(res["ok"]) else 1


def _run_deck(parsed: argparse.Namespace) -> int:
    if daemon.socket_answers(socket_path()):
        try:
            res = SocketClient(socket_path()).deck_url(port=int(parsed.port))
        except EngineError as exc:
            return fail(exc)
        url = str(res.get("url") or "")
        if not url:
            return fail(EngineError("CTX-IPC-001"))
        sys.stdout.write(f"koku deck: {url}\n")
        sys.stdout.flush()
        if not parsed.no_browser and not parsed.once:
            webbrowser.open(url)
        return 0
    try:
        engine = local_engine()
    except EngineError as exc:
        return fail(exc)
    srv = FlightDeckServer(engine, port=int(parsed.port))
    stop = threading.Event()

    def _stop(_signum: int, _frame: FrameType | None) -> None:
        stop.set()

    srv.start()
    try:
        sys.stdout.write(f"koku deck: {srv.launch_url}\n")
        sys.stdout.flush()
        if not parsed.no_browser and not parsed.once:
            webbrowser.open(srv.launch_url)
        if not parsed.once:
            signal.signal(signal.SIGINT, _stop)
            signal.signal(signal.SIGTERM, _stop)
            while not stop.is_set():
                stop.wait(timeout=0.5)
    finally:
        srv.close()
        engine.close()
    return 0
