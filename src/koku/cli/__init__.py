"""CLI: ``koku engine|setup|mine|status|query|review|me|purge|service|plugin|eval``.

``doctor`` checks the installation; ``hook`` serves the Claude Code PreCompact and SessionStart
hooks (:mod:`koku.cli.hook`). ``rotate-keys``, ``recovery-key`` and ``recover`` are the key
safety nets (ADR-025).

``engine`` runs the long-lived engine (socket server plus watcher) in the foreground. The
other commands talk to that engine when its socket answers (``KOKU_SOCKET`` or the default
path), and to an in-process engine otherwise. ``eval --live`` measures recall on the user's own
sessions in a throwaway environment (ADR-062). ``recover`` runs only while
no engine answers, since the engine cannot start without the lost master. ``hook`` always exits
0 so a missing engine never blocks the agent (docs/v1/04 §13). Recheck is a later phase.

Sensitivity handling: query output contains statement text because the operator asked for
it. Errors printed here are a code plus a fixed phrase, never the query or a statement.
``eval --live`` prints aggregate numbers only. A
recovery key is printed once, when it is issued; it is read from the terminal or stdin,
never from the command line.
"""

from __future__ import annotations

import argparse
import getpass
import signal
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import FrameType

from koku import __version__, plugin
from koku.cli import explore as explore_cli
from koku.cli import hive as hive_cli
from koku.cli import hook
from koku.cli import memory as memory_cli
from koku.cli import policy as policy_cli
from koku.cli import teach as teach_cli
from koku.cli.common import fail, key_store, local_engine, open_client
from koku.cli.evaluate import add_eval_arguments, run_eval
from koku.cli.progress import follow
from koku.engine import daemon, vault
from koku.engine.client import Client
from koku.engine.errors import EngineError
from koku.engine.paths import data_dir, socket_path
from koku.storage.fts import doctor_lines

_IDENTITY_LINE = (
    "environment identity: git root commits and origin, else a folder marker, else the path "
    "(`koku setup` picks up a moved environment)"
)
_KEEP_IT = (
    "Store it in a password manager now: koku keeps no copy and cannot show it again.\n"
    "If the keychain entry is lost, `koku recover` opens every environment here with it.\n"
)


def main(argv: list[str] | None = None) -> int:
    """Entry point for the ``koku`` console script."""
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] == "hook":
        return hook.run(args[1:], sys.stdin, sys.stdout)
    if args[:1] in (["--version"], ["-V"]):
        sys.stdout.write(f"koku {__version__}\n")
        return 0
    if args[:1] == ["help"]:
        args = [*args[1:2], "--help"]
    parser = _parser()
    try:
        parsed = parser.parse_args(args)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else 2
    if parsed.command is None:
        parser.print_help(sys.stderr)
        return 2
    standalone = {
        "engine": _engine,
        "eval": run_eval,
        "doctor": _doctor,
        "plugin": _plugin,
        "recover": _recover,
        "service": _service,
        **dict.fromkeys(hive_cli.COMMANDS, hive_cli.run),
    }.get(parsed.command)
    if standalone is not None:
        return standalone(parsed)
    return _dispatch(parser, parsed)


