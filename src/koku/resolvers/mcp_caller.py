"""A connector reached as an MCP client over stdio (ADR-051).

The user's connector is a command they already run (for Atlassian or Slack, typically a small
bridge that holds the sign-in). koku starts it as a child process, calls one tool at a time,
and stops it when the engine asks. koku stores no credential: the child gets only the
environment variables ``connectors.yaml`` names, plus the minimum a process needs.

The MCP SDK is asynchronous; a private event loop in a background thread keeps one session
open so several calls share one process.

Sensitivity handling: arguments and answers are user content and are not logged. A failure is
reported as ``CTX-RES-050`` only.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import Mapping
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from koku.resolvers.adapter import RemoteError
from koku.security import policy

_TIMEOUT_S = 30.0
#: A connector is a data tool (Slack, Jira, Confluence). A model runtime or an agent is never one
#: (ADR-066): koku reaches models only through ``mining.cli_provider``, and never connects to
#: another agent. Matched on the command's program name.
NOT_CONNECTORS = frozenset(
    {
        "aider",
        "claude",
        "codex",
        "copilot",
        "cursor-agent",
        "gemini",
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
_BASE_ENV = ("PATH", "HOME", "USER", "LANG", "TMPDIR", "SYSTEMROOT")


def refuse_non_connector(command: tuple[str, ...]) -> None:
    """Refuse (``CTX-SEC-062``) an empty command or one whose program is a model or an agent."""
    if not command or Path(command[0]).name in NOT_CONNECTORS:
        policy.count(policy.Gate.CONNECTOR, policy.Decision(allowed=False, code="model_or_agent"))
        raise RemoteError("CTX-SEC-062")
    policy.count(policy.Gate.CONNECTOR, policy.ALLOWED)


class McpCaller:
    """Calls the tools of one stdio MCP server."""

    def __init__(self, command: tuple[str, ...], env: tuple[str, ...] = ()) -> None:
        refuse_non_connector(command)
        self._command = command
        self._env = env
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stack: AsyncExitStack | None = None
        self._session: Any = None
        self._lock = threading.Lock()

    def call(self, tool: str, arguments: Mapping[str, object]) -> object:
        """Run ``tool``. The answer is the structured content, else the JSON in the first text."""
        with self._lock:
            try:
                return self._run(self._call(tool, dict(arguments)))
            except RemoteError:
                raise
            except Exception:
                self.close()
                raise RemoteError("CTX-RES-050") from None

    def close(self) -> None:
        """Stop the connector process and the loop. Safe to call twice."""
        loop, thread, stack = self._loop, self._thread, self._stack
        self._loop = self._thread = self._stack = self._session = None
        if loop is None:
            return
        try:
            if stack is not None:
                asyncio.run_coroutine_threadsafe(stack.aclose(), loop).result(timeout=5)
        except Exception:  # noqa: S110 - closing a dead connector is not an error
            pass
        loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=5)

    def _run(self, coroutine: Any) -> object:  # noqa: ANN401
        if self._loop is None:
            loop = asyncio.new_event_loop()
            thread = threading.Thread(target=loop.run_forever, name="koku-connector", daemon=True)
            thread.start()
            self._loop, self._thread = loop, thread
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        return future.result(timeout=_TIMEOUT_S)

    async def _call(self, tool: str, arguments: dict[str, object]) -> object:
        from mcp import ClientSession, StdioServerParameters  # noqa: PLC0415
        from mcp.client.stdio import stdio_client  # noqa: PLC0415

        if self._session is None:
            stack = AsyncExitStack()
            env = {
                name: os.environ[name] for name in (*_BASE_ENV, *self._env) if name in os.environ
            }
            params = StdioServerParameters(
                command=self._command[0], args=list(self._command[1:]), env=env
            )
            read, write = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            self._stack, self._session = stack, session
        result = await self._session.call_tool(tool, arguments)
        if getattr(result, "isError", False):
            raise RemoteError("CTX-RES-050")
        structured = getattr(result, "structuredContent", None)
        if structured is not None:
            return structured
        for block in getattr(result, "content", ()):
            text = getattr(block, "text", None)
            if isinstance(text, str):
                try:
                    return json.loads(text)
                except ValueError:
                    return {"text": text}
        raise RemoteError("CTX-RES-050")
