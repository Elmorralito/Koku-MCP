"""What the agent CLIs have installed: plugins and MCP servers, by name and status.

The check runs ``claude mcp list``, ``claude plugin list`` and ``cursor-agent mcp list``.
Those commands report status. They are not model calls (ADR-066). The result keeps names
and a short status only: no command line, no address, no header.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from collections.abc import Callable, Sequence

#: The agent CLIs (ADR-066). A missing program is reported, not launched.
AGENTS = (
    ("claude", "Claude Code"),
    ("cursor-agent", "Cursor"),
    ("copilot", "GitHub Copilot"),
    ("gemini", "Gemini CLI"),
)
#: Names the focus form already offers, and the words an MCP name must contain.
NAMED = (
    ("jira", "Jira", ("jira", "atlassian")),
    ("databricks", "Databricks", ("databricks",)),
    ("slack", "Slack threads", ("slack",)),
    ("repo", "Repository", ("github", "repository")),
)
_KEEP_ENV = ("PATH", "HOME", "USER", "LANG", "TMPDIR", "LOGNAME")
_TIMEOUT = 20
_MAX = 40
_Run = Callable[[Sequence[str]], tuple[int, str]]

_cache: dict[str, dict[str, object]] = {}
_lock = threading.Lock()


def agent_tools() -> dict[str, object]:
    """The inventory, collected once per process. Later calls reuse it."""
    with _lock:
        if "body" not in _cache:
            _cache["body"] = collect(_run)
        return _cache["body"]


def collect(run: _Run, installed: Callable[[str], bool] | None = None) -> dict[str, object]:
    """Ask each installed CLI. ``run`` returns ``(code, stdout)`` and is given a fixed argv."""
    present = installed or (lambda name: shutil.which(name) is not None)
    agents = [
        _claude(run) if present("claude") else _absent("claude", "Claude Code"),
        _cursor(run) if present("cursor-agent") else _absent("cursor-agent", "Cursor"),
        _copilot(present("copilot")),
        _gemini(present("gemini")),
    ]
    return {"agents": agents, "sources": _sources(agents)}


def parse_claude_mcp(text: str) -> list[dict[str, str]]:
    """Names and status from ``claude mcp list``. The address and the command are dropped."""
    found: list[dict[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if " - " not in line:
            continue
        left, status = line.rsplit(" - ", 1)
        name = _name_before_target(left)
        if name:
            found.append({"name": name[:80], "status": _claude_status(status)})
        if len(found) >= _MAX:
            break
    return found


def parse_cursor_mcp(text: str) -> list[dict[str, str]]:
    """Names and status from ``cursor-agent mcp list``."""
    found: list[dict[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if ": " not in line or line.lower().startswith("usage"):
            continue
        name, status = line.split(": ", 1)
        if status.startswith(("http://", "https://", "/")) or not name.strip():
            continue
        found.append({"name": name.strip()[:80], "status": _cursor_status(status)})
        if len(found) >= _MAX:
            break
    return found


def parse_plugins(text: str) -> list[str]:
    """Plugin names from ``claude plugin list --json``. Empty when the list is empty or odd."""
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    names: list[str] = []
    for item in data:
        if isinstance(item, str):
            name: object = item
        elif isinstance(item, dict):
            name = item.get("name") or item.get("id")
        else:
            name = ""
        if isinstance(name, str) and name.strip():
            names.append(name.split("@", 1)[0].strip()[:80])
        if len(names) >= _MAX:
            break
    return names


def _copilot(present: bool) -> dict[str, object]:
    body = _absent("copilot", "GitHub Copilot")
    if present:
        body["installed"] = True
        body["error"] = "This CLI has no plugin or MCP list."
    return body


def _gemini(present: bool) -> dict[str, object]:
    body = _absent("gemini", "Gemini CLI")
    if present:
        body["installed"] = True
        body["error"] = "This CLI has no plugin or MCP list."
    return body


def _claude(run: _Run) -> dict[str, object]:
    body = _absent("claude", "Claude Code")
    body["installed"] = True
    code, out = run(("claude", "mcp", "list"))
    plugins_code, plugins_out = run(("claude", "plugin", "list", "--json"))
    if code != 0 and not out.strip():
        body["error"] = "Could not check."
        return body
    servers = _with_source(parse_claude_mcp(out))
    body["mcp"] = servers
    body["connected"] = sum(1 for item in servers if item["status"] == "connected")
    body["plugins_listed"] = plugins_code == 0
    body["plugins"] = parse_plugins(plugins_out) if plugins_code == 0 else []
    return body


def _cursor(run: _Run) -> dict[str, object]:
    body = _absent("cursor-agent", "Cursor")
    body["installed"] = True
    code, out = run(("cursor-agent", "mcp", "list"))
    if code != 0 and not out.strip():
        body["error"] = "Could not check."
        return body
    servers = _with_source(parse_cursor_mcp(out))
    body["mcp"] = servers
    body["connected"] = sum(1 for item in servers if item["status"] == "connected")
    body["plugins_listed"] = False
    return body


def _absent(command: str, name: str) -> dict[str, object]:
    return {
        "command": command,
        "name": name,
        "installed": False,
        "plugins_listed": False,
        "plugins": [],
        "mcp": [],
        "connected": 0,
        "error": "",
    }


def _sources(agents: list[dict[str, object]]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for key, label, needles in NAMED:
        hits = _hits(agents, needles)
        rows.append(
            {
                "id": key,
                "label": label,
                "available": any(hit[0] == "connected" for hit in hits),
                "found": bool(hits),
                "where": _where(hits),
            }
        )
    return rows


def _hits(agents: list[dict[str, object]], needles: tuple[str, ...]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for agent in agents:
        if not agent["installed"]:
            continue
        servers = agent["mcp"]
        if not isinstance(servers, list):
            continue
        matched = [
            str(item["status"])
            for item in servers
            if isinstance(item, dict) and _named(item.get("name"), needles)
        ]
        if matched:
            found.append((_best(matched), str(agent["name"])))
    return found


#: Connected first, then the ones that need the person, then the rest.
_RANK = {"connected": 0, "needs sign-in": 1, "needs approval": 2, "disabled": 3, "unavailable": 4}


def _ordered(servers: list[dict[str, str]]) -> list[dict[str, str]]:
    """Connected servers first, then by status and name. Stable within a status."""
    return sorted(servers, key=lambda item: (_RANK.get(item["status"], 9), item["name"].lower()))


#: koku's own MCP server. It is the memory, not a connector to mine, so it is not listed.
_OWN = ("koku",)


def _with_source(servers: list[dict[str, str]]) -> list[dict[str, str]]:
    """Same order, and a mining source id when the connector is one the focus form can ask for."""
    tagged: list[dict[str, str]] = []
    for item in _ordered(servers):
        if item["name"].strip().lower() in _OWN:
            continue
        source = _source_for(item["name"])
        tagged.append({**item, "source": source} if source else dict(item))
    return tagged


def _source_for(name: str) -> str:
    for key, _label, needles in NAMED:
        if _named(name, needles):
            return key
    return ""


def _named(name: object, needles: tuple[str, ...]) -> bool:
    text = str(name or "").lower()
    return any(needle in text for needle in needles)


def _best(statuses: list[str]) -> str:
    for wanted in ("connected", "needs sign-in", "needs approval"):
        if wanted in statuses:
            return wanted
    return statuses[0]


def _where(hits: list[tuple[str, str]]) -> str:
    if not hits:
        return "No agent CLI has this connector yet."
    return ". ".join(f"{status.capitalize()} on {name}" for status, name in hits) + "."


def _name_before_target(left: str) -> str:
    for mark in (": https://", ": http://", ": /"):
        if mark in left:
            return left.split(mark, 1)[0].strip()
    return ""


def _claude_status(status: str) -> str:
    text = status.lower()
    if "auth" in text:
        return "needs sign-in"
    if "approval" in text or "pending" in text:
        return "needs approval"
    if "connected" in text:
        return "connected"
    return "unavailable"


def _cursor_status(status: str) -> str:
    text = status.lower()
    if "approval" in text:
        return "needs approval"
    if "connected" in text and "not" not in text:
        return "connected"
    if "disabled" in text:
        return "disabled"
    return "unavailable"


def _run(argv: Sequence[str]) -> tuple[int, str]:
    if not argv or argv[0] not in {"claude", "cursor-agent"}:
        return 1, ""
    env = {key: os.environ[key] for key in _KEEP_ENV if key in os.environ}
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            list(argv),
            check=False,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    return done.returncode, done.stdout
