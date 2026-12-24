"""The agents' pre-tool guardrail (ADR-066, AGENTS.md): one script, three agents' hooks."""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from koku.mining.cli_provider import MODEL_CLIS
from koku.resolvers.mcp_caller import NOT_CONNECTORS
from tests.test_engine import MODEL_HOSTS

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".claude" / "hooks" / "block-external-models.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("model_guardrail", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hook = _load()


def _run(agent: str, payload: object) -> subprocess.CompletedProcess[str]:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--agent", agent],
        input=text,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_lists_match_the_code_that_enforces_adr_066() -> None:
    assert hook.MODEL_CLIS == MODEL_CLIS
    assert hook.PROGRAMS | hook.MODEL_CLIS == NOT_CONNECTORS
    for host in MODEL_HOSTS:
        if host.startswith(":"):
            assert hook.LOCAL_PORT.search(f"localhost{host}")
        else:
            assert any(domain.startswith(host) for domain in hook.HOST_DOMAINS), host


def test_runs_on_the_system_python() -> None:
    # The hooks call the system python3 (3.9 on macOS), not the project venv.
    ast.parse(SCRIPT.read_text("utf-8"), feature_version=(3, 9))


BLOCKED = [
    "curl https://api.openai.com/v1/chat/completions",
    "curl -s https://user:pw@API.Anthropic.com:443/v1/messages",
    "curl https://api.x.ai/v1/chat",
    "curl https://myco.openai.azure.com/openai/deployments",
    "curl https://bedrock-runtime.us-east-1.amazonaws.com/model/x/invoke",
    "curl https://us-central1-aiplatform.googleapis.com/v1/x:predict",
    "curl localhost:11434/api/generate",
    "curl http://127.0.0.1:1234/v1/chat/completions",
    "ollama run llama3",
    "/usr/local/bin/ollama serve",
    "cd /tmp && codex exec hi",
    'x=$(llm "hi")',
    "env FOO=1 sudo aider",
    "npm i @mistralai/mistralai",
    "npx @openai/codex@latest",
    "pipx run aider-chat",
    "uv tool run llm",
    "uvx --from aider-chat aider",
    "python3 -m aider",
    "poetry add openai",
    "pip install 'anthropic[vertex]>=0.40'",
    "python -m pip install -U langchain-openai",
    "uv pip install llama-index",
    "npm i @anthropic-ai/sdk",
    "pnpm add @ai-sdk/openai",
    "brew install ollama",
    "docker run -d -p 11434:11434 ollama/ollama",
    "podman pull docker.io/vllm/vllm-openai:latest",
    "bash -c 'ollama list'",
    "eval llm hi",
]
ALLOWED = [
    "pytest -q",
    "poetry run pytest -q",
    "git commit -m 'drop api.openai.com from docs'",
    "git log --oneline | head",
    "claude -p 'summarize'",
    "cursor-agent -p hi",
    "copilot -p hi",
    "gemini -p hi",
    "npx -y @google/gemini-cli -p hi",
    "pip install -r requirements.txt",
    "poetry add --group dev pytest",
    "npm install",
    "brew install gh",
    "docker run postgres:16",
    "cat llm-notes.md",
    "curl https://api.github.com/repos",
    "curl http://localhost:8765/health",
    "cat <<'EOF' > notes.md\ncurl https://api.openai.com\nollama run x\nEOF",
]


@pytest.mark.parametrize("command", BLOCKED)
def test_claude_refuses_a_command_that_reaches_another_model(command: str) -> None:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    assert hook.decide("claude", payload)


@pytest.mark.parametrize("command", ALLOWED)
def test_claude_lets_other_commands_through(command: str) -> None:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    assert hook.decide("claude", payload) == ""


