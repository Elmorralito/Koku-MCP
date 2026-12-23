"""``koku teach``: the manual teaching loop and its one-shot commands (ADR-069).

    koku teach                       ask, one candidate at a time, in this terminal
    koku teach --ui                  the same in a local browser page (ADR-069 D7)
    koku teach candidates            what a session would ask about
    koku teach explain ID            a node's trust, chain, history and notes
    koku teach ACTION ID [options]   preview, confirm, apply (correct, confirm, add, ...)
    koku teach undo TX-…             undo one action
    koku teach log [--node ID]       the audit log

Every write shows the exact change first and applies only after the person types ``y`` (or
passes ``--yes``). The rules live in the engine; this module only collects the answer.

Sensitivity handling: prints redacted node text to the terminal of the person who asked;
nothing is logged.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from koku.contracts.teaching import fill, render_changes
from koku.engine.client import Client
from koku.engine.errors import EngineError

COMMANDS = ("teach",)
ACTIONS = (
    "correct",
    "confirm",
    "add",
    "deactivate",
    "reactivate",
    "relabel",
    "merge",
    "annotate",
    "keep_both",
    "link",
    "unlink",
    "skip",
)
PHRASES = {
    "CTX-TCH-090": "that action does not apply to this node in its current state",
    "CTX-TCH-091": "the text is empty, over 280 characters, unchanged, or holds something that "
    "looks like a secret or personal data; rephrase it",
    "CTX-TCH-092": "cite turns that exist (--evidence TU-…) or mark it your own words (--asserted)",
    "CTX-TCH-093": "the node changed since you looked; run the command again",
    "CTX-TCH-094": "cannot undo: already undone, not undoable, or a later change touched the node",
    "CTX-TCH-096": "a label can only be raised (internal → confidential → personal)",
    "CTX-TCH-097": "a sealed node accepts only undo and unlink; `koku memory forget` removes it",
    "CTX-QRY-001": "no node with that id",
    "CTX-QRY-002": "name the node: koku teach ACTION ID (or TX-… for undo)",
}


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``teach`` to the top-level parser."""
    teach = sub.add_parser("teach", help="correct and confirm what koku remembers (ADR-069)")
    teach.add_argument(
        "teach_command",
        nargs="?",
        default="",
        choices=["", "candidates", "explain", "log", "undo", *ACTIONS],
    )
    teach.add_argument("target", nargs="?", default="", help="a PT-/PF-/statement id or TX- id")
    teach.add_argument("--text", default="")
    teach.add_argument("--why", default="")
    teach.add_argument("--evidence", action="append", default=[], help="a TU- turn id")
    teach.add_argument("--asserted", action="store_true", help="the text is your own words")
    teach.add_argument(
        "--other", default="", help="merge into, keep_both, link or unlink with this id"
    )
    teach.add_argument("--kind", default="", help="add: decision, preference, domain_fact, ...")
    teach.add_argument("--sensitivity", default="", help="relabel: confidential or personal")
    teach.add_argument("--reason", action="append", default=[], help="candidates: filter")
    teach.add_argument(
        "--limit", type=int, default=None, help="candidates: 5 by default; log: 50 by default"
    )
    teach.add_argument("--node", default="", help="log: only this node")
    teach.add_argument("--yes", action="store_true", help="apply without asking")
    teach.add_argument("--json", action="store_true")
    teach.add_argument("--ui", action="store_true", help="open the teaching page in a browser")
    teach.add_argument("--no-browser", action="store_true", help="--ui: print the address only")
    teach.add_argument("--root", default=".")


def run(client: Client, parsed: argparse.Namespace) -> int:  # noqa: PLR0911
    """Dispatch ``koku teach``."""
    env_id = client.resolve(Path(parsed.root).resolve())
    if env_id is None:
        raise EngineError("CTX-ENV-001")
    try:
        if parsed.ui:
            from koku.cli.teach_ui import serve  # noqa: PLC0415

            return serve(client, env_id, open_browser=not parsed.no_browser)
        command = parsed.teach_command
        if command == "":
            return loop(client, env_id, ask=input, out=sys.stdout.write)
        if command == "candidates":
            body = client.teach_candidates(env_id, parsed.limit or 5, parsed.reason)
            return _print(body, parsed.json, _show_candidates)
        if command == "explain":
            return _print(client.teach_explain(env_id, _need(parsed.target)), True, None)
        if command == "log":
            body = client.teach_log(env_id, parsed.node, parsed.limit or 50)
            return _print(body, parsed.json, _show_log)
        if command == "undo":
            draft: dict[str, object] = {"action": "undo", "node_id": _need(parsed.target)}
        else:
            draft = _draft(command, parsed)
        return approve(client, env_id, draft, yes=parsed.yes, ask=input, out=sys.stdout.write)
    except EngineError as exc:
        phrase = PHRASES.get(exc.code)
        if phrase is None:
            raise
        sys.stderr.write(f"koku: {exc.code} {phrase}\n")
        return 2


def _need(value: str) -> str:
    if not value:
        raise EngineError("CTX-QRY-002")  # nothing named; "no such node" would mislead
    return value


def _draft(action: str, parsed: argparse.Namespace) -> dict[str, object]:
    draft: dict[str, object] = {"action": action}
    if action != "add":
        draft["node_id"] = _need(parsed.target)
    for key, value in (
        ("text", parsed.text),
        ("why", parsed.why),
        ("other_id", parsed.other),
        ("kind", parsed.kind),
        ("sensitivity", parsed.sensitivity),
    ):
        if value:
            draft[key] = value
    if parsed.evidence:
        draft["evidence"] = list(parsed.evidence)
    if parsed.asserted:
        draft["human_asserted"] = True
    return draft


