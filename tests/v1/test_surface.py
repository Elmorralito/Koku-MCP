"""What hosts see of v1: the MCP shim's tools, the Claude Code plugin and the npx launcher."""

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from koku import plugin
from koku.cli import hook
from koku.engine.client import Client
from koku.engine.errors import EngineError
from koku.shim import build_server
from tests.v1 import fake_tools


class _Fake:
    def __init__(self) -> None:
        self.env_id = "env-1"

    def setup(self, root: Path, domain: str, sensitivity: str) -> str:
        return self.env_id

    def status(self, env_id: str) -> dict[str, object]:
        return {"env_id": env_id}

    def resolve(self, cwd: Path) -> str | None:
        return self.env_id

    def query(
        self, env_id: str, plan: str, params: dict[str, str], max_tokens: int
    ) -> dict[str, object]:
        return {"plan": plan, "env_id": env_id, "params": dict(params), "max_tokens": max_tokens}

    def get_statement(self, env_id: str, statement_id: str, level: str) -> dict[str, object]:
        return {"id": statement_id, "level": level}

    def record(
        self,
        env_id: str,
        text: str,
        evidence_quote: str,
        asset_uri: str,
        scope: str,
        kind: str = "fact",
        session_id: str = "",
    ) -> dict[str, object]:
        return {"result_type": "stored", "id": "S-1", "scope": scope, "session": bool(session_id)}

    def session_items(self, env_id: str) -> dict[str, object]:
        return {"items": []}

    def session_save(self, env_id: str, session_id: str, item_ids: list[str]) -> dict[str, object]:
        return {"saved": len(item_ids)}

    def session_start(self, env_id: str, session_id: str, source: str) -> dict[str, object]:
        return {"card": ""}

    def environment_map(self, env_id: str) -> dict[str, object]:
        return {"environment_id": env_id, "plans": ["define", "modify", "why"]}

    def mine_path(self, env_id: str, path: Path) -> int:
        return 0

    def refresh(self, env_id: str) -> dict[str, object]:
        return {"mined": 0}

    def close(self) -> None:
        return None


class _Down(_Fake):
    def resolve(self, cwd: Path) -> str | None:
        raise EngineError("CTX-IPC-001")


def test_server_registers_the_tools_forwards_to_the_client_and_codes_failures() -> None:
    client: Client = _Fake()
    server = build_server(client)
    names = sorted(tool.name for tool in server._tool_manager.list_tools())
    assert names == [
        "ctx_context_for",
        "ctx_explain",
        "ctx_get",
        "ctx_pointers",
        "ctx_recall",
        "ctx_record",
        "ctx_search",
        "ctx_teach",
        "ctx_teach_candidates",
    ]  # v2 added ctx_pointers and ctx_recall (ADR-061); teaching added three (ADR-069)
    resources = list(server._resource_manager.list_resources())
    assert any(str(resource.uri) == "ctx://map" for resource in resources)
    templates = list(server._resource_manager.list_templates())
    evidence = next(item for item in templates if "evidence" in str(item.uri_template))
    assert json.loads(evidence.fn("S-1")) == {"id": "S-1", "level": "evidence"}

    tools = server._tool_manager
    search = tools.get_tool("ctx_search")
    context = tools.get_tool("ctx_context_for")
    getter = tools.get_tool("ctx_get")
    recorder = tools.get_tool("ctx_record")
    assert search is not None
    assert context is not None
    assert getter is not None
    assert recorder is not None
    assert search.fn(intent="define", term="Approver")["plan"] == "define"
    assert search.fn(intent="why", statement_id="S-1")["params"] == {
        "id": "S-1",
        "query": "",
        "max_depth": "2",
    }
    assert search.fn(intent="why", query="second approver")["params"]["query"] == "second approver"
    assert search.fn(intent="define", term="Close", sense="finance")["params"]["sense"] == "finance"
    assert "sense" not in search.fn(intent="define", term="Close")["params"]
    assert search.fn(intent="compare", entities=["A", "B"], metric="Fee")["params"] == {
        "entities": "A|B",
        "metric": "Fee",
        "scenario": "",
        "max_depth": "2",
    }
    assert search.fn(intent="assess", term="Acme")["params"]["entity"] == "Acme"
    assert context.fn(anchor="src/app.py")["plan"] == "modify"
    assert getter.fn(statement_id="S-1", level="statement")["level"] == "statement"
    assert recorder.fn(text="a", evidence_quote="a", asset_uri="docs/a.md")["id"] == "S-1"
    with pytest.raises(ToolError, match="CTX-QRY-002"):
        search.fn(intent="check")

    down: Client = _Down()
    failing = build_server(down)._tool_manager
    for name, args in (
        ("ctx_search", {"intent": "define", "term": "x"}),
        ("ctx_context_for", {"anchor": "a.py"}),
        ("ctx_get", {"statement_id": "S-1"}),
        ("ctx_record", {"text": "a", "evidence_quote": "a", "asset_uri": "a.md"}),
    ):
        tool = failing.get_tool(name)
        assert tool is not None
        with pytest.raises(ToolError, match=r"^CTX-IPC-001: the engine did not answer") as info:
            tool.fn(**args)
        assert info.value.__cause__ is None