def test_claude_web_fetch_and_mcp() -> None:
    fetch = {"tool_name": "WebFetch", "tool_input": {"url": "https://api.anthropic.com/v1/x"}}
    assert hook.decide("claude", fetch)
    other = {"tool_name": "WebFetch", "tool_input": {"url": "https://x.org"}}
    assert hook.decide("claude", other) == ""
    assert hook.decide("claude", {"tool_name": "mcp__ollama-mcp__generate", "tool_input": {}})
    assert hook.decide("claude", {"tool_name": "mcp__codex__codex", "tool_input": {}})
    assert hook.decide("claude", {"tool_name": "mcp__gemini__chat", "tool_input": {}})
    assert hook.decide("claude", {"tool_name": "mcp__koku__ctx_recall", "tool_input": {}}) == ""
    assert hook.decide("claude", {"tool_name": "mcp__atlassian__getJiraIssue"}) == ""
    assert hook.decide("claude", {"tool_name": "Read", "tool_input": {"file_path": "x"}}) == ""


def test_claude_exit_codes() -> None:
    refused = _run("claude", {"tool_name": "Bash", "tool_input": {"command": "ollama list"}})
    assert refused.returncode == 2
    assert "ADR-073" in refused.stderr
    allowed = _run("claude", {"tool_name": "Bash", "tool_input": {"command": "ls"}})
    assert allowed.returncode == 0
    assert allowed.stdout == ""


def test_cursor_shell_and_mcp() -> None:
    shell = {"hook_event_name": "beforeShellExecution", "command": "ollama run x", "cwd": "/r"}
    refused = _run("cursor", shell)
    assert refused.returncode == 2
    assert json.loads(refused.stdout)["permission"] == "deny"
    allowed = _run("cursor", {**shell, "command": "pytest -q"})
    assert allowed.returncode == 0
    assert json.loads(allowed.stdout) == {"permission": "allow"}
    mcp = {"hook_event_name": "beforeMCPExecution", "tool_name": "t", "tool_input": "{}"}
    assert hook.decide(
        "cursor", {**mcp, "mcp_server_name": "helper", "command": "claude mcp serve"}
    )
    assert hook.decide("cursor", {**mcp, "mcp_server_name": "x", "command": "npx -y codex mcp"})
    assert hook.decide("cursor", {**mcp, "mcp_server_name": "x", "url": "http://localhost:11434"})
    assert hook.decide("cursor", {**mcp, "mcp_server_name": "gemini-cli"})
    koku = {**mcp, "mcp_server_name": "koku", "command": "node launcher/koku-mcp.mjs"}
    assert hook.decide("cursor", koku) == ""


def test_copilot_tool_args() -> None:
    shell = {"toolName": "bash", "toolArgs": json.dumps({"command": "pip install openai"})}
    refused = _run("copilot", shell)
    assert refused.returncode == 2
    assert json.loads(refused.stdout)["permissionDecision"] == "deny"
    assert json.loads(refused.stdout)["permissionDecisionReason"]
    allowed = _run("copilot", {"toolName": "bash", "toolArgs": json.dumps({"command": "ls"})})
    assert allowed.returncode == 0
    assert allowed.stdout == ""
    fetch = {"tool_name": "web_fetch", "tool_input": {"url": "https://openrouter.ai/api/v1"}}
    assert hook.decide("copilot", fetch)


@pytest.mark.parametrize("agent", ["claude", "cursor", "copilot"])
def test_an_unreadable_call_is_refused(agent: str) -> None:
    assert _run(agent, "{not json").returncode == 2
    assert _run(agent, "[1, 2]").returncode == 2


def test_each_agent_runs_the_hook_and_fails_closed() -> None:
    claude = json.loads((ROOT / ".claude" / "settings.json").read_text("utf-8"))
    (entry,) = claude["hooks"]["PreToolUse"]
    assert {"Bash", "WebFetch", "mcp__.*"} <= set(entry["matcher"].split("|"))
    assert entry["hooks"][0]["onFailure"] == "block"
    assert SCRIPT.name in entry["hooks"][0]["command"]
    cursor = json.loads((ROOT / ".cursor" / "hooks.json").read_text("utf-8"))
    for event in ("beforeShellExecution", "beforeMCPExecution"):
        (item,) = cursor["hooks"][event]
        assert item["failClosed"] is True
        assert item["command"].endswith(f"{SCRIPT.name} --agent cursor")
    copilot = json.loads((ROOT / ".github" / "hooks" / "model-guardrail.json").read_text("utf-8"))
    (item,) = copilot["hooks"]["preToolUse"]
    assert item["bash"].endswith(f'{SCRIPT.name}" --agent copilot')
