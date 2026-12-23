"""``koku policy``: the declared policy, its audit, and the extra folders of a boundary (ADR-072).

``koku policy show`` prints what each sensitivity label allows and every other guardrail.
``koku policy audit`` prints how often each gate allowed or refused, by label and code.
``koku policy boundary list|add|remove`` manages the folders admitted besides the root, and
``koku policy retention [DAYS|default]`` this machine's retention; both on this machine only.

Sensitivity handling: prints rules, counts and folder paths. No memory text.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from koku.engine.client import Client
from koku.engine.errors import EngineError

COMMANDS = ("policy",)


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``policy`` to the top-level parser."""
    policy = sub.add_parser("policy", help="the declared privacy and guardrail policy (ADR-072)")
    verbs = policy.add_subparsers(dest="policy_command", required=True)
    verbs.add_parser("show", help="what each label allows, and every other guardrail")
    audit = verbs.add_parser("audit", help="decisions per gate, label and code (no content)")
    audit.add_argument("--days", type=int, default=30)
    boundary = verbs.add_parser("boundary", help="folders admitted besides the root, exactly")
    boundary.add_argument("op", choices=["list", "add", "remove"])
    boundary.add_argument("folder", nargs="?", default="")
    boundary.add_argument("--root", default=".")
    retention = verbs.add_parser(
        "retention", help="this machine's retention: days, 0 (off) or default"
    )
    retention.add_argument("days", nargs="?", default="", help="0, at least 30, or 'default'")
    retention.add_argument("--root", default=".")


def run(client: Client, parsed: argparse.Namespace) -> int:
    """Run one ``policy`` verb."""
    if parsed.policy_command == "show":
        _print(client.policy_show())
        return 0
    if parsed.policy_command == "audit":
        _print(client.policy_audit(parsed.days))
        return 0
    env_id = client.resolve(Path(parsed.root).resolve())
    if env_id is None:
        raise EngineError("CTX-ENV-001")
    if parsed.policy_command == "retention":
        return _retention(client, env_id, str(parsed.days))
    folder = str(Path(parsed.folder).expanduser().resolve()) if parsed.folder else ""
    if parsed.op != "list" and not folder:
        raise EngineError("CTX-QRY-002")
    _print(client.boundary(env_id, parsed.op, folder))
    if parsed.op == "add":
        sys.stdout.write(
            "note: only sessions started exactly in that folder are admitted, not its subfolders\n"
        )
    return 0


def _retention(client: Client, env_id: str, days: str) -> int:
    if days == "default":
        _print(client.retention(env_id, clear=True))
        return 0
    if days and not days.isdigit():
        raise EngineError("CTX-QRY-002")
    _print(client.retention(env_id, int(days) if days else None))
    if days and int(days) > 0:
        sys.stdout.write("note: sessions older than that are forgotten on the next cycles\n")
    return 0


def _print(body: object) -> None:
    sys.stdout.write(json.dumps(body, indent=2, sort_keys=True, default=str) + "\n")