ROOT = Path(__file__).resolve().parents[2]


def test_the_committed_plugin_is_what_the_code_generates() -> None:
    for relative, content in plugin.files().items():
        committed = ROOT / "plugin" / relative
        assert committed.read_text(encoding="utf-8") == content, (
            f"{relative} is stale; run `koku plugin plugin`"
        )


def test_every_hook_the_plugin_registers_is_one_the_cli_handles() -> None:
    registered = plugin.hooks()["hooks"]
    assert isinstance(registered, dict)
    assert set(registered) == set(hook._EVENTS)
    for event, entries in registered.items():
        for entry in entries:
            assert entry["hooks"][0]["command"] == f"koku hook {event}"
    matcher = registered["PreToolUse"][0]["matcher"]
    assert set(matcher.split("|")) == set(hook._EDIT_TOOLS)


REPO = Path(__file__).resolve().parents[2]


LAUNCHER = REPO / "launcher" / "koku-mcp.mjs"


CLAUDE_RULES = [
    "mcp__koku__ctx_search",
    "mcp__koku__ctx_context_for",
    "mcp__koku__ctx_get",
    "mcp__koku__ctx_recall",
    "mcp__koku__ctx_pointers",
]


CURSOR_RULES = [
    "Mcp(koku:ctx_search)",
    "Mcp(koku:ctx_context_for)",
    "Mcp(koku:ctx_get)",
    "Mcp(koku:ctx_recall)",
    "Mcp(koku:ctx_pointers)",
]


def _node() -> str | None:
    found = shutil.which("node")
    if found is None:
        return None
    # Version managers put a shell shim on PATH; the tests need the binary it runs.
    result = subprocess.run(
        [found, "-p", "process.execPath"], capture_output=True, text=True, check=False
    )
    return result.stdout.strip() if result.returncode == 0 else None


NODE = _node()


needs_node = pytest.mark.skipif(NODE is None, reason="Node is not installed")


@dataclass
class World:
    root: Path
    home: Path
    state: Path
    fakes: Path
    env: dict[str, str]

    def run(
        self, *args: str, cwd: Path | None = None, **env: str
    ) -> subprocess.CompletedProcess[str]:
        assert NODE is not None
        return subprocess.run(
            [NODE, str(LAUNCHER), *args],
            cwd=cwd or self.root,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.root), *args], env=self.env, check=True)

    def calls(self, tool: str) -> list[dict[str, Any]]:
        path = self.state / "calls.jsonl"
        if not path.exists():
            return []
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [line for line in lines if line["tool"] == tool]

    def argv(self, tool: str) -> list[list[str]]:
        return [call["argv"] for call in self.calls(tool)]