def approve(
    client: Client,
    env_id: str,
    draft: Mapping[str, object],
    *,
    yes: bool,
    ask: Callable[[str], str],
    out: Callable[[str], object],
) -> int:
    """Preview, show the exact change, ask, apply with the preview's ``base``."""
    seen = client.teach_preview(env_id, draft)
    out(render_changes(seen))
    if not yes:
        if not sys.stdin.isatty() and ask is input:
            out("not applied: confirm in a terminal, or pass --yes\n")
            return 2
        if ask("Apply this change? [y/N] ").strip().lower() not in {"y", "yes"}:
            out("not applied\n")
            return 1
    done = client.teach_apply(env_id, {**draft, "base": seen.get("base", "")}, "cli")
    out(f"applied {done.get('action')} as {done.get('tx')}")
    if done.get("result_id"):
        out(f" → {done.get('result_id')}")
    out(f"  (undo: koku teach undo {done.get('tx')})\n")
    return 0


def loop(
    client: Client,
    env_id: str,
    *,
    ask: Callable[[str], str],
    out: Callable[[str], object],
) -> int:
    """The manual loop: one candidate at a time until none is left or the person stops."""
    shown: set[str] = set()
    while True:
        body = client.teach_candidates(env_id, 5, [])
        found = body.get("candidates")
        pending = [c for c in (found if isinstance(found, list) else []) if _key(c) not in shown]
        if not pending:
            out("nothing to ask about right now.\n")
            return 0
        candidate = pending[0]
        shown.add(_key(candidate))
        out(f"\n[{candidate.get('reason')}] {fill(candidate)}\n")
        actions = [str(a) for a in candidate.get("actions", [])]
        for index, action in enumerate(actions, 1):
            out(f"  {index}. {action}\n")
        out("  q. stop\n")
        answer = ask("> ").strip().lower()
        if answer in {"q", "quit", "stop"}:
            return 0
        if not answer.isdigit() or not 1 <= int(answer) <= len(actions):
            continue
        draft = _from_candidate(candidate, actions[int(answer) - 1], ask)
        if draft is None:
            continue
        try:
            approve(client, env_id, draft, yes=False, ask=ask, out=out)
        except EngineError as exc:
            out(f"koku: {exc.code} {PHRASES.get(exc.code, '')}\n")


def _key(candidate: object) -> str:
    if not isinstance(candidate, Mapping):
        return ""
    nodes = candidate.get("nodes")
    ids = (
        [str(n.get("id")) for n in nodes if isinstance(n, Mapping)]
        if isinstance(nodes, list)
        else []
    )
    return f"{candidate.get('reason')}|{'|'.join(ids)}|{candidate.get('query', '')}"


def _from_candidate(
    candidate: Mapping[str, object], action: str, ask: Callable[[str], str]
) -> dict[str, object] | None:
    found = candidate.get("nodes")
    nodes = [n for n in found if isinstance(n, Mapping)] if isinstance(found, list) else []
    draft: dict[str, object] = {"action": action}
    if candidate.get("query"):
        draft["query"] = candidate["query"]
    if nodes:
        draft["node_id"] = nodes[0].get("id")
        draft["base"] = nodes[0].get("base", "")
    if action in {"merge", "keep_both"} and len(nodes) > 1:
        draft["other_id"] = nodes[1].get("id")
    if action == "correct" and len(nodes) > 1:
        which = ask("correct which one, A or B? ").strip().upper()
        if which == "B":
            draft["node_id"], draft["base"] = nodes[1].get("id"), nodes[1].get("base", "")
    if action in {"correct", "add"}:
        text = ask("what is true now (your words, ≤ 280 characters)? ").strip()
        if not text:
            return None
        draft["text"] = text
        draft["human_asserted"] = True
        if action == "add":
            kind = ask("kind [decision/preference/domain_fact] (decision): ").strip()
            draft["kind"] = kind or "decision"
    why = ask("why (optional): ").strip()
    if why:
        draft["why"] = why
    if action == "skip" and not nodes:
        draft.pop("base", None)
    return draft


def _print(
    body: Mapping[str, object],
    as_json: bool,
    show: Callable[[Mapping[str, object]], None] | None,
) -> int:
    if as_json or show is None:
        sys.stdout.write(json.dumps(body, indent=2, sort_keys=True, default=str) + "\n")
    else:
        show(body)
    return 0


def _show_candidates(body: Mapping[str, object]) -> None:
    found = body.get("candidates")
    for candidate in found if isinstance(found, list) else []:
        if isinstance(candidate, Mapping):
            nodes = candidate.get("nodes")
            ids = ", ".join(
                str(n.get("id"))
                for n in (nodes if isinstance(nodes, list) else [])
                if isinstance(n, Mapping)
            )
            offered = candidate.get("actions")
            actions = ", ".join(map(str, offered if isinstance(offered, list) else []))
            sys.stdout.write(
                f"[{candidate.get('reason')} {candidate.get('score')}] {fill(candidate)}"
                f"{f'  ({ids})' if ids else ''}\n  actions: {actions}\n"
            )
    waiting = body.get("waiting")
    if isinstance(waiting, Mapping) and waiting:
        sys.stdout.write("waiting: " + ", ".join(f"{k} {v}" for k, v in waiting.items()) + "\n")


def _show_log(body: Mapping[str, object]) -> None:
    entries = body.get("entries")
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, Mapping):
            state = " (undone)" if entry.get("undone_by") else ""
            found = entry.get("targets")
            targets: Sequence[object] = found if isinstance(found, list) else []
            sys.stdout.write(
                f"{entry.get('id')}  {entry.get('at')}  {entry.get('actor')}  "
                f"{entry.get('action')}{state}  {', '.join(map(str, targets))}"
                f"{'  — ' + str(entry.get('why')) if entry.get('why') else ''}\n"
            )
