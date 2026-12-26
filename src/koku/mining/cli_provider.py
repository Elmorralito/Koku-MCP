"""CLI-driven T3 providers: Claude Code and Cursor CLI headless print mode (ADR-015).

Neither client reads or sends an API key by default. ``ClaudeCliClient`` shells out to
``claude -p``, which authenticates however the installed CLI already does (OAuth, keychain,
enterprise SSO); this module never touches that auth. ``CursorCliClient`` shells out to
``cursor-agent -p``, which — unlike ``claude`` — needs ``CURSOR_API_KEY`` set even when the
CLI's own interactive login succeeds (verified against the real binaries on 2026-10-29; the
constructor refuses to start a process otherwise, to fail fast instead of after a slow
subprocess error). Both run with every file and shell tool disabled or denied by default and
with their working directory pinned to an isolated throwaway path, never the environment
root, since the section text travels in the prompt, not through file access.

Sensitivity handling: the section text leaves this process on the child's stdin, and the
Cursor key leaves it as ``CURSOR_API_KEY`` in the child environment. Neither is placed in
argv, where other local processes could read it. The working directory is a private
directory from ``tempfile.mkdtemp``, never the shared temp directory and never the
environment root. ``chat`` refuses the call (``CTX-SEC-061``) unless the remote gate allows
the label. Nothing here is logged; failures carry codes and fixed phrases, never the
section text, the prompt or the raw reply.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from koku.mining.errors import MiningError
from koku.mining.remote_gate import AuditLog, authorize_remote
from koku.model.enums import Sensitivity
from koku.security import policy

_UNAVAILABLE = "CTX-MIN-040"
#: The four built-in programs koku may run to reach a model (ADR-073): the user's own Claude Code,
#: Cursor, GitHub Copilot, or Gemini CLI. Optional third-party synthesis plugins live outside core
#: and run strictly through ``ProviderMembrane``; any other binary here is refused before exec.
MODEL_CLIS = frozenset({"claude", "cursor-agent", "copilot", "gemini"})
#: These CLIs have no schema-constrained mode (docs/v1/17 §3), so the schema and its field
#: meanings must be spelled out in the prompt text, not merely attached as data.
_SCHEMA_PREAMBLE = (
    "Output exactly one JSON object matching this JSON Schema, and nothing else: no code "
    "fence, no leading or trailing prose.\n\n{schema}"
)


@dataclass(frozen=True, slots=True)
class CliModel:
    """A model name for a CLI tier and the CLI version pinned at construction.

    There is no local model file to pin a digest against (ADR-005 T3 runs remotely); the
    version is recorded for provenance and to notice an unexpected CLI upgrade between runs,
    not re-checked on every call.
    """

    name: str
    cli_version: str


def require_model_cli(binary: str) -> None:
    """Refuse (``CTX-SEC-062``) any model program but the four allowed CLIs (ADR-073)."""
    if Path(binary).name not in MODEL_CLIS:
        policy.count(policy.Gate.MODEL_CLI, policy.Decision(allowed=False, code="not_a_model_cli"))
        raise MiningError(
            "CTX-SEC-062",
            "built-in CLI models run only through claude, cursor-agent, copilot, or gemini",
        )
    policy.count(policy.Gate.MODEL_CLI, policy.ALLOWED)


def _run(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout: float,
    unavailable_message: str,
    stdin_text: str | None = None,
    extra_env: Mapping[str, str] | None = None,
    json_output: bool = True,
) -> dict[str, object]:
    require_model_cli(argv[0])
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    try:
        proc = subprocess.run(  # noqa: S603 - argv is built here, never from section text
            argv,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            input=stdin_text,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise MiningError(_UNAVAILABLE, unavailable_message) from None
    text = proc.stdout.strip()
    if not json_output:
        if proc.returncode != 0 or not text:
            raise MiningError(_UNAVAILABLE, unavailable_message)
        return {"result": text}
    if not text.startswith("{"):
        raise MiningError(_UNAVAILABLE, unavailable_message)
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        raise MiningError(_UNAVAILABLE, unavailable_message) from None
    if not isinstance(body, dict):
        raise MiningError(_UNAVAILABLE, unavailable_message)
    return body


def _result(body: Mapping[str, object], unavailable_message: str) -> str:
    if body.get("is_error"):
        raise MiningError(_UNAVAILABLE, unavailable_message)
    result = body.get("result")
    if not isinstance(result, str):
        raise MiningError(_UNAVAILABLE, unavailable_message)
    return result


def _version(binary: str, unavailable_message: str) -> str:
    require_model_cli(binary)
    try:
        proc = subprocess.run(  # noqa: S603
            [binary, "--version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10.0,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise MiningError(_UNAVAILABLE, unavailable_message) from None
    version = proc.stdout.strip()
    if proc.returncode != 0 or not version:
        raise MiningError(_UNAVAILABLE, unavailable_message)
    return version


class ClaudeCliClient:
    """Drives ``claude -p`` for T3a/T3b mining (default, per ADR-015).

    Every built-in tool is disabled (``--tools ""``), no MCP server is loaded
    (``--strict-mcp-config`` with none given), sessions are not persisted, and the process
    runs in an isolated directory so neither a real MCP config nor a ``CLAUDE.md`` from the
    environment root reaches the call. A per-call cost ceiling bounds a runaway section.
    """

    def __init__(
        self,
        binary: str = "claude",
        *,
        timeout: float = 120.0,
        max_cost_usd: float = 0.05,
        workdir: Path | None = None,
    ) -> None:
        self._binary = binary
        self._timeout = timeout
        self._max_cost_usd = max_cost_usd
        self._workdir = _private_workdir() if workdir is None else workdir

    def pin(self, model: str) -> CliModel:
        """Pin ``model`` (an alias like ``haiku``/``sonnet``, or a full model name)."""
        return CliModel(model, _version(self._binary, "claude cli unavailable"))

    def chat(
        self,
        model: CliModel,
        system: str,
        user: str,
        schema: Mapping[str, object],
        *,
        sensitivity: Sensitivity = Sensitivity.INTERNAL,
        remote_enabled: bool = False,
        audit: AuditLog | None = None,
    ) -> str:
        """One headless turn. The prompt is on stdin. The gate runs before any process."""
        authorize_remote(
            sensitivity,
            remote_enabled=remote_enabled,
            audit=audit or AuditLog(),
        )
        prompt = f"{system}\n\n{_SCHEMA_PREAMBLE.format(schema=json.dumps(dict(schema)))}\n\n{user}"
        argv = [
            self._binary,
            "-p",
            "--output-format",
            "json",
            "--model",
            model.name,
            "--tools",
            "",
            "--strict-mcp-config",
            "--setting-sources",
            "user",
            "--no-session-persistence",
            "--max-budget-usd",
            str(self._max_cost_usd),
        ]
        body = _run(
            argv,
            cwd=self._workdir,
            timeout=self._timeout,
            unavailable_message="claude cli call failed",
            stdin_text=prompt,
        )
        return _result(body, "claude cli call failed")


class CursorCliClient:
    """Drives ``cursor-agent -p`` for the Composer-family alternative tier (ADR-015).

    Requires ``CURSOR_API_KEY``: unlike ``claude``, ``cursor-agent -p`` does not use the
    interactive CLI login even when ``cursor-agent status`` reports logged in (verified
    2026-10-29). No ``--force``/``--yolo`` is passed, so a proposed file or shell action is
    never applied; ``--sandbox enabled`` and an isolated ``--workspace`` are defense in depth
    on top of that, not a substitute for it.
    """

    def __init__(
        self,
        binary: str = "cursor-agent",
        *,
        api_key: str | None,
        timeout: float = 120.0,
        workdir: Path | None = None,
    ) -> None:
        if not api_key:
            raise MiningError(_UNAVAILABLE, "cursor-agent needs CURSOR_API_KEY in print mode")
        self._binary = binary
        self._api_key = api_key
        self._timeout = timeout
        self._workdir = _private_workdir() if workdir is None else workdir

    def pin(self, model: str) -> CliModel:
        """Pin ``model`` (e.g. ``composer-1``, ``sonnet-4.5``, ``gpt-5``)."""
        return CliModel(model, _version(self._binary, "cursor-agent cli unavailable"))

    def chat(
        self,
        model: CliModel,
        system: str,
        user: str,
        schema: Mapping[str, object],
        *,
        sensitivity: Sensitivity = Sensitivity.INTERNAL,
        remote_enabled: bool = False,
        audit: AuditLog | None = None,
    ) -> str:
        """One headless turn. The key is in the child environment and the prompt is on stdin."""
        authorize_remote(
            sensitivity,
            remote_enabled=remote_enabled,
            audit=audit or AuditLog(),
        )
        prompt = f"{system}\n\n{_SCHEMA_PREAMBLE.format(schema=json.dumps(dict(schema)))}\n\n{user}"
        argv = [
            self._binary,
            "-p",
            "--output-format",
            "json",
            "--model",
            model.name,
            "--sandbox",
            "enabled",
            "--trust",
            "--workspace",
            str(self._workdir),
        ]
        body = _run(
            argv,
            cwd=self._workdir,
            timeout=self._timeout,
            unavailable_message="cursor-agent cli call failed",
            stdin_text=prompt,
            extra_env={"CURSOR_API_KEY": self._api_key},
        )
        return _result(body, "cursor-agent cli call failed")


def _private_workdir() -> Path:
    """A 0700 directory created for this client, not the shared temp directory itself."""
    return Path(tempfile.mkdtemp(prefix="koku-cli-"))


class CopilotCliClient:
    """Drives the GitHub Copilot CLI (``copilot``) non-interactively (ADR-066).

    The prompt is piped on stdin, which GitHub documents as starting a non-interactive session;
    ``-s`` prints only the response and ``--no-ask-user`` never waits for a person. Shell and file
    writes are denied (``--deny-tool``), and with no permission flags any other tool that needs
    approval is denied as well. The process runs in an isolated empty directory. Authentication is
    the CLI's own (its login, or ``COPILOT_GITHUB_TOKEN`` / ``GH_TOKEN``); koku reads no token.
    Written from GitHub's CLI reference; not yet run against an installed ``copilot`` binary.
    """

    def __init__(
        self, binary: str = "copilot", *, timeout: float = 120.0, workdir: Path | None = None
    ) -> None:
        require_model_cli(binary)
        self._binary = binary
        self._timeout = timeout
        self._workdir = _private_workdir() if workdir is None else workdir

    def pin(self, model: str) -> CliModel:
        """Pin ``model`` (a Copilot model name, e.g. ``claude-haiku-4.5``)."""
        return CliModel(model, _version(self._binary, "copilot cli unavailable"))

    def chat(
        self,
        model: CliModel,
        system: str,
        user: str,
        schema: Mapping[str, object],
        *,
        sensitivity: Sensitivity = Sensitivity.INTERNAL,
        remote_enabled: bool = False,
        audit: AuditLog | None = None,
    ) -> str:
        """One non-interactive turn. The prompt is on stdin. The gate runs before any process."""
        authorize_remote(
            sensitivity,
            remote_enabled=remote_enabled,
            audit=audit or AuditLog(),
        )
        prompt = f"{system}\n\n{_SCHEMA_PREAMBLE.format(schema=json.dumps(dict(schema)))}\n\n{user}"
        argv = [
            self._binary,
            "-s",
            "--no-ask-user",
            "--model",
            model.name,
            "--deny-tool=shell",
            "--deny-tool=write",
        ]
        body = _run(
            argv,
            cwd=self._workdir,
            timeout=self._timeout,
            unavailable_message="copilot cli call failed",
            stdin_text=prompt,
            json_output=False,
        )
        return _result(body, "copilot cli call failed")


class GeminiCliClient:
    """Drives the Gemini CLI (``gemini -p``) non-interactively (ADR-073).

    The prompt is piped on stdin so user content never enters argv, and the process runs inside
    an isolated throwaway working directory. Authentication is the CLI's own; koku reads no key.
    """

    def __init__(
        self, binary: str = "gemini", *, timeout: float = 120.0, workdir: Path | None = None
    ) -> None:
        require_model_cli(binary)
        self._binary = binary
        self._timeout = timeout
        self._workdir = _private_workdir() if workdir is None else workdir

    def pin(self, model: str) -> CliModel:
        """Pin ``model`` (a Gemini CLI model name)."""
        return CliModel(model, _version(self._binary, "gemini cli unavailable"))

    def chat(
        self,
        model: CliModel,
        system: str,
        user: str,
        schema: Mapping[str, object],
        *,
        sensitivity: Sensitivity = Sensitivity.INTERNAL,
        remote_enabled: bool = False,
        audit: AuditLog | None = None,
    ) -> str:
        """One non-interactive turn. Prompt travels on stdin; remote gate runs before exec."""
        authorize_remote(
            sensitivity,
            remote_enabled=remote_enabled,
            audit=audit or AuditLog(),
        )
        prompt = f"{system}\n\n{_SCHEMA_PREAMBLE.format(schema=json.dumps(dict(schema)))}\n\n{user}"
        argv = [self._binary, "-p", "", "--model", model.name, "--output-format", "text"]
        body = _run(
            argv,
            cwd=self._workdir,
            timeout=self._timeout,
            unavailable_message="gemini cli call failed",
            stdin_text=prompt,
            json_output=False,
        )
        return _result(body, "gemini cli call failed")
