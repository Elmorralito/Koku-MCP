"""CLI for behavioral memory (docs/v2/05-contracts.md §3).

Commands: sources, ingest, pointers, recall, memory status / verify / forget.

Opt-in, ingest, pointer runs and forgetting exist only here, never as MCP tools (ADR-061).

Sensitivity handling: ``recall`` and ``pointers list`` print redacted user content to the
terminal of the user who asked; nothing is logged.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path

from koku.cli.progress import StageProgress
from koku.engine.client import Client
from koku.engine.errors import EngineError
from koku.engine.service import Engine

COMMANDS = ("sources", "ingest", "pointers", "recall", "memory")
PHRASES = {
    "CTX-MEM-101": "no source is opted in; run `koku sources enable claude-code` (or cursor)",
    "CTX-MEM-102": "the question is empty",
    "CTX-MEM-103": "unknown source; use claude-code or cursor",
    "CTX-MEM-104": "unknown kind (pointer, preference, episode, turn) or a date that is not "
    "YYYY-MM-DD, an ISO time or 30d/4w/6m/1y",
}


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add the memory commands to the top-level parser."""
    sources = sub.add_parser("sources", help="opt sources in or out for this environment")
    sources.add_argument("sources_command", choices=["list", "enable", "disable"])
    sources.add_argument("source", nargs="?", default="")
    sources.add_argument("--root", default=".")
    sources.add_argument("--forget", action="store_true", help="disable: delete its rows too")
    ingest = sub.add_parser("ingest", help="read opted-in sources now")
    ingest.add_argument("--source", default="")
    ingest.add_argument("--root", default=".")
    ingest.add_argument("--no-pointers", action="store_true")
    ingest.add_argument("--quiet", "-q", action="store_true", help="suppress stage notes and bars")
    pointers = sub.add_parser("pointers", help="run or list background pointers")
    pointers.add_argument("pointers_command", choices=["run", "list"])
    pointers.add_argument("--kind", default="")
    pointers.add_argument("--topic", default="")
    pointers.add_argument("--history", action="store_true")
    pointers.add_argument("--max-tokens", type=int, default=0)
    pointers.add_argument(
        "--remote",
        action="store_true",
        help="run: let a T3a tier send public/internal episodes to Haiku (never automatic)",
    )
    pointers.add_argument("--root", default=".")
    pointers.add_argument("--json", action="store_true")
    recall = sub.add_parser("recall", help="ask your memory a question (no model)")
    recall.add_argument("question")
    recall.add_argument("--since", default="")
    recall.add_argument("--until", default="")
    recall.add_argument("--budget", type=int, default=1200)
    recall.add_argument("--kind", action="append", default=[])
    recall.add_argument("--source", action="append", default=[])
    recall.add_argument("--root", default=".")
    recall.add_argument("--json", action="store_true")
    memory = sub.add_parser("memory", help="memory status, hash verification, forgetting")
    memory.add_argument("memory_command", choices=["status", "verify", "forget"])
    memory.add_argument("node_id", nargs="?", default="")
    memory.add_argument("--reason", default="")
    memory.add_argument(
        "--yes", action="store_true", help="forget without asking (it cannot be undone)"
    )
    memory.add_argument("--limit", type=int, default=200)
    memory.add_argument("--root", default=".")


def run(client: Client, parsed: argparse.Namespace) -> int:
    """Dispatch one memory command."""
    env_id = client.resolve(Path(parsed.root).resolve())
    if env_id is None:
        raise EngineError("CTX-ENV-001")
    try:
        handler = {
            "sources": _sources,
            "ingest": _ingest,
            "pointers": _pointers,
            "recall": _recall,
            "memory": _memory,
        }[parsed.command]
        return handler(client, env_id, parsed)
    except EngineError as exc:
        phrase = PHRASES.get(exc.code)
        if phrase is None:
            raise
        sys.stderr.write(f"koku: {exc.code} {phrase}\n")
        return 2


def _sources(client: Client, env_id: str, parsed: argparse.Namespace) -> int:
    if parsed.sources_command == "list":
        body = client.memory_status(env_id)
        sources = body.get("sources")
        known = sources if isinstance(sources, Mapping) else {}
        for name in ("claude_code", "cursor", "gemini_cli", "copilot_cli", "antigravity"):
            state = known.get(name)
            enabled = isinstance(state, Mapping) and state.get("enabled") is True
            since = state.get("opted_in_at") if isinstance(state, Mapping) else None
            sys.stdout.write(
                f"{name}: {'enabled' if enabled else 'off'}"
                f"{f' (since {since})' if enabled and since else ''}\n"
            )
        return 0
    if not parsed.source:
        sys.stderr.write("koku: name a source: claude-code or cursor\n")
        return 2
    enabled = parsed.sources_command == "enable"
    body = client.memory_sources(env_id, parsed.source, enabled=enabled, forget=parsed.forget)
    sys.stdout.write(f"{body.get('source')}: {'enabled' if enabled else 'disabled'}")
    if body.get("rows_dropped"):
        sys.stdout.write(f", {body.get('rows_dropped')} turns deleted")
    sys.stdout.write("\n")
    if enabled:
        sys.stdout.write(
            "only sessions whose folder is inside this environment's root are read; text is "
            "redacted before it is stored. Run `koku ingest` to read now.\n"
        )
    return 0


