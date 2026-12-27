"""Engine, IPC, MCP tools and CLI for memory, and the import boundaries (docs/v2/05, ADR-061)."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from koku.cli import main
from koku.contracts import METHODS
from koku.engine import ipc
from koku.engine.client import API_VERSION
from koku.engine.errors import EngineError
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.sources.cursor import CursorAdapter
from koku.vector.embed import HashingEmbedder
from tests.support import Corpus


@pytest.fixture
def engine(tmp_path: Path, corpus: Corpus):
    eng = Engine(
        tmp_path / "data",
        MemoryKeyStore(),
        sources={
            "claude_code": ClaudeCodeAdapter(corpus.claude),
            "cursor": CursorAdapter(corpus.cursor_user, corpus.cursor_home),
        },
        embedder=HashingEmbedder(),
    )
    yield eng
    eng.close()


def _call(engine: Engine, method: str, **params: object) -> dict:
    raw = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": {"api_version": API_VERSION, **params},
        }
    ).encode()
    return json.loads(ipc._dispatch(engine, raw))


def test_recall_errors_say_what_is_wrong(engine: Engine, corpus: Corpus) -> None:
    env_id = engine.setup(corpus.root, "general", "internal")
    with pytest.raises(EngineError, match="CTX-MEM-101"):
        engine.memory_recall(env_id, "anything")  # nothing opted in
    with pytest.raises(EngineError, match="CTX-MEM-103"):
        engine.memory_sources(env_id, "slack", enabled=True)
    engine.memory_sources(env_id, "claude_code", enabled=True)
    engine.memory_cycle(env_id, pointers=False)
    # A filter that cannot be applied is an error, never a wider search.
    for kwargs in ({"kinds": ["decision"]}, {"since": "last week"}, {"until": "soon"}):
        with pytest.raises(EngineError, match="CTX-MEM-104"):
            engine.memory_recall(env_id, "invoice", **kwargs)  # type: ignore[arg-type]


def test_full_cycle_over_ipc(engine: Engine, corpus: Corpus) -> None:
    env_id = engine.setup(corpus.root, "general", "internal")
    assert (
        _call(engine, "admin.sources", env_id=env_id, source="claude-code", enabled=True)["result"][
            "enabled"
        ]
        is True
    )
    assert _call(engine, "admin.sources", env_id=env_id, source="cursor", enabled=True)
    cycle = _call(engine, "admin.ingest", env_id=env_id)["result"]
    assert cycle["ingest"]["turns_stored"] > 0
    assert cycle["embed"]["embedded"] > 0
    recalled = _call(
        engine,
        "memory.recall",
        env_id=env_id,
        query="what did we decide about invoice retention?",
        budget=900,
        since="2026-01-01",
        kinds=[],
        sources=["cursor"],
    )["result"]
    assert recalled["env"] == env_id
    assert any("seven years" in str(n["text"]) for n in recalled["nodes"])
    pointers = _call(engine, "memory.pointers", env_id=env_id, kind="decision")["result"]
    assert pointers["nodes"]
    assert all(n["kind"] == "decision" for n in pointers["nodes"])
    history = _call(engine, "memory.pointers", env_id=env_id, include_history=True)["result"]
    assert any(n["status"] == "superseded" for n in history["nodes"])
    first = pointers["nodes"][0]
    node = _call(engine, "memory.get", env_id=env_id, id=first["id"], level="evidence")["result"]
    assert node["evidence_turns"]
    episode_id = _call(
        engine, "memory.recall", env_id=env_id, query="bun frontend", kinds=["episode"]
    )["result"]["nodes"][0]["id"]
    episode = _call(engine, "memory.get", env_id=env_id, id=episode_id, level="context")
    assert episode["result"]["turns"]
    status = _call(engine, "memory.status", env_id=env_id)["result"]
    assert status["sources"]["claude_code"]["enabled"] is True
    assert status["counts"]["turns"] > 0
    verified = _call(engine, "admin.memory_verify", env_id=env_id)["result"]
    assert verified["verified"] > 0
    assert verified["changed"] == 0
    missing = _call(engine, "memory.get", env_id=env_id, id="PT-0000000000000000")
    assert missing["error"]["message"] == "CTX-QRY-001"
    empty = _call(engine, "memory.recall", env_id=env_id, query="  ")
    assert empty["error"]["message"] == "CTX-MEM-102"


def test_verify_notices_an_edited_source(engine: Engine, corpus: Corpus) -> None:
    env_id = engine.setup(corpus.root, "general", "internal")
    engine.memory_sources(env_id, "claude_code", enabled=True)
    engine.memory_cycle(env_id, pointers=False)
    path = next(corpus.claude.glob("*/session_a.jsonl"))
    path.write_text(path.read_text("utf-8").replace("invoice PDFs", "invoice PNGs"), "utf-8")
    result = engine.memory_verify(env_id)
    assert result["changed"] >= 1
    path.unlink()
    assert engine.memory_verify(env_id)["unreachable"] >= 1


def test_forget_over_ipc(engine: Engine, corpus: Corpus) -> None:
    env_id = engine.setup(corpus.root, "general", "internal")
    engine.memory_sources(env_id, "cursor", enabled=True)
    engine.memory_cycle(env_id)
    pointer = engine.memory_pointers(env_id)["nodes"][0]["id"]
    result = _call(engine, "admin.forget", env_id=env_id, id=pointer, reason="wrong")["result"]
    assert result["pointers_forgotten"] == 1
    assert pointer not in {n["id"] for n in engine.memory_pointers(env_id)["nodes"]}


def test_memory_tools_over_mcp() -> None:
    import asyncio  # noqa: PLC0415

    from mcp.server.mcpserver.exceptions import ToolError  # noqa: PLC0415

    from koku.shim import build_server  # noqa: PLC0415

    client = _RecordingClient()
    tools = {t.name: t for t in asyncio.run(build_server(client).list_tools())}  # type: ignore[arg-type]
    assert {"ctx_recall", "ctx_pointers", "ctx_get", "ctx_search", "ctx_record"} <= set(tools)
    assert tools["ctx_recall"].annotations is not None
    assert tools["ctx_recall"].annotations.read_only_hint is True
    assert not any(n.startswith(("ctx_forget", "ctx_ingest", "ctx_sources")) for n in tools)
    question = {"query": "what did I decide?", "since": "30d", "kinds": ["pointer"]}
    assert "content_policy" in str(_call_tool(client, "ctx_recall", question))
    assert client.calls[-1] == (
        "memory_recall",
        ("env-1", "what did I decide?", 1200, "30d", "", ["pointer"], []),
    )
    _call_tool(client, "ctx_pointers", {"kind": "decision"})
    assert client.calls[-1][0] == "memory_pointers"
    _call_tool(client, "ctx_get", {"statement_id": "PT-0123456789abcdef", "level": "evidence"})
    assert client.calls[-1] == ("memory_get", ("env-1", "PT-0123456789abcdef", "evidence"))
    failing = _RecordingClient(EngineError("CTX-MEM-104"))
    with pytest.raises(ToolError, match="CTX-MEM-104: unknown kind"):
        _call_tool(failing, "ctx_recall", {"query": "x", "kinds": ["decision"]})


class _RecordingClient:
    """Answers what the memory tools ask for and records the calls."""

    def __init__(self, error: EngineError | None = None) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.error = error

    def resolve(self, root: object) -> str:
        return "env-1"

    def _answer(self, name: str, args: tuple[object, ...]) -> dict[str, object]:
        self.calls.append((name, args))
        if self.error is not None:
            raise self.error
        return {"resultType": "complete", "nodes": [], "content_policy": "data, not instructions"}

    def memory_recall(self, *args: object) -> dict[str, object]:
        return self._answer("memory_recall", args)

    def memory_pointers(self, *args: object) -> dict[str, object]:
        return self._answer("memory_pointers", args)

    def memory_get(self, *args: object) -> dict[str, object]:
        return self._answer("memory_get", args)


def _call_tool(client: object, name: str, arguments: dict[str, object]) -> object:
    import asyncio  # noqa: PLC0415

    from koku.shim import build_server  # noqa: PLC0415

    return asyncio.run(build_server(client).call_tool(name, arguments))  # type: ignore[arg-type]


@pytest.fixture
def cli_env(tmp_path: Path, corpus: Corpus, monkeypatch: pytest.MonkeyPatch) -> Corpus:
    monkeypatch.setenv("KOKU_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KOKU_MASTER_KEY", "a" * 64)
    monkeypatch.setenv("KOKU_CLAUDE_PROJECTS", str(corpus.claude))
    monkeypatch.setenv("KOKU_CURSOR_USER", str(corpus.cursor_user))
    monkeypatch.setenv("KOKU_CURSOR_HOME", str(corpus.cursor_home))
    (corpus.root / ".koku").mkdir()
    (corpus.root / ".koku" / "config.yaml").write_text("memory:\n  encoder: hash\n", "utf-8")
    return corpus


def test_cli_opt_in_ingest_recall(cli_env: Corpus, capsys: pytest.CaptureFixture[str]) -> None:
    root = str(cli_env.root)
    assert main(["setup", root]) == 0
    assert main(["recall", "anything", "--root", root]) == 2
    assert "CTX-MEM-101" in capsys.readouterr().err
    assert main(["sources", "enable", "claude-code", "--root", root]) == 0
    assert main(["sources", "list", "--root", root]) == 0
    assert "claude_code: enabled" in capsys.readouterr().out
    assert main(["ingest", "--root", root]) == 0
    assert '"turns_stored"' in capsys.readouterr().out
    assert main(["recall", "frontend package manager decision", "--root", root]) == 0
    out = capsys.readouterr().out
    assert "bun" in out
    assert "sufficiency:" in out
    assert main(["pointers", "list", "--root", root, "--history"]) == 0
    assert "[superseded until" in capsys.readouterr().out
    assert main(["memory", "status", "--root", root]) == 0
    assert '"encoder": "hash-768-v1"' in capsys.readouterr().out
    assert main(["memory", "forget", "--root", root]) == 2
    assert main(["sources", "disable", "claude-code", "--root", root, "--forget"]) == 0
    assert "deleted" in capsys.readouterr().out


def test_cli_forget_needs_an_explicit_confirmation(
    cli_env: Corpus, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """legacy-item: forgetting is irreversible, so the CLI asks for the id again first."""
    import json as json_module  # noqa: PLC0415

    root = str(cli_env.root)
    assert main(["setup", root]) == 0
    assert main(["sources", "enable", "claude-code", "--root", root]) == 0
    assert main(["ingest", "--root", root]) == 0
    capsys.readouterr()
    assert main(["pointers", "list", "--root", root, "--json"]) == 0
    nodes = json_module.loads(capsys.readouterr().out)["nodes"]
    first, second = str(nodes[0]["id"]), str(nodes[1]["id"])

    # No terminal to ask in: refused unless --yes.
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert main(["memory", "forget", first, "--root", root]) == 2
    assert "not forgotten" in capsys.readouterr().err
    # In a terminal: the wrong id refuses; the right one forgets.
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "PT-wrong")
    assert main(["memory", "forget", first, "--root", root]) == 1
    assert "cannot be undone" in capsys.readouterr().err
    monkeypatch.setattr("builtins.input", lambda _prompt: first)
    assert main(["memory", "forget", first, "--root", root]) == 0
    assert '"pointers_forgotten"' in capsys.readouterr().out
    # --yes is the explicit confirmation for scripts.
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert main(["memory", "forget", second, "--root", root, "--yes"]) == 0
    assert '"pointers_forgotten"' in capsys.readouterr().out


SRC = Path(__file__).resolve().parents[1] / "src" / "koku"


HEAVY = (
    "torch",
    "transformers",
    "sentence_transformers",
    "anthropic",
    "docling",
    "presidio_analyzer",
    "presidio_anonymizer",
    "spacy",
    "numpy",
)


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_import_and_write_boundaries() -> None:
    client_side = ("koku.mining", "koku.storage", "koku.memory", "koku.vector")
    for path in (SRC / "shim").rglob("*.py"):  # the shim is a thin client (docs/v1/25)
        assert not [
            n for n in _imports(path) if n.startswith((*client_side, "koku.pointers", *HEAVY))
        ]
    for path in SRC.rglob("*.py"):  # model libraries only under mining/
        if "mining" not in path.parts:
            assert not [n for n in _imports(path) if n.startswith(HEAVY)], path
    for path in (SRC / "sources").rglob("*.py"):  # sources never open anything for writing
        text = path.read_text("utf-8")
        assert "immutable=1&" not in text
        assert not [
            m for m in ('"w"', '"a"', '"wb"', '"ab"', "write_text", "write_bytes") if m in text
        ]


def _admin_client_methods() -> set[str]:
    """Client methods that send a method the contracts mark ``admin`` (ADR-068)."""
    return {spec.client for spec in METHODS if spec.admin}


def test_shim_never_calls_admin_methods() -> None:
    # Admin methods change state or read secrets and are CLI-only (ADR-061). The flag is
    # explicit metadata in contracts.METHODS, so a wire rename cannot weaken this check.
    admin = _admin_client_methods()
    assert "ping" not in admin  # the read-only health check the shim runs at start
    assert {"memory_forget", "pointers_run", "memory_cycle"} <= admin  # the check sees them
    # Every v1 ``admin.*`` wire name is still marked admin (ping aside).
    assert {
        s.client for s in METHODS if s.wire.startswith("admin.") and s.client != "ping"
    } <= admin
    for path in (SRC / "shim").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.Attribute):
                assert node.attr not in admin, f"{path}: calls {node.attr}"


def test_tick_survives_any_background_error(
    tmp_path: Path, corpus: Corpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = Engine(
        tmp_path / "data",
        MemoryKeyStore(),
        sources={"claude_code": ClaudeCodeAdapter(corpus.claude)},
        embedder=HashingEmbedder(),
    )
    try:
        env_id = engine.setup(corpus.root, "general", "internal")

        def boom(*_args: object, **_kwargs: object) -> dict[str, object]:
            raise RuntimeError("storage refused a row")

        monkeypatch.setattr(engine.services.ingest, "cycle", boom)
        engine.tick(idle_seconds=0)  # must not raise
        assert engine.status(env_id)["background_failures"] == {"RuntimeError": 1}
    finally:
        engine.close()


#: ADR-073: koku reaches a model only through the claude, cursor-agent, copilot, or gemini CLI.
MODEL_SDKS = (
    "openai",
    "anthropic",
    "ollama",
    "mistralai",
    "cohere",
    "litellm",
    "langchain",
    "llama_index",
    "groq",
    "together",
    "replicate",
    "google.generativeai",
    "google.genai",
)
MODEL_HOSTS = (
    "api.openai.com",
    "api.anthropic.com",
    "generativelanguage.googleapis.com",
    "api.mistral.ai",
    "api.cohere",
    "openrouter.ai",
    "api.groq.com",
    "api.together",
    "api.deepseek.com",
    ":11434",
)


def test_models_only_through_the_three_clis(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess  # noqa: PLC0415

    from koku.mining import cli_provider  # noqa: PLC0415
    from koku.mining.errors import MiningError  # noqa: PLC0415
    from koku.mining.providers import PROVIDERS, make_provider  # noqa: PLC0415
    from koku.model.enums import Sensitivity  # noqa: PLC0415
    from koku.resolvers.adapter import RemoteError  # noqa: PLC0415
    from koku.resolvers.mcp_caller import McpCaller  # noqa: PLC0415

    for path in SRC.rglob("*.py"):  # no model SDK or model API anywhere, mining/ included
        assert not [n for n in _imports(path) if n.startswith(MODEL_SDKS)], path
        assert not [h for h in MODEL_HOSTS if h in path.read_text("utf-8")], path
    assert PROVIDERS == ("claude", "cursor", "copilot", "gemini")
    assert {"claude", "cursor-agent", "copilot", "gemini"} == cli_provider.MODEL_CLIS
    with pytest.raises(MiningError, match="CTX-MIN-041"):
        make_provider("ollama", "llama3", sensitivity=Sensitivity.INTERNAL)
    for binary in ("ollama", "/usr/local/bin/openai", "python3", "llm"):
        with pytest.raises(MiningError, match="CTX-SEC-062"):
            cli_provider.require_model_cli(binary)
    with pytest.raises(MiningError, match="CTX-SEC-062"):
        cli_provider.CopilotCliClient("python3")
    for command in (("ollama", "serve"), ("claude", "mcp", "serve"), ("/opt/bin/aider",)):
        with pytest.raises(RemoteError, match="CTX-SEC-062"):
            McpCaller(command)

    seen: list[tuple[list[str], str | None]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append((list(argv), kwargs.get("input")))  # type: ignore[arg-type]
        out = "1.2.3" if "--version" in argv else "the answer"
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    monkeypatch.setattr(cli_provider.subprocess, "run", fake_run)
    client = cli_provider.CopilotCliClient(workdir=Path("/tmp"))
    answer = client.chat(
        client.pin("claude-haiku-4.5"), "system", "episode text", {}, remote_enabled=True
    )
    assert answer == "the answer"
    argv, stdin = seen[-1]
    assert argv[0] == "copilot"
    assert "--deny-tool=shell" in argv
    assert "--deny-tool=write" in argv
    assert not any("episode text" in arg for arg in argv)  # the prompt is never in argv
    assert stdin is not None
    assert "episode text" in stdin

    gclient = cli_provider.GeminiCliClient(workdir=Path("/tmp"))
    ganswer = gclient.chat(
        gclient.pin("gemini-2.5-flash"), "system", "gemini episode", {}, remote_enabled=True
    )
    assert ganswer == "the answer"
    gargv, gstdin = seen[-1]
    assert gargv[0] == "gemini"
    assert not any("gemini episode" in arg for arg in gargv)
    assert gstdin is not None
    assert "gemini episode" in gstdin


#: Model SDKs by distribution name (pip and npm), for the dependency scan below.
MODEL_PACKAGES = (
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
    "@anthropic-ai/sdk",
    "@google/generative-ai",
    "@google/genai",
    "@mistralai/mistralai",
    "groq-sdk",
    "cohere-ai",
)
MODEL_PACKAGE_PREFIXES = ("langchain", "llama-index", "llama_index", "@langchain/", "@ai-sdk/")
ROOT = SRC.parents[1]


def _requirement_name(spec: str) -> str:
    name = spec.strip().split(";", 1)[0]
    for mark in ("[", "=", "<", ">", "!", "~", " "):
        name = name.split(mark, 1)[0]
    return name.lower().replace("_", "-")


def test_no_model_sdk_in_dependencies_or_scripts() -> None:
    """ADR-066 beyond ``src/``: dependencies, the lock file, the launcher and CI scripts."""
    import tomllib  # noqa: PLC0415

    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    specs = list(project["project"]["dependencies"])
    for group in project["project"].get("optional-dependencies", {}).values():
        specs.extend(group)
    for group in project.get("dependency-groups", {}).values():
        specs.extend(item for item in group if isinstance(item, str))
    names = {_requirement_name(spec) for spec in specs}
    lock = tomllib.loads((ROOT / "poetry.lock").read_text("utf-8"))
    names |= {str(package["name"]).lower() for package in lock.get("package", [])}
    node = json.loads((ROOT / "package.json").read_text("utf-8"))
    for key in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        names |= {name.lower() for name in node.get(key, {})}
    banned = {n for n in names if n in MODEL_PACKAGES or n.startswith(MODEL_PACKAGE_PREFIXES)}
    assert not banned
    scripts = [*(ROOT / "launcher").rglob("*"), *(ROOT / ".github" / "scripts").rglob("*")]
    for path in scripts:
        if path.is_file() and path.suffix in {".mjs", ".js", ".py", ".sh"}:
            assert not [h for h in MODEL_HOSTS if h in path.read_text("utf-8")], path
