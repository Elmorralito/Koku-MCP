"""``koku up [root]``: one-command project onboarding and day-to-day bootstrap.

Replaces the 5-step manual flow (``setup`` → ``sources enable`` → ``mine`` → ``ingest`` →
``sync-hosts``) with one idempotent command:

1. Registers or reuses the encrypted environment for ``root`` (warns if ``root`` is a multi-repo
   parent folder like ``~/Projects``).
2. Auto-detects installed agent CLIs/hosts and opts in their session sources.
3. Runs an initial combined bootstrap pass (files + sessions + T0 pointers + embeddings).
4. Syncs MCP host configurations for detected hosts with loopback HTTP MCP.
5. Reports how many teaching questions await review in ``koku teach`` / ``koku deck``.

Sensitivity handling: prints counts, host names, and environment IDs only; never logs or prints
bearer tokens or user text.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from koku.cli.common import fail, open_client
from koku.cli.progress import StageProgress, follow
from koku.engine import hosts as host_sync
from koku.engine.errors import EngineError
from koku.engine.hosts import ALL_HOSTS, host_config_paths
from koku.engine.service import Engine

COMMANDS = ("up",)
DEFAULT_HTTP_URL = "http://127.0.0.1:41900/mcp"

_HOST_TO_SOURCE: dict[str, str] = {
    "claude_code": "claude_code",
    "cursor": "cursor",
    "gemini_cli": "gemini_cli",
    "copilot": "copilot_cli",
    "antigravity": "antigravity",
}


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the ``koku up`` subcommand."""
    up = sub.add_parser(
        "up",
        help="One-command setup: register root, enable detected sources, index, and sync hosts",
    )
    up.add_argument("root", nargs="?", default=".", help="Project root folder (default: .)")
    up.add_argument("--domain", default="general")
    up.add_argument("--sensitivity", default="internal")
    up.add_argument(
        "--sources",
        default="",
        help="Comma-separated sources to enable (default: auto-detect installed hosts)",
    )
    up.add_argument("--no-sources", action="store_true", help="Skip enabling session sources")
    up.add_argument("--no-index", action="store_true", help="Skip initial file + session indexing")
    up.add_argument("--no-sync", action="store_true", help="Skip syncing MCP host configs")
    up.add_argument(
        "--http-url",
        default=DEFAULT_HTTP_URL,
        help=f"Loopback HTTP MCP URL for HTTP hosts (default: {DEFAULT_HTTP_URL})",
    )
    up.add_argument("--home", default=None, help="Override home directory for host detection/sync")
    up.add_argument("--quiet", "-q", action="store_true", help="Suppress stage notes and bars")
    up.add_argument("--json", action="store_true", help="Print machine-readable JSON summary")


def detect_hosts(*, home: Path | None = None) -> list[str]:
    """Return supported host ids whose CLI or config directory is present on this machine."""
    root = Path(home) if home is not None else Path.home()
    paths = host_config_paths(home=root)
    detected: list[str] = []
    checks: dict[str, bool] = {
        "claude_code": paths["claude_code"].is_file()
        or (root / ".claude").is_dir()
        or shutil.which("claude") is not None,
        "cursor": paths["cursor"].is_file()
        or (root / ".cursor").is_dir()
        or shutil.which("cursor") is not None
        or shutil.which("cursor-agent") is not None,
        "gemini_cli": paths["gemini_cli"].is_file()
        or (root / ".gemini").is_dir()
        or shutil.which("gemini") is not None,
        "antigravity": paths["antigravity"].is_file()
        or (root / ".gemini" / "antigravity").is_dir(),
        "copilot": paths["copilot"].is_file()
        or (root / ".copilot").is_dir()
        or shutil.which("copilot") is not None,
    }
    for host in ALL_HOSTS:
        if checks.get(host):
            detected.append(host)
    return detected


def _nested_git_repos(root: Path) -> int:
    """Count immediate child directories that are git work trees (parent-folder warning)."""
    if (root / ".git").exists():
        return 0
    count = 0
    try:
        for child in root.iterdir():
            if child.is_dir() and not child.name.startswith(".") and (child / ".git").exists():
                count += 1
                if count >= 2:
                    return count
    except OSError:
        return 0
    return count


