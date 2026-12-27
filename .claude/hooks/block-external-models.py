#!/usr/bin/env python3
"""Pre-tool guardrail for agents working on this repository (ADR-073, AGENTS.md).

Core ``koku-mcp`` stays zero-model-SDK and zero-HTTP-model-API; built-in CLI model calls go
only through ``claude``, ``cursor-agent``, ``copilot``, or ``gemini``, while optional external
synthesis plugins live outside core and run through ``ProviderMembrane``. One script serves the
pre-tool hooks of all three agents:

- Claude Code: ``.claude/settings.json`` ``PreToolUse`` on Bash, WebFetch and MCP tools.
- Cursor: ``.cursor/hooks.json`` ``beforeShellExecution`` and ``beforeMCPExecution``
  (``--agent cursor``).
- GitHub Copilot: ``.github/hooks/model-guardrail.json`` ``preToolUse`` (``--agent copilot``).

It refuses a shell command, URL or MCP server that reaches:

- a model API host;
- a local model runtime port (11434 Ollama, 1234 LM Studio);
- a model runtime or another agent CLI;
- a model SDK or runtime install;
- a model runtime container;
- an MCP server that is a model or an agent.

Text is not a call. Heredoc bodies are ignored. A name counts only:

- as the program of a command: after ``env``, ``sudo`` or a runner such as ``npx``, ``uvx``,
  ``pipx run``, ``uv run`` or ``python -m``, or inside ``bash -c "..."`` and ``eval``;
- as a package an installer is asked to add;
- as an image a container runtime is asked to run.

A refusal exits 2, which all three agents read as "deny". A payload the script cannot read
also exits 2, so the guardrail fails closed.

It runs on the system ``python3`` (3.9 or later, standard library only), not the project venv.
The checks in the code (``MODEL_CLIS``, ``NOT_CONNECTORS``) and in CI stay the enforcement;
this stops an agent before the call. ``tests/test_agent_hooks.py`` keeps its lists in step
with the code.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from collections.abc import Iterator, Mapping, Sequence

#: Four built-in user model CLIs (ADR-073). Allowed as CLIs; refused as MCP servers.
MODEL_CLIS = frozenset({"claude", "cursor-agent", "copilot", "gemini"})
#: Model runtimes and other agent CLIs. With MODEL_CLIS this is ``NOT_CONNECTORS``.
PROGRAMS = frozenset(
    {
        "aider",
        "codex",
        "goose",
        "litellm",
        "llama-server",
        "llamafile",
        "llm",
        "lm-studio",
        "lms",
        "ollama",
        "openai",
        "vllm",
    }
)
#: Model API hosts. Each one matches itself and its subdomains.
HOST_DOMAINS = (
    "api.openai.com",
    "api.anthropic.com",
    "generativelanguage.googleapis.com",
    "aiplatform.googleapis.com",
    "openai.azure.com",
    "models.inference.ai.azure.com",
    "models.github.ai",
    "api.mistral.ai",
    "api.cohere.ai",
    "api.cohere.com",
    "openrouter.ai",
    "api.groq.com",
    "api.together.ai",
    "api.together.xyz",
    "api.deepseek.com",
    "api.x.ai",
    "api.perplexity.ai",
    "api.fireworks.ai",
    "api.replicate.com",
    "api-inference.huggingface.co",
    "router.huggingface.co",
    "api.cerebras.ai",
)
#: Model SDKs and runtimes, by package name (pip, npm, brew). Normalized: lower case, ``-``.
PACKAGES = frozenset(
    {
        "openai",
        "anthropic",
        "ollama",
        "mistralai",
        "cohere",
        "litellm",
        "groq",
        "together",
        "replicate",
        "google-generativeai",
        "google-genai",
        "llm",
        "aider-chat",
        "aider-install",
        "vllm",
        "llama-cpp-python",
        "llama.cpp",
        "lm-studio",
        "ai",
        "@anthropic-ai/sdk",
        "@google/generative-ai",
        "@google/genai",
        "@openai/codex",
        "@mistralai/mistralai",
        "cohere-ai",
        "groq-sdk",
    }
)
PACKAGE_PREFIXES = ("langchain", "llama-index", "@langchain/", "@ai-sdk/")
#: Container images that serve a model. Matched on the image name without registry or tag.
IMAGES = frozenset(
    {"ollama", "vllm", "vllm-openai", "localai", "local-ai", "text-generation-inference"}
)
LOCAL_PORT = re.compile(
    r"(?<![\w.-])(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):(?:11434|1234)(?!\d)",
    re.IGNORECASE,
)
URL_HOST = re.compile(r"\b(?:https?|wss?)://([^\s/'\"?#<>]+)", re.IGNORECASE)
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?^\s*\2\s*$", re.DOTALL | re.MULTILINE)

PREFIXES = frozenset({"env", "sudo", "exec", "time", "nohup", "command", "npx", "bunx", "uvx"})
#: Programs that run another program given after one of these subcommands.
RUNNERS: Mapping[str, frozenset[str]] = {
    "pipx": frozenset({"run"}),
    "uv": frozenset({"run", "tool"}),
    "poetry": frozenset({"run"}),
    "npm": frozenset({"exec"}),
    "pnpm": frozenset({"dlx", "exec"}),
    "yarn": frozenset({"dlx"}),
    "bun": frozenset({"x"}),
}
SHELLS = frozenset({"bash", "sh", "zsh"})
CONTAINERS = frozenset({"docker", "podman", "nerdctl"})
OPERATORS = frozenset({";", "&&", "||", "|", "&", "(", ")", ";;", "|&", "\n"})
#: Installers whose second word adds packages (pip, ``python -m pip`` and uv are read apart).
ADDS: Mapping[str, tuple[list[str], ...]] = {
    **{name: (["add"],) for name in ("poetry", "uv", "pnpm", "yarn", "bun", "pdm", "rye")},
    "npm": (["install"], ["i"], ["add"]),
    **{name: (["install"],) for name in ("brew", "pipx", "conda", "mamba")},
}
PYTHON = re.compile(r"python\d*(?:\.\d+)?")
PIP = re.compile(r"pip\d*(?:\.\d+)?")
MAX_DEPTH = 3

API = "a model API host"
PORT = "the local model runtime port (11434 or 1234)"
PROGRAM = "a model runtime or agent CLI"
INSTALL = "a model SDK or runtime install"
CONTAINER = "a model runtime container"
MCP = "an MCP server that is a model or an agent"


def model_host(host: str) -> bool:
    """Whether ``host`` (no scheme, no path) is a model API host."""
    name = host.rsplit("@", 1)[-1].lower()
    name = name.split("]", 1)[0] + "]" if name.startswith("[") else name.split(":", 1)[0]
    name = name.rstrip(".")
    if any(name == domain or name.endswith("." + domain) for domain in HOST_DOMAINS):
        return True
    first, _, parent = name.partition(".")
    if parent == "googleapis.com" and first.endswith("-aiplatform"):  # regional Vertex AI
        return True
    return first.startswith("bedrock-runtime") and name.endswith(".amazonaws.com")


def text_reason(text: str) -> str:
    """Why ``text`` reaches a model by address alone (a URL or the local port), or ``""``."""
    if any(model_host(match.group(1)) for match in URL_HOST.finditer(text)):
        return API
    if LOCAL_PORT.search(text):
        return PORT
    return ""


def program_name(token: str) -> str:
    """The bare program or package name: no path, scope, version or ``-cli`` / ``-chat``."""
    base = token.lstrip("`").rsplit("/", 1)[-1].lower()
    base = base.split("@", 1)[0] if not base.startswith("@") else base
    for suffix in ("-cli", "-chat", ".exe"):
        if base.endswith(suffix) and base[: -len(suffix)] in PROGRAMS:
            return base[: -len(suffix)]
    return base


def package_name(token: str) -> str:
    """A package spec as a normalized name: no extras, version or ``@tag``."""
    spec = token.strip().lower()
    if "://" in spec or spec.startswith(("git+", ".", "/")):
        return ""
    if spec.startswith("@"):
        scope, _, rest = spec.partition("/")
        return f"{scope}/{rest.split('@', 1)[0]}" if rest else scope
    spec = re.split(r"[\[=<>!~;@ ]", spec, maxsplit=1)[0]
    return spec.replace("_", "-")


def banned_package(token: str) -> bool:
    """Whether a package an installer was asked for is a model SDK or runtime."""
    name = package_name(token)
    if not name:
        return False
    if name in PACKAGES or name.startswith(PACKAGE_PREFIXES):
        return True
    return program_name(name) in PROGRAMS


def simple_commands(command: str) -> Iterator[list[str]]:
    """The simple commands of a shell line, split on operators."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = command.replace("(", " ( ").replace(";", " ; ").split()
    current: list[str] = []
    for token in tokens:
        if token in OPERATORS or token.endswith("$("):
            if current:
                yield current
            current = []
        else:
            current.append(token)
    if current:
        yield current


def real_argv(tokens: Sequence[str]) -> list[str]:
    """``tokens`` from the program that actually runs: after assignments, prefixes and runners."""
    i = 0
    while i < len(tokens):
        token = tokens[i]
        name = program_name(token)
        if "=" in token or token.startswith("-") or name in PREFIXES:
            i += 1
        elif name in RUNNERS and i + 1 < len(tokens) and tokens[i + 1] in RUNNERS[name]:
            i += 2
            if name == "uv" and tokens[i - 1] == "tool" and i < len(tokens) and tokens[i] == "run":
                i += 1
        else:
            break
    return list(tokens[i:])


def installed(argv: Sequence[str]) -> list[str]:
    """The packages ``argv`` asks an installer to add; empty when it is not an install."""
    prog = program_name(argv[0])
    words = list(argv[1:4])
    rest: Sequence[str] = ()
    if PIP.fullmatch(prog) and words[:1] == ["install"]:
        rest = argv[2:]
    elif PYTHON.fullmatch(prog) and words[:3] == ["-m", "pip", "install"]:
        rest = argv[4:]
    elif prog == "uv" and words[:2] in (["pip", "install"], ["tool", "install"]):
        rest = argv[3:]
    elif words[:1] in ADDS.get(prog, ()):
        rest = argv[2:]
    return [token for token in rest if not token.startswith("-")]


def image_name(token: str) -> str:
    """A container image reference without registry, tag or digest."""
    return token.split("@", 1)[0].rsplit("/", 1)[-1].split(":", 1)[0].lower()


def command_reason(command: str, depth: int = 0) -> str:
    """Why a shell command reaches a model, or ``""``."""
    if depth == 0:
        command = HEREDOC.sub("", command)
        found = text_reason(command)
        if found:
            return found
    for tokens in simple_commands(command):
        argv = real_argv(tokens)
        if not argv:
            continue
        found = argv_reason(argv, depth)
        if found:
            return found
    return ""


def argv_reason(argv: Sequence[str], depth: int) -> str:
    """Why one simple command (from its real program on) reaches a model, or ``""``."""
    prog = program_name(argv[0])
    module = argv[2].split(".", 1)[0].lower() if argv[1:2] == ["-m"] and len(argv) > 2 else ""
    pulls = prog in CONTAINERS and argv[1:2] in (["run"], ["pull"], ["create"])
    if prog in PROGRAMS or (PYTHON.fullmatch(prog) and module in PROGRAMS):
        return PROGRAM
    if any(banned_package(token) for token in installed(argv)):
        return INSTALL
    if pulls and any(image_name(t) in IMAGES for t in argv[2:] if not t.startswith("-")):
        return CONTAINER
    nested = ""
    if prog in SHELLS and "-c" in argv[1:3]:
        nested = next(iter(argv[argv.index("-c") + 1 :]), "")
    elif prog == "eval":
        nested = " ".join(argv[1:])
    return command_reason(nested, depth + 1) if nested and depth < MAX_DEPTH else ""


def server_named_as_model(name: str) -> bool:
    """Whether an MCP server's configured name says it is a model runtime or another agent."""
    text = name.lower()
    return any(
        re.search(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9])", text) for p in PROGRAMS | MODEL_CLIS
    )


def mcp_reason(server: str, command: str = "", url: str = "") -> str:
    """Why an MCP call goes to a model or an agent: its name, its launch command or its URL."""
    if url and text_reason(url):
        return text_reason(url)
    if command:
        for tokens in simple_commands(command):
            argv = real_argv(tokens)
            if argv and program_name(argv[0]) in PROGRAMS | MODEL_CLIS:
                return MCP
            break
    return MCP if server and server_named_as_model(server) else ""


def tool_args(raw: object) -> Mapping[str, object]:
    """Tool arguments as a mapping; Copilot sends them as a JSON string."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {"command": raw}
    return raw if isinstance(raw, Mapping) else {}


def args_reason(args: Mapping[str, object]) -> str:
    """Why a tool call's arguments reach a model: a ``command`` or a ``url`` field."""
    command = args.get("command")
    if isinstance(command, str) and command_reason(command):
        return command_reason(command)
    url = args.get("url")
    if isinstance(url, str):
        return text_reason(url)
    return ""


def claude_reason(payload: Mapping[str, object]) -> str:
    """Claude Code ``PreToolUse``: ``tool_name`` and ``tool_input``."""
    tool = str(payload.get("tool_name") or "")
    data = tool_args(payload.get("tool_input"))
    if tool == "Bash":
        return command_reason(str(data.get("command") or ""))
    if tool == "WebFetch":
        return text_reason(str(data.get("url") or ""))
    if tool.startswith("mcp__"):
        return mcp_reason(tool.split("__")[1] if tool.count("__") >= 2 else "")
    return ""


def cursor_reason(payload: Mapping[str, object]) -> str:
    """Cursor ``beforeShellExecution`` (``command``) or ``beforeMCPExecution``."""
    if payload.get("hook_event_name") == "beforeMCPExecution" or "mcp_server_name" in payload:
        return mcp_reason(
            str(payload.get("mcp_server_name") or ""),
            str(payload.get("command") or ""),
            str(payload.get("url") or payload.get("mcp_server_url") or ""),
        )
    return command_reason(str(payload.get("command") or ""))


def copilot_reason(payload: Mapping[str, object]) -> str:
    """Copilot ``preToolUse``: ``toolName`` / ``toolArgs`` (or ``tool_name`` / ``tool_input``)."""
    raw = payload["toolArgs"] if "toolArgs" in payload else payload.get("tool_input")
    return args_reason(tool_args(raw))


READERS = {"claude": claude_reason, "cursor": cursor_reason, "copilot": copilot_reason}


def message(reason: str) -> str:
    """The refusal the agent and the person read."""
    return (
        f"Blocked by the koku model guardrail (AGENTS.md, ADR-073): this reaches {reason}. "
        "Core koku-mcp has zero model SDKs; built-in CLI calls use claude, cursor-agent, copilot, "
        "or gemini, and optional external synthesis plugins must go through ProviderMembrane."
    )


def decide(agent: str, payload: Mapping[str, object]) -> str:
    """The refusal message for one call, or ``""`` when it may go ahead."""
    reason = READERS[agent](payload)
    return message(reason) if reason else ""


def main(argv: Sequence[str] | None = None) -> int:
    """Read the agent's payload on stdin. Exit 2 to refuse, 0 to let the call go ahead."""
    parser = argparse.ArgumentParser(description="koku model guardrail (ADR-073)")
    parser.add_argument("--agent", choices=sorted(READERS), default="claude")
    agent = parser.parse_args(argv).agent
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise TypeError("payload is not an object")
        refusal = decide(agent, payload)
    except Exception:  # fail closed on anything unreadable
        refusal = "Blocked by the koku model guardrail: the hook could not read this call."
    if not refusal:
        if agent == "cursor":
            sys.stdout.write(json.dumps({"permission": "allow"}) + "\n")
        return 0
    if agent == "cursor":
        out = {"permission": "deny", "user_message": refusal, "agent_message": refusal}
        sys.stdout.write(json.dumps(out) + "\n")
    elif agent == "copilot":
        out = {"permissionDecision": "deny", "permissionDecisionReason": refusal}
        sys.stdout.write(json.dumps(out) + "\n")
    sys.stderr.write(refusal + "\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