def _world(base: Path) -> World:
    """A fresh project, HOME and set of fake tools under ``base``."""
    state = base / "state"
    state.mkdir(parents=True)
    fakes = base / "fakes"
    for name in ("uv", "claude", "cursor-agent"):
        fake_tools.wrapper(fakes, name)
    system = base / "system"
    system.mkdir()
    git = shutil.which("git")
    assert git is not None
    (system / "git").symlink_to(git)
    home = base / "home"
    home.mkdir()
    root = base / "project"
    root.mkdir()
    path = [fakes, state / "bin-installed", system, Path("/usr/bin"), Path("/bin")]
    env = {
        "PATH": os.pathsep.join(str(item) for item in path),
        "HOME": str(home),
        "FAKE_TOOLS_STATE": str(state),
        "KOKU_DATA_DIR": str(base / "data"),
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    world = World(root=root.resolve(), home=home, state=state, fakes=fakes, env=env)
    world.git("init", "-q")
    return world


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@needs_node
def test_install_registers_both_hosts_and_a_second_install_changes_no_file(
    tmp_path: Path,
) -> None:
    world = _world(tmp_path / "first")
    settings = _write(
        world.root / ".claude" / "settings.local.json",
        json.dumps({"model": "opus", "permissions": {"allow": ["Bash(ls)"]}}),
    )
    cursor = _write(
        world.root / ".cursor" / "mcp.json",
        json.dumps({"mcpServers": {"other": {"command": "other"}}}),
    )
    result = world.run("install", "--host", "claude,cursor")
    assert result.returncode == 0, result.stderr

    install = next(argv for argv in world.argv("uv") if argv[:2] == ["tool", "install"])
    assert install[:6] == ["tool", "install", "--python", "3.14", "--reinstall-package", "koku"]
    assert install[-2:] == ["--editable", str(REPO)]
    # The launcher pins uv to the runtime packages in poetry.lock.
    [[constraints]] = world.argv("uv-constraints")
    assert re.search(r"^duckdb==2\.0\.\S+$", constraints, re.MULTILINE)
    assert not re.search(r"^(pytest|ruff|mypy)==", constraints, re.MULTILINE)
    assert world.argv("koku") == [["doctor"], ["setup", str(world.root)]]

    launch = [
        "-u",
        "PYTHONPATH",
        "-u",
        "PYTHONHOME",
        str(world.state / "bin-installed" / "koku-shim"),
    ]
    claude = world.calls("claude")
    assert [call["argv"][:2] for call in claude] == [["mcp", "remove"], ["mcp", "add-json"]]
    assert {Path(call["cwd"]).resolve() for call in claude} == {world.root}
    assert claude[1]["argv"][-2:] == ["--scope", "local"]
    assert json.loads(claude[1]["argv"][3]) == {
        "type": "stdio",
        "command": "/usr/bin/env",
        "args": launch,
    }
    assert _json(settings) == {
        "model": "opus",
        "permissions": {"allow": ["Bash(ls)", *CLAUDE_RULES]},
    }
    assert _json(cursor)["mcpServers"] == {
        "other": {"command": "other"},
        "koku": {
            "type": "stdio",
            "command": "/usr/bin/env",
            "args": launch,
            "env": {"KOKU_ROOT": "${workspaceFolder}"},
        },
    }
    assert _json(world.home / ".cursor" / "cli-config.json") == {
        "version": 1,
        "permissions": {"allow": CURSOR_RULES},
    }
    exclude = (world.root / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert "/.claude/settings.local.json\n" in exclude
    assert "/.cursor/mcp.json\n" in exclude
    assert "koku engine" in result.stdout

    world = _world(tmp_path / "again")
    assert world.run("install", "--host", "all").returncode == 0
    files = [
        world.root / ".claude" / "settings.local.json",
        world.root / ".cursor" / "mcp.json",
        world.home / ".cursor" / "cli-config.json",
        world.root / ".git" / "info" / "exclude",
    ]
    before = [path.read_text(encoding="utf-8") for path in files]
    again = world.run("install", "--host", "all")
    assert again.returncode == 0, again.stderr
    assert [path.read_text(encoding="utf-8") for path in files] == before
    assert "already up to date" in again.stdout