def _ingest(client: Client, env_id: str, parsed: argparse.Namespace) -> int:
    quiet = bool(getattr(parsed, "quiet", False))
    prog = StageProgress(None if quiet else sys.stderr)
    body: Mapping[str, object]
    if isinstance(client, Engine):
        on_stage, on_embed, finish_embed = prog.memory_cycle_callbacks()
        try:
            body = client.memory_cycle(
                env_id,
                source=parsed.source,
                pointers=not parsed.no_pointers,
                on_stage=on_stage,
                on_embed_progress=on_embed,
            )
        finally:
            finish_embed()
    else:
        prog.note("koku: running memory cycle via engine...")
        body = client.memory_cycle(env_id, source=parsed.source, pointers=not parsed.no_pointers)
    sys.stdout.write(json.dumps(body, indent=2, sort_keys=True, default=str) + "\n")
    return 0


def _pointers(client: Client, env_id: str, parsed: argparse.Namespace) -> int:
    if parsed.pointers_command == "run":
        body = client.pointers_run(env_id, parsed.max_tokens, remote=parsed.remote)
        sys.stdout.write(json.dumps(body, indent=2, sort_keys=True) + "\n")
        return 0
    body = client.memory_pointers(env_id, parsed.kind, parsed.topic, 4000, parsed.history)
    return _print_nodes(body, as_json=parsed.json)


def _recall(client: Client, env_id: str, parsed: argparse.Namespace) -> int:
    body = client.memory_recall(
        env_id,
        parsed.question,
        parsed.budget,
        parsed.since,
        parsed.until,
        parsed.kind,
        parsed.source,
    )
    return _print_nodes(body, as_json=parsed.json)


def _memory(client: Client, env_id: str, parsed: argparse.Namespace) -> int:
    if parsed.memory_command == "status":
        body = client.memory_status(env_id)
    elif parsed.memory_command == "verify":
        body = client.memory_verify(env_id, parsed.limit)
    else:
        if not parsed.node_id:
            sys.stderr.write("koku: memory forget needs a node id (TU-, EP-, SE-, PT-, PF-)\n")
            return 2
        if not parsed.yes:
            refused = _confirm_forget(parsed.node_id)
            if refused:
                return refused
        body = client.memory_forget(env_id, parsed.node_id, parsed.reason)
    sys.stdout.write(json.dumps(body, indent=2, sort_keys=True, default=str) + "\n")
    return 0


def _confirm_forget(node_id: str) -> int:
    """0 when the person re-typed ``node_id``, else the exit code for a refusal.

    legacy-item: forgetting is irreversible, so it needs an explicit confirmation.
    """
    if not sys.stdin.isatty():
        sys.stderr.write(
            "koku: not forgotten: forgetting cannot be undone; confirm in a terminal, "
            "or pass --yes\n"
        )
        return 2
    sys.stderr.write(
        f"Forget {node_id}? Its words, vectors and the pointers that cite it go for good, and its "
        "source is not read back in. This cannot be undone.\n"
    )
    if input("Type the id to confirm: ").strip() != node_id:
        sys.stderr.write("koku: not forgotten\n")
        return 1
    return 0


def _print_nodes(body: Mapping[str, object], *, as_json: bool) -> int:
    if as_json:
        sys.stdout.write(json.dumps(body, indent=2, sort_keys=True, default=str) + "\n")
        return 0
    nodes = body.get("nodes")
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, Mapping):
            continue
        evidence = node.get("evidence")
        cite = f"  ⟵ {', '.join(map(str, evidence))}" if isinstance(evidence, list) else ""
        indent = "    " if node.get("evidence_of") else ""
        status = node.get("status")
        state = (
            f"  [{status} until {node.get('valid_to')}]" if status not in (None, "active") else ""
        )
        sys.stdout.write(
            f"{indent}{node.get('id')}  {node.get('kind')}  {node.get('at') or ''}  "
            f"{node.get('source') or ''}{state}\n{indent}  {node.get('text')}{cite}\n"
        )
    verdict = body.get("sufficiency")
    if isinstance(verdict, Mapping):
        sys.stdout.write(f"sufficiency: {verdict.get('verdict')}\n")
    return 0