def run(parsed: argparse.Namespace) -> int:  # noqa: PLR0912, PLR0915
    """Execute ``koku up``."""
    root = Path(parsed.root).expanduser().resolve()
    home = Path(parsed.home).expanduser().resolve() if parsed.home else None
    warnings: list[str] = []
    if _nested_git_repos(root) >= 2:
        warnings.append(
            "root contains multiple nested git repositories; registering per-repo roots is "
            "recommended to avoid mixing unrelated projects"
        )

    detected = detect_hosts(home=home)
    if parsed.no_sources:
        sources_to_enable: list[str] = []
    elif parsed.sources:
        sources_to_enable = [s.strip() for s in str(parsed.sources).split(",") if s.strip()]
    else:
        sources_to_enable = [_HOST_TO_SOURCE[h] for h in detected if h in _HOST_TO_SOURCE]

    try:
        client = open_client()
    except EngineError as exc:
        return fail(exc)

    prog = StageProgress(None if (parsed.quiet or parsed.json) else sys.stderr)
    try:
        prog.note("koku up: registering environment and enabling sources...")
        reg = client.register(root, parsed.domain, parsed.sensitivity, None)
        env_id = str(reg["env_id"])

        enabled_sources: list[str] = []
        for src in sources_to_enable:
            client.memory_sources(env_id, src, enabled=True)
            enabled_sources.append(src)

        file_counts: dict[str, object] = {}
        memory_counts: dict[str, object] = {}
        if not parsed.no_index:
            prog.note("koku up: indexing project files...")
            if not (parsed.quiet or parsed.json):
                stop = threading.Event()
                watcher = threading.Thread(
                    target=follow,
                    args=(client, env_id, stop, sys.stderr),
                    name="koku-up-mine",
                    daemon=True,
                )
                watcher.start()
                try:
                    file_counts = dict(client.refresh(env_id))
                finally:
                    stop.set()
                    watcher.join(timeout=2.0)
            else:
                file_counts = dict(client.refresh(env_id))
            if enabled_sources:
                if isinstance(client, Engine):
                    on_stage, on_embed, finish_embed = prog.memory_cycle_callbacks()
                    try:
                        memory_counts = dict(
                            client.memory_cycle(
                                env_id,
                                on_stage=on_stage,
                                on_embed_progress=on_embed,
                            )
                        )
                    finally:
                        finish_embed()
                else:
                    prog.note("koku: running memory cycle via engine...")
                    memory_counts = dict(client.memory_cycle(env_id))

        synced_hosts: list[str] = []
        if not parsed.no_sync and detected:
            prog.note("koku up: syncing MCP host configs...")
            minted: dict[str, str] = {}
            for host in detected:
                registered = client.register_agent(
                    host,
                    display_name=host.replace("_", " ").title(),
                    host_kind=host,
                )
                raw_token = registered.get("token")
                if isinstance(raw_token, str) and raw_token:
                    minted[host] = raw_token
            sync_res = host_sync.sync_hosts(
                tokens=minted,
                http_url=str(parsed.http_url),
                hosts=detected,
                home=home,
                check_only=False,
            )
            raw_checked = sync_res.get("checked")
            if isinstance(raw_checked, Sequence) and not isinstance(raw_checked, str):
                synced_hosts = [str(h) for h in raw_checked]

        candidates = client.teach_candidates(env_id, 5)
        cand_items = candidates.get("candidates")
        pending_questions = len(cand_items) if isinstance(cand_items, list) else 0
    except EngineError as exc:
        return fail(exc)
    finally:
        if isinstance(client, Engine):
            client.close()

    summary: dict[str, object] = {
        "env_id": env_id,
        "detected_hosts": detected,
        "enabled_sources": enabled_sources,
        "synced_hosts": synced_hosts,
        "files_mined": file_counts.get("mined", 0),
        "statements": file_counts.get("statements", 0),
        "memory_indexed": bool(memory_counts),
        "pending_teach_questions": pending_questions,
        "warnings": warnings,
    }
    if parsed.json:
        sys.stdout.write(json.dumps(summary, sort_keys=True) + "\n")
        return 0

    for warn in warnings:
        sys.stderr.write(f"koku up: warning: {warn}\n")
    sys.stdout.write(f"env_id: {env_id}\n")
    sys.stdout.write(f"sources enabled: {', '.join(enabled_sources) or 'none'}\n")
    sys.stdout.write(f"hosts synced: {', '.join(synced_hosts) or 'none'}\n")
    if not parsed.no_index:
        sys.stdout.write(
            f"indexed: {summary['files_mined']} files mined, {summary['statements']} statements\n"
        )
    if pending_questions:
        teach_cmd = "koku teach" if root == Path.cwd().resolve() else f"koku teach --root {root}"
        sys.stdout.write(
            f"onboarding questions ready: {pending_questions} (run `{teach_cmd}` or `koku deck`)\n"
        )
    sys.stdout.write("next: leave `koku engine` running (or install via `koku service install`)\n")
    return 0