def _engine(parsed: argparse.Namespace) -> int:
    path = Path(parsed.socket) if parsed.socket else socket_path()
    try:
        engine = local_engine()
    except EngineError as exc:
        return fail(exc)
    stop = threading.Event()

    def _stop(_signum: int, _frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    try:
        if daemon.socket_answers(path):
            raise EngineError("CTX-ENG-001")
        sys.stderr.write(f"koku engine: listening on {path}\n")
        http_port = parsed.http_port if getattr(parsed, "http_port", None) is not None else None
        daemon.run(
            engine,
            path,
            stop,
            poll_seconds=parsed.poll,
            idle_seconds=parsed.idle,
            http_port=http_port,
        )
    except EngineError as exc:
        return fail(exc)
    finally:
        engine.close()
    return 0


def _dispatch(parser: argparse.ArgumentParser, parsed: argparse.Namespace) -> int:
    try:
        client = open_client()
    except EngineError as exc:
        return fail(exc)
    commands = {
        "setup": _setup,
        "mine": _mine,
        "status": _status,
        "query": _query,
        "purge": _purge,
        "me": _me,
        "remote": _remote,
        "origin": _origin,
        "rotate-keys": _rotate_keys,
        "recovery-key": _recovery_key,
        **dict.fromkeys(memory_cli.COMMANDS, memory_cli.run),
        **dict.fromkeys(teach_cli.COMMANDS, teach_cli.run),
        **dict.fromkeys(explore_cli.COMMANDS, explore_cli.run),
        **dict.fromkeys(policy_cli.COMMANDS, policy_cli.run),
    }
    try:
        command = commands.get(parsed.command)
        if command is None:
            parser.print_help(sys.stderr)
            return 2
        return command(client, parsed)
    except EngineError as exc:
        return fail(exc)
    finally:
        client.close()


def _add_query(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    query = sub.add_parser("query")
    query.add_argument("plan", choices=["define", "why", "modify"])
    query.add_argument("--term", default="")
    query.add_argument("--sense", default="", help="the meaning of a term that has several")
    query.add_argument("--entities", default="", help="compare: names separated by |")
    query.add_argument("--metric", default="", help="compare: what to compare them on")
    query.add_argument("--scenario", default="", help="compare: only this scenario")
    query.add_argument("--id", default="")
    query.add_argument("--anchor", default="")
    query.add_argument("--text", default="")
    query.add_argument("--root", default=".")
    query.add_argument("--budget", type=int, default=0)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="koku")
    sub = parser.add_subparsers(dest="command")
    engine = sub.add_parser("engine")
    engine.add_argument("--socket", default="")
    engine.add_argument("--poll", type=float, default=5.0)
    engine.add_argument("--idle", type=float, default=30.0)
    engine.add_argument(
        "--http-port",
        type=int,
        default=None,
        help="Optional 127.0.0.1 Streamable HTTP MCP port (e.g. 41900)",
    )
    setup = sub.add_parser("setup")
    setup.add_argument("root", nargs="?", default=".")
    setup.add_argument("--domain", default="general")
    setup.add_argument("--sensitivity", default="internal")
    setup.add_argument("--mine", action="append", default=[])
    setup.add_argument("--env", default=None)
    mine = sub.add_parser("mine")
    mine.add_argument(
        "paths",
        nargs="*",
        help="files, or folders inside the root. Default: every mineable file under the root",
    )
    mine.add_argument("--root", default=".")
    mine.add_argument(
        "--folder",
        action="append",
        default=None,
        help="extra root folder to mine, repeatable. Default: docs and .agents/skills",
    )
    status = sub.add_parser("status")
    status.add_argument("--root", default=".")
    _add_query(sub)
    _add_me(sub)
    _add_remote(sub)
    sub.add_parser("origin").add_argument("--root", default=".")
    purge = sub.add_parser("purge")
    purge.add_argument("--env", required=True)
    purge.add_argument("--yes", action="store_true")
    rotate = sub.add_parser("rotate-keys")
    which = rotate.add_mutually_exclusive_group(required=True)
    which.add_argument("--master", action="store_true")
    which.add_argument("--env")
    recovery = sub.add_parser("recovery-key")
    recovery.add_argument("--yes", action="store_true")
    sub.add_parser("recover")
    sub.add_parser("doctor")
    plugin = sub.add_parser("plugin")
    plugin.add_argument("directory", help="where to write the Claude Code plugin files")
    service = sub.add_parser("service")
    service.add_argument("service_command", choices=["install", "uninstall", "status"])
    add_eval_arguments(sub.add_parser("eval"))
    memory_cli.add_parsers(sub)
    teach_cli.add_parsers(sub)
    explore_cli.add_parsers(sub)
    policy_cli.add_parsers(sub)
    hive_cli.add_parsers(sub)
    return parser


def _setup(client: Client, parsed: argparse.Namespace) -> int:
    """Register the root; a moved environment is picked up, or named with ``--env`` (ADR-025)."""
    root = Path(parsed.root)
    result = client.register(root, parsed.domain, parsed.sensitivity, parsed.env)
    env_id = str(result.get("env_id"))
    sys.stdout.write(f"env_id: {env_id}\n")
    moved = result.get("moved_from")
    if isinstance(moved, str) and moved:
        sys.stdout.write(f"moved_from: {moved}\n")
    if not vault.describe(data_dir())["recovery_key"]:
        sys.stderr.write("koku: no recovery key yet; `koku recovery-key` issues one\n")
    for item in parsed.mine:
        count = client.mine_path(env_id, Path(item))
        sys.stdout.write(f"mined: {count}\n")
    return 0


def _rotate_keys(client: Client, parsed: argparse.Namespace) -> int:
    """Replace the keychain master (``--master``) or one environment's data key (``--env``)."""
    if parsed.master:
        body = client.rotate_master()
        kept = "still valid" if body.get("recovery_key") else "not issued"
        sys.stdout.write(f"rotated: master\nrecovery_key: {kept}\n")
        return 0
    client.rotate_key(parsed.env)
    sys.stdout.write(f"rotated: {parsed.env}\n")
    return 0


def _recovery_key(client: Client, parsed: argparse.Namespace) -> int:
    """Issue the recovery key and print it once (docs/v1/31). ``--yes`` replaces an old one."""
    code = client.issue_recovery_key(parsed.yes).get("recovery_key")
    if not isinstance(code, str):
        raise EngineError("CTX-IPC-001")
    sys.stdout.write(f"recovery_key: {code}\n{_KEEP_IT}")
    return 0


def _recover(_parsed: argparse.Namespace) -> int:
    """Put a new master in the keychain with the recovery key, which is then replaced.

    The engine holds the registry open, so this refuses while one answers. The key is read
    without echo from a terminal, or as one line from stdin.
    """
    if daemon.socket_answers(socket_path()):
        sys.stderr.write("koku: stop the engine first (Ctrl-C where it runs, or ")
        sys.stderr.write("`koku service uninstall`)\n")
        return fail(EngineError("CTX-ENG-001"))
    code = getpass.getpass("recovery key: ") if sys.stdin.isatty() else sys.stdin.readline()
    try:
        fresh = vault.recover(data_dir(), key_store(), code)
    except EngineError as exc:
        return fail(exc)
    sys.stdout.write("recovered: the keychain holds a new master key\n")
    sys.stdout.write(f"recovery_key: {fresh}\nThe recovery key you entered no longer works. ")
    sys.stdout.write(_KEEP_IT)
    return 0


def _mine(client: Client, parsed: argparse.Namespace) -> int:
    env_id = client.resolve(Path(parsed.root))
    if env_id is None:
        raise EngineError("CTX-ENV-001")
    if parsed.paths:
        missing = next((item for item in parsed.paths if not Path(item).exists()), "")
        if missing:
            sys.stderr.write(f"koku: {missing} is not a file or a folder\n")
            return 2
        folders = [item for item in parsed.paths if Path(item).is_dir()]
        files = [item for item in parsed.paths if Path(item).is_file()]
        if folders:
            _mine_refresh(client, env_id, folders, parsed.folder)
        for index, item in enumerate(files, start=1):
            sys.stderr.write(f"mining {index}/{len(files)} {item}\n")
            count = client.mine_path(env_id, Path(item))
            sys.stdout.write(f"mined: {count}\n")
        return 0
    _mine_refresh(client, env_id, (), parsed.folder)
    return 0


def _mine_refresh(
    client: Client, env_id: str, paths: Sequence[str], folders: Sequence[str] | None
) -> None:
    """Mine the root, or the named folders, and print the counts when the bar finishes."""
    stop = threading.Event()
    watcher = threading.Thread(
        target=follow, args=(client, env_id, stop, sys.stderr), name="koku-mine", daemon=True
    )
    watcher.start()
    try:
        counts = client.refresh(env_id, paths, folders=folders)
    finally:
        stop.set()
        watcher.join(timeout=1)
    for key in ("mined", "unchanged", "failed", "stale", "statements", "fts"):
        if key in counts:
            sys.stdout.write(f"{key}: {counts[key]}\n")


def _add_remote(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """The ``remote`` command: sources reached through the user's own connectors (ADR-051)."""
    remote = sub.add_parser("remote")
    remote.add_argument("remote_command", choices=["pull", "recheck"])
    remote.add_argument("value", nargs="?", default="", help="pull: jira://KEY, confluence://ID")
    remote.add_argument("--pull", action="store_true", help="recheck: re-read what changed")
    remote.add_argument("--root", default=".")


def _remote(client: Client, parsed: argparse.Namespace) -> int:
    env_id = client.resolve(Path(parsed.root))
    if env_id is None:
        raise EngineError("CTX-ENV-001")
    if parsed.remote_command == "pull":
        if not parsed.value:
            sys.stderr.write("koku: remote pull needs an anchor such as jira://PROJ-1\n")
            return 2
        body = client.remote_pull(env_id, str(parsed.value))
        sys.stdout.write(
            f"remote: {body.get('statements')} statements, {body.get('calls')} calls\n"
        )
        return 0
    report = client.remote_recheck(env_id, pull_changed=bool(parsed.pull))
    sys.stdout.write(
        "remote: "
        + " ".join(
            f"{key}={report.get(key)}"
            for key in ("objects", "calls", "unchanged", "changed", "unreachable", "pulled")
        )
        + "\n"
    )
    return 0


def _rows(value: object) -> list[Mapping[str, object]]:
    """The mappings in ``value`` when it is a list; otherwise nothing."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _joined(value: object) -> str:
    return ",".join(str(part) for part in value) if isinstance(value, list) else ""


def _origin(client: Client, parsed: argparse.Namespace) -> int:
    """List files the operating system says were downloaded, and from where (ADR-053)."""
    env_id = client.resolve(Path(parsed.root))
    if env_id is None:
        raise EngineError("CTX-ENV-001")
    for item in _rows(client.origins(env_id).get("origins")):
        sys.stdout.write(f"{item.get('uri')}\n  from {item.get('download_url')}\n")
    return 0


def _add_me(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """The ``me`` command: opt-in facts about the user (ADR-048)."""
    me = sub.add_parser("me")
    me.add_argument("me_command", choices=["init", "add", "list", "forget", "wipe"])
    me.add_argument("value", nargs="?", default="", help="the fact to add, or the id to forget")
    me.add_argument("--yes", action="store_true")


def _me(client: Client, parsed: argparse.Namespace) -> int:
    """The Me node: opt-in facts about the user, in a sealed environment of their own (ADR-048)."""
    command, value = parsed.me_command, str(parsed.value)
    if command == "init":
        client.me_init()
        sys.stdout.write("me: created (sealed; searched only when a query asks for it)\n")
    elif command == "add":
        if not value.strip():
            sys.stderr.write("koku: me add needs the fact as an argument\n")
            return 2
        sys.stdout.write(f"me: stored {client.me_add(value).get('id')}\n")
    elif command == "list":
        body = client.me_list()
        if not body.get("enabled"):
            sys.stdout.write("me: not created (`koku me init`)\n")
            return 0
        facts = body.get("facts")
        for item in facts if isinstance(facts, list) else []:
            if isinstance(item, dict):
                sys.stdout.write(f"{item.get('id')}  {item.get('text')}\n")
    elif command == "forget":
        client.me_forget(value)
        sys.stdout.write(f"me: forgot {value}\n")
    else:
        if not parsed.yes:
            sys.stderr.write("koku: me wipe deletes every fact and the key; run again with --yes\n")
            return 2
        sys.stdout.write("me: wiped\n" if client.me_wipe().get("wiped") else "me: not created\n")
    return 0


def _purge(client: Client, parsed: argparse.Namespace) -> int:
    """Delete one environment and its key. Without ``--yes`` it only says what it would do."""
    if not parsed.yes:
        sys.stderr.write(
            f"koku: purge deletes {parsed.env}, its encrypted file and its key; "
            "run again with --yes\n"
        )
        return 2
    client.purge(parsed.env)
    sys.stdout.write(f"purged: {parsed.env}\n")
    return 0


def _status(client: Client, parsed: argparse.Namespace) -> int:
    env_id = client.resolve(Path(parsed.root))
    if env_id is None:
        raise EngineError("CTX-ENV-001")
    body = client.status(env_id)
    for key in (
        "env_id",
        "schema_version",
        "domain",
        "identity",
        "assets",
        "statements",
        "concepts",
        "edges",
        "fts",
    ):
        sys.stdout.write(f"{key}: {body[key]}\n")
    unmined = body.get("unmined")
    if isinstance(unmined, list):
        sys.stdout.write(f"unmined: {len(unmined)}\n")
    return 0


def _service(parsed: argparse.Namespace) -> int:
    """Install, remove or show the login service that runs the engine (ADR-023)."""
    from koku.engine import units  # noqa: PLC0415 - keeps plistlib off the engine's start path

    command = parsed.service_command
    try:
        if command == "status":
            path = units.installed()
            running = daemon.socket_answers(socket_path())
            sys.stdout.write(f"service: {'installed ' + str(path) if path else 'not installed'}\n")
            sys.stdout.write(f"engine: {'running' if running else 'not running'}\n")
            return 0
        if command == "uninstall":
            removed = units.uninstall()
            sys.stdout.write(f"service: {'removed' if removed else 'not installed'}\n")
            return 0
        if daemon.socket_answers(socket_path()) and units.installed() is None:
            sys.stderr.write(
                "koku: an engine is already running; stop it (Ctrl-C where it runs), "
                "then install the service\n"
            )
            return 2
        path = units.install()
    except units.UnitError as exc:
        sys.stderr.write(f"koku: {exc}\n")
        return 2
    sys.stdout.write(f"service: installed {path}\n")
    sys.stdout.write(f"runs: {' '.join(units.default_program())} engine\n")
    if sys.platform == "darwin":
        sys.stdout.write(f"log: {units.log_path()}\n")
    deadline = time.monotonic() + 10.0
    while not daemon.socket_answers(socket_path()) and time.monotonic() < deadline:
        time.sleep(0.2)
    running = daemon.socket_answers(socket_path())
    sys.stdout.write(f"engine: {'running' if running else 'not answering yet; see the log'}\n")
    return 0 if running else 1


def _doctor(_parsed: argparse.Namespace) -> int:
    """Load ``fts``, install it when missing, and report the safety nets (ADR-025).

    The key lines read only how many boxes ``keys.wrapped`` holds; nothing is unwrapped.
    """
    lines = [*doctor_lines(install=True), _IDENTITY_LINE, *_key_lines(data_dir())]
    sys.stdout.write("\n".join(lines) + "\n")
    return 0 if lines[0].startswith(("fts: loaded", "fts: installed")) else 1


def _plugin(parsed: argparse.Namespace) -> int:
    """Write the Claude Code plugin (manifest, hooks, shim registration, skill) to a directory."""
    target = Path(parsed.directory).expanduser()
    try:
        written = plugin.export(target)
    except OSError:
        sys.stderr.write("koku plugin: the directory cannot be written\n")
        return 1
    sys.stdout.write("\n".join(f"wrote {name}" for name in written) + "\n")
    sys.stdout.write(
        f"Load it with `claude --plugin-dir {target}`. The plugin does not start the engine: "
        "run `koku engine`, or `koku service install`, once.\n"
    )
    return 0


def _key_lines(directory: Path) -> list[str]:
    state = vault.describe(directory)
    if state["layout"] == "unreadable":
        return ["keys: keys.wrapped cannot be read; restore the data directory from a backup"]
    lines = ["key rotation: built (`koku rotate-keys --master` or `--env <id>`)"]
    if isinstance(state["masters"], int) and state["masters"] > 1:
        lines.append("key rotation: a master rotation did not finish; run it again")
    if state["recovery_key"]:
        lines.append("recovery key: issued")
    else:
        lines.append("recovery key: not issued (run `koku recovery-key`)")
    return lines


def _query(client: Client, parsed: argparse.Namespace) -> int:
    env_id = client.resolve(Path(parsed.root))
    if env_id is None:
        raise EngineError("CTX-ENV-001")
    params = {
        "term": parsed.term,
        "sense": parsed.sense,
        "entities": parsed.entities,
        "metric": parsed.metric,
        "scenario": parsed.scenario,
        "entity": parsed.term,
        "id": parsed.id,
        "anchor": parsed.anchor,
        "query": parsed.text,
    }
    budget = parsed.budget if parsed.budget > 0 else _default_budget(parsed.plan)
    body = client.query(env_id, parsed.plan, params, budget)
    sys.stdout.write(_render(body))
    return 0


def _render(body: Mapping[str, object]) -> str:
    """Text form of a pack dict. The result contains statement text."""
    lines = [
        f"plan: {body.get('plan')} v{body.get('plan_version')}",
        f"result: {body.get('result_type')}",
        f"verdict: {body.get('verdict')}",
        f"coverage: {_num(body.get('coverage'))}",
        f"mining_completeness: {_num(body.get('mining_completeness'))}",
    ]
    _section(lines, "reasons", body.get("reasons"))
    _section(lines, "warnings", body.get("warnings"))
    _section(lines, "absence", body.get("absence"))
    withheld = body.get("withheld")
    keys = ("other_domains", "uncompared", "sealed_not_searched")
    if isinstance(withheld, dict) and any(withheld.get(key) for key in keys):
        sealed = withheld.get("sealed_not_searched")
        sealed_text = ",".join(sealed) if isinstance(sealed, list) and sealed else "none"
        lines.append(
            "withheld: "
            f"other_domains={withheld.get('other_domains', 0)} "
            f"uncompared={withheld.get('uncompared', 0)} "
            f"sealed={sealed_text}"
        )
    _senses(lines, body.get("form"))
    _table(lines, body.get("table"))
    nodes = body.get("nodes")
    if isinstance(nodes, list):
        for node in nodes:
            if not isinstance(node, dict):
                continue
            lines.append("")
            facet = f" facet={node['facet']}" if node.get("facet") else ""
            lines.append(
                f"[{node.get('id')}] {node.get('type')} trust={_num(node.get('trust'))} "
                f"status={node.get('status')}{facet}"
            )
            text = node.get("text")
            if isinstance(text, str):
                lines.append(text)
    return "\n".join(lines) + "\n"


def _senses(lines: list[str], form: object) -> None:
    """The meanings a term has, when ``define`` asks which one is meant (ADR-049)."""
    if not isinstance(form, dict) or form.get("kind") != "choose_sense":
        return
    lines.append("senses (repeat with --sense <id>):")
    for sense in form.get("senses") or ():
        if isinstance(sense, dict):
            lines.append(f"- {sense.get('id')}: {sense.get('definition')}")


def _table(lines: list[str], rows: object) -> None:
    """The aligned rows of a ``compare`` (ADR-050)."""
    if not isinstance(rows, list) or not rows:
        return
    lines.append("table:")
    for row in rows:
        if isinstance(row, dict):
            lines.append(
                f"- {row.get('entity')} | {row.get('text')} | scenario={row.get('scenario') or '-'}"
                f" period={row.get('period') or '-'} by={row.get('asserted_by')}"
                f" trust={_num(row.get('trust'))}"
            )


def _section(lines: list[str], title: str, value: object) -> None:
    if not isinstance(value, list) or not value:
        return
    lines.append(f"{title}:")
    for item in value:
        lines.append(f"- {item}")


def _num(value: object) -> str:
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def _default_budget(plan: str) -> int:
    if plan == "define":
        return 400
    if plan in {"why", "compare"}:
        return 1200
    return 2000 if plan == "assess" else 800
