"""Shim: stdio MCP server exposing the koku tools.

Statements: ctx_search, ctx_context_for, ctx_get, ctx_record. Session memory:
ctx_recall, ctx_pointers (and ctx_get for memory ids).

The shim never opens an environment file. It talks to the engine over ``KOKU_SOCKET`` or
the default socket path (``koku engine`` listens there). It does not import
``koku.mining`` or any model client (docs/v1/25). Its environment is the first one registered for
``KOKU_ROOT``, Claude Code's ``CLAUDE_PROJECT_DIR`` or the working directory, in that order
(ADR-021, ADR-023).

Sensitivity handling: tool arguments and results contain user content. They are returned
to the MCP client and are not logged.
"""

from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ParamSpec, TypeVar

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import NoBackChannelError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, create_model

from koku.contracts.teaching import TEACH_PROMPT, TEXT_ACTIONS, render_changes
from koku.engine.client import Client, SocketClient
from koku.engine.errors import EngineError
from koku.engine.paths import socket_path

_READ = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_WRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)
_P = ParamSpec("_P")
_T = TypeVar("_T")
# docs/v1/23: the shim maps engine codes to MCP tool errors. Hints carry no user content.
_HINTS = {
    "CTX-ENV-001": "no environment for this directory; run `koku setup <root>`, "
    "which also picks up a moved one",
    "CTX-IPC-001": "the engine did not answer; start it with `koku engine` or retry",
    "CTX-KEY-001": "the environment is locked; unlock the keychain, set KOKU_MASTER_KEY, "
    "or run `koku recover` with the recovery key",
    "CTX-QRY-001": "no statement with that id",
    "CTX-QRY-002": "unknown intent or level; intents are define, why and modify",
    "CTX-REV-080": "no open confirmation with that id",
    "CTX-REV-081": "unknown action, or an edit without usable text",
    "CTX-REV-082": "the statement is gone or no longer active",
    "CTX-MEM-101": "no session source is opted in; run `koku sources enable claude-code`",
    "CTX-MEM-102": "the query is empty",
    "CTX-MEM-103": "unknown source; use claude_code or cursor",
    "CTX-MEM-104": "unknown kind (pointer, preference, episode, turn) or a date that is not "
    "YYYY-MM-DD, an ISO time or 30d/4w/6m/1y",
    "CTX-TCH-090": "that action does not apply to this node in its current state",
    "CTX-TCH-091": "the text is empty, over 280 characters, unchanged, or looks like a secret or "
    "personal data; ask the person to rephrase",
    "CTX-TCH-092": "cite existing TU- turns as evidence, or set human_asserted for the person's "
    "own words",
    "CTX-TCH-093": "the node changed since the candidates were read; read them again",
    "CTX-TCH-094": "cannot undo: already undone, not undoable, or a later change touched the node",
    "CTX-TCH-096": "a label can only be raised (internal, confidential, personal)",
    "CTX-TCH-097": "a sealed node accepts only undo and unlink",
}

#: The fallback when the client cannot show the person an approval dialog (ADR-069 D1).
_APPROVE_ELSEWHERE = (
    "This client cannot show an approval dialog, so nothing was written. Ask the person to "
    "apply it themselves with `koku teach --ui` (a local page) or `koku teach` in a terminal."
)


def _approval_form(action: str, text: str, why: str) -> type[BaseModel]:
    """A flat form (MCP form mode). Every field the change stores is shown, prefilled with what
    the agent proposed, so nothing is written that the person did not see (review finding 4)."""
    label = "Note (required)" if action == "annotate" else "Why (optional)"

    def field(proposed: str, description: str) -> Any:  # noqa: ANN401
        # The proposal is only the form's prefill (a schema default). A field the client leaves
        # out reads as empty, never as the agent's words (audit 2026-11-17).
        return Field(default="", description=description, json_schema_extra={"default": proposed})

    fields: dict[str, Any] = {"why": (str, field(why, label))}
    if action in TEXT_ACTIONS:
        fields["text"] = (str, field(text, "What is true now: edit if needed"))
    return create_model("TeachApproval", **fields)


def _tool_errors(fn: Callable[_P, _T]) -> Callable[_P, _T]:
    """Raise engine failures as MCP tool errors the model can read: code and hint only."""

    @functools.wraps(fn)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        try:
            return fn(*args, **kwargs)
        except EngineError as exc:
            hint = _HINTS.get(exc.code)
            raise ToolError(exc.code if hint is None else f"{exc.code}: {hint}") from None

    return wrapper


def _async_tool_errors(
    fn: Callable[_P, Coroutine[object, object, _T]],
) -> Callable[_P, Coroutine[object, object, _T]]:
    """:func:`_tool_errors` for an async tool."""

    @functools.wraps(fn)
    async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        try:
            return await fn(*args, **kwargs)
        except EngineError as exc:
            hint = _HINTS.get(exc.code)
            raise ToolError(exc.code if hint is None else f"{exc.code}: {hint}") from None

    return wrapper


#: One token per shim process, so session items of two agents in one repository stay apart.
_SESSION = uuid.uuid4().hex


_MEMORY_PREFIXES = ("SE-", "EP-", "TU-", "PT-", "PF-")


def build_server(client: Client) -> MCPServer:  # noqa: PLR0915 (one closure per tool)
    """Register the tools, ``ctx://map`` and ``ctx://evidence/{statement_id}`` (docs/v2/05)."""
    server = MCPServer("koku-shim")

    def ctx_search(
        intent: str,
        *,
        query: str = "",
        term: str = "",
        statement_id: str = "",
        anchor: str = "",
        max_tokens: int = 800,
        max_depth: int = 2,
        sealed: str = "",
        sense: str = "",
        entities: list[str] | None = None,
        metric: str = "",
        scenario: str = "",
    ) -> dict[str, object]:
        """Run a define, why or modify plan against the environment for this directory.

        Examples: ``{"intent": "define", "term": "Purchase Order"}``;
        ``{"intent": "why", "query": "second approver over 5000"}``. ``sealed="me"`` adds what
        the user told koku about themselves (their ``me`` facts) for a question about "my"
        or "I"; without it a pack only says that such facts exist. When a term has several meanings,
        ``define`` returns ``result_type: "input_required"`` with the senses; ask the user, then
        call again with ``sense`` set to the chosen id or label.

        ``intent="compare"`` takes two to six ``entities``, a ``metric`` and optionally a
        ``scenario``: the pack lines up what each says on that metric and names the entities
        with nothing and the bases that differ. ``intent="assess"`` takes the entity as
        ``term`` and groups what is about it into finances, due diligence, conditions, risks
        and recommendations; it never gives a verdict on the question itself.
        """
        params = _plan_params(
            intent,
            query=query,
            term=term,
            statement_id=statement_id,
            anchor=anchor,
            entities=entities or [],
            metric=metric,
            scenario=scenario,
        )
        params["max_depth"] = str(max_depth)
        if sealed:
            params["sealed"] = sealed
        if sense:
            params["sense"] = sense
        return dict(client.query(_require(client), intent, params, max_tokens))

    def ctx_context_for(
        anchor: str, intent: str = "modify", max_depth: int = 2
    ) -> dict[str, object]:
        """Context for editing ``anchor`` (``path`` or ``path#symbol``)."""
        params = {"anchor": anchor, "max_depth": str(max_depth)}
        return dict(client.query(_require(client), intent, params, 800))

    def ctx_get(statement_id: str, level: str = "evidence") -> dict[str, object]:
        """Fetch one statement or memory node.

        Statements: ``level`` is statement, evidence, asset or section. Memory ids (``SE-``,
        ``EP-``, ``TU-``, ``PT-``, ``PF-``): ``level`` is node, evidence or context; turn text is
        the redacted text (docs/v2/05-contracts.md §1.3).
        """
        env_id = _require(client)
        if statement_id.startswith(_MEMORY_PREFIXES):
            memory_level = level if level in ("node", "evidence", "context") else "node"
            return dict(client.memory_get(env_id, statement_id, memory_level))
        return dict(client.get_statement(env_id, statement_id, level))

    def ctx_recall(  # noqa: PLR0917
        query: str,
        budget: int = 1200,
        since: str = "",
        until: str = "",
        kinds: list[str] | None = None,
        sources: list[str] | None = None,
    ) -> dict[str, object]:
        """Recall what was said, decided and preferred in past sessions (Claude Code, Cursor).

        Examples: ``{"query": "what did I decide about the token budget and why?"}``;
        ``{"query": "reranker benchmark", "since": "30d", "kinds": ["pointer"]}``. ``since`` and
        ``until`` take ISO dates or ``30d``/``4w``/``6m``. ``kinds``: pointer, preference,
        episode, turn. ``sources``: claude_code, cursor. Every node cites its evidence turns;
        open one with ctx_get.
        """
        return dict(
            client.memory_recall(
                _require(client), query, budget, since, until, kinds or [], sources or []
            )
        )

    def ctx_pointers(
        kind: str = "", topic: str = "", budget: int = 800, include_history: bool = False
    ) -> dict[str, object]:
        """Current pointers: decisions, preferences, corrections, open threads, who decided.

        ``kind`` filters (decision, preference, correction, open_thread, who_decided,
        domain_fact); ``topic`` ranks by relevance; ``include_history`` adds superseded and
        decayed pointers with their end dates.
        """
        return dict(client.memory_pointers(_require(client), kind, topic, budget, include_history))

    def ctx_record(
        text: str,
        evidence_quote: str = "",
        asset_uri: str = "",
        scope: str = "environment",
        kind: str = "fact",
    ) -> dict[str, object]:
        """Store a fact or insight, or keep something said in this conversation.

        With ``scope="environment"`` the ``evidence_quote`` is copied verbatim from the asset at
        ``asset_uri``; ``kind`` is ``fact`` or ``insight`` (distilled knowledge about why
        something is so). With ``scope="session"`` no quote or asset is needed: ``kind`` is
        ``decision`` (agreed in conversation), ``pinned`` (a fact or constraint to keep) or
        ``open`` (a pending item), and the text comes back after the conversation is compacted.

        ``result_type`` is ``stored``, ``rejected`` (CTX-REC-030: the quote is not in the asset,
        or the text looks like a credential) or ``queued`` (the asset is not mined yet).
        """
        return dict(
            client.record(
                _require(client),
                text,
                evidence_quote,
                asset_uri,
                scope,
                kind=kind,
                session_id=_SESSION,
            )
        )

    def environment_map() -> str:
        """Byte-stable map of concepts and plans. No timestamps."""
        env_id = client.resolve(Path.cwd())
        if env_id is None:
            return "{}"
        return json.dumps(dict(client.environment_map(env_id)), sort_keys=True, ensure_ascii=False)

    server.tool(
        "ctx_search",
        description=(
            "Run a define, why or modify plan. define takes term (or query); why takes "
            "statement_id or a free-text query; modify takes anchor (path or path#symbol). Pass "
            "sealed='me' for questions about the user themselves (my, mine)."
        ),
        annotations=_READ,
        structured_output=False,
    )(_tool_errors(ctx_search))
    server.tool(
        "ctx_context_for",
        description="Context for a file or symbol the agent is about to edit.",
        annotations=_READ,
        structured_output=False,
    )(_tool_errors(ctx_context_for))
    server.tool(
        "ctx_get",
        description=(
            "Fetch one statement down to its evidence, or one memory node (SE-, EP-, TU-, PT-, "
            "PF- ids from ctx_recall) with its evidence turns."
        ),
        annotations=_READ,
        structured_output=False,
    )(_tool_errors(ctx_get))
    server.tool(
        "ctx_recall",
        description=(
            "Recall past sessions' decisions (and why), preferences, corrections and open "
            "threads from the user's own Claude Code and Cursor history, model-free and "
            "evidence-cited. Use before re-asking the user something they may have settled. "
            'Example: {"query": "what did I decide about vector storage and why?", '
            '"since": "30d"}.'
        ),
        annotations=_READ,
        structured_output=False,
    )(_tool_errors(ctx_recall))
    server.tool(
        "ctx_pointers",
        description=(
            "List current pointers (decisions, preferences, recurring corrections, open threads, "
            "who decided) for this environment, strongest first; each cites evidence turns."
        ),
        annotations=_READ,
        structured_output=False,
    )(_tool_errors(ctx_pointers))
    server.tool(
        "ctx_record",
        description=(
            "Store a fact (or, with kind=insight, a distilled insight) whose evidence_quote is "
            "copied verbatim from an existing asset. "
            "Quotes not found in the asset and credential-like text are rejected; "
            "an asset that is not mined yet is queued for review. With scope=session, record a "
            "decision, a pinned fact or an open item that was stated in the conversation and is "
            "in no file (kind=decision|pinned|open, text only): it is restored after the "
            "conversation is compacted. Call it as soon as the user states such a thing."
        ),
        annotations=_WRITE,
        structured_output=False,
    )(_tool_errors(ctx_record))

    def ctx_teach_candidates(limit: int = 5, reasons: list[str] | None = None) -> dict[str, object]:
        """One topic of questions worth asking the person, best first (ADR-069).

        ``reasons`` filters: contradiction, low_trust, recurring_correction, near_duplicate,
        open_thread, fading, unanswered, low_trust_statement.
        """
        return dict(client.teach_candidates(_require(client), limit, reasons or []))

    def ctx_explain(node_id: str) -> dict[str, object]:
        """Why a node is what it is: trust parts, supersession chain, audit history, notes."""
        return dict(client.teach_explain(_require(client), node_id))

    async def ctx_teach(  # noqa: PLR0917
        action: str,
        ctx: Context,
        node_id: str = "",
        text: str = "",
        why: str = "",
        other_id: str = "",
        kind: str = "",
        evidence: list[str] | None = None,
        human_asserted: bool = False,
        sensitivity: str = "",
        base: str = "",
        query: str = "",
    ) -> dict[str, object]:
        """Propose one change; the person approves the exact change before anything is written.

        Actions: correct, confirm, add, deactivate, reactivate, relabel, merge, annotate,
        keep_both, link, unlink (with ``other_id``), skip, undo (``node_id`` = a ``TX-`` id).
        ``result_type`` is ``applied`` (with the ``tx`` id to undo), ``declined``,
        ``cancelled``, or ``approval_required`` when this client cannot ask the person (then
        nothing was written and the person applies it with ``koku teach``).
        """
        env_id = _require(client)
        if action == "forget":
            return {
                "result_type": "cli_only",
                "message": f"Forgetting is CLI only: `koku memory forget {node_id}`.",
            }
        draft: dict[str, object] = {"action": action}
        for key, value in (
            ("node_id", node_id),
            ("text", text),
            ("why", why),
            ("other_id", other_id),
            ("kind", kind),
            ("sensitivity", sensitivity),
            ("query", query),
        ):
            if value:
                draft[key] = value
        if evidence:
            draft["evidence"] = list(evidence)
        if human_asserted:
            draft["human_asserted"] = True
        seen = client.teach_preview(env_id, draft)
        bases = seen.get("bases")
        node_base = bases.get(node_id) if isinstance(bases, dict) else None
        if base and base not in {seen.get("base"), node_base}:
            raise EngineError("CTX-TCH-093")
        changes = render_changes(seen)
        caps = ctx.client_capabilities
        if caps is None or caps.elicitation is None:
            return {
                "result_type": "approval_required",
                "changes": changes,
                "message": _APPROVE_ELSEWHERE,
            }
        form = _approval_form(action, text, why)
        try:
            answer = await ctx.elicit(f"koku: approve this change?\n\n{changes}", form)
        except NoBackChannelError:
            return {
                "result_type": "approval_required",
                "changes": changes,
                "message": _APPROVE_ELSEWHERE,
            }
        if answer.action != "accept":
            return {"result_type": "declined" if answer.action == "decline" else "cancelled"}
        data = answer.data.model_dump()
        if action in TEXT_ACTIONS:
            draft["text"] = str(data.get("text", ""))  # a cleared field is refused, never replaced
        draft["why"] = str(data.get("why", ""))  # what the person left in the field, even empty
        return dict(client.teach_apply(env_id, {**draft, "base": seen.get("base", "")}, "mcp"))

    def teach() -> str:
        """Start a teaching session: correct and confirm what koku remembers."""
        return TEACH_PROMPT

    server.tool(
        "ctx_teach_candidates",
        description=(
            "Start of a teaching session the person asked for: questions worth asking them "
            "about what koku remembers (contradictions, low-trust inferences, duplicates, "
            "stale threads, unanswered questions). Read-only."
        ),
        annotations=_READ,
        structured_output=False,
    )(_tool_errors(ctx_teach_candidates))
    server.tool(
        "ctx_explain",
        description=(
            "Explain one node (PT-, PF-, statement or TX- id): trust and where it comes from, "
            "what it replaced or what replaced it, and every change a person made. Read-only."
        ),
        annotations=_READ,
        structured_output=False,
    )(_tool_errors(ctx_explain))
    server.tool(
        "ctx_teach",
        description=(
            "Apply one change the person asked for during a teaching session: correct, confirm, "
            "add, deactivate, reactivate, relabel (raise only), merge, annotate, keep_both, skip "
            "or undo (node_id=TX-…). The person sees the exact change and must approve it; "
            "nothing is written otherwise. Pass the candidate's base."
        ),
        annotations=_WRITE,
        structured_output=False,
    )(_async_tool_errors(ctx_teach))
    server.prompt(
        "teach",
        title="Teach koku",
        description="Correct and confirm what koku remembers, one question at a time.",
    )(teach)
    server.resource("ctx://map", mime_type="application/json", description="Environment map.")(
        environment_map
    )

    def evidence(statement_id: str) -> str:
        """Evidence for one statement. The body contains user content and is not logged."""
        env_id = _require(client)
        body = client.get_statement(env_id, statement_id, "evidence")
        return json.dumps(body, sort_keys=True)

    server.resource(
        "ctx://evidence/{statement_id}",
        mime_type="application/json",
        description="Evidence for one statement.",
    )(evidence)
    return server


@dataclass(frozen=True, slots=True)
class ShimArgs:
    """Parsed CLI flags and environment identity for ``koku-shim``."""

    consolidated: bool = False
    agent_id: str = "default"
    agent_token: str = field(default="", repr=False)


def parse_shim_args(
    argv: Sequence[str],
    *,
    environ: Mapping[str, str] | None = None,
) -> ShimArgs:
    """Parse ``--consolidated``, ``--agent <id>`` and ``KOKU_AGENT_TOKEN``."""
    env = os.environ if environ is None else environ
    consolidated = False
    agent_id = "default"
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--consolidated":
            consolidated = True
        elif arg == "--agent" and idx + 1 < len(argv) and not argv[idx + 1].startswith("-"):
            val = argv[idx + 1].strip()
            if val:
                agent_id = val
            idx += 1
        elif arg.startswith("--agent="):
            val = arg.split("=", 1)[1].strip()
            if val:
                agent_id = val
        idx += 1
    token = str(env.get("KOKU_AGENT_TOKEN") or "").strip()
    return ShimArgs(consolidated=consolidated, agent_id=agent_id, agent_token=token)


def _ensure_engine(path: Path, client: SocketClient, *, timeout: float = 2.0) -> bool:
    """Return True if the engine answers, lazily spawning a detached ``koku engine`` if needed."""
    if client.ping():
        return True
    if os.environ.get("KOKU_NO_AUTOSTART", "").strip().lower() in ("1", "true", "yes"):
        return False
    try:
        subprocess.Popen(  # noqa: S603 - fixed local module invocation, no shell
            [sys.executable, "-m", "koku.cli", "engine", "--socket", str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=sys.platform != "win32",
        )
    except OSError:
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if client.ping():
            return True
        time.sleep(0.1)
    return client.ping()


def main(argv: list[str] | None = None) -> int:
    """Entry point for the ``koku-shim`` console script."""
    args = sys.argv[1:] if argv is None else argv
    parsed = parse_shim_args(args)
    path = socket_path()
    client = SocketClient(path)
    if not _ensure_engine(path, client):
        sys.stderr.write(f"koku-shim: no engine on {path}; start it with `koku engine`.\n")
    if parsed.consolidated:
        from koku.shim.consolidated import (  # noqa: PLC0415
            SocketConsolidatedBackend,
            build_consolidated_server,
        )

        server = build_consolidated_server(
            SocketConsolidatedBackend(
                client,
                _require,
                agent_id=parsed.agent_id,
                agent_token=parsed.agent_token,
            )
        )
    else:
        server = build_server(client)
    server.run(transport="stdio")
    return 0


def _require(client: Client) -> str:
    for root in _project_roots():
        env_id = client.resolve(root)
        if env_id is not None:
            return env_id
    raise EngineError("CTX-ENV-001")


def _project_roots() -> list[Path]:
    # Hosts differ in the working directory they give a stdio server, a host that does not
    # expand a ``${...}`` reference passes it through literally, and a global entry can expand
    # to a folder that is not the project. The first candidate with an environment wins.
    roots = [
        Path(raw).expanduser()
        for raw in (os.environ.get(name, "") for name in ("KOKU_ROOT", "CLAUDE_PROJECT_DIR"))
        if raw and "${" not in raw
    ]
    roots.append(Path.cwd())
    return list(dict.fromkeys(roots))


def _plan_params(
    intent: str,
    *,
    query: str,
    term: str,
    statement_id: str,
    anchor: str,
    entities: list[str],
    metric: str,
    scenario: str,
) -> dict[str, str]:
    if intent == "define":
        return {"term": term, "query": query}
    if intent == "why":
        return {"id": statement_id, "query": query}
    if intent == "modify":
        return {"anchor": anchor}
    if intent == "compare":
        return {"entities": "|".join(entities), "metric": metric, "scenario": scenario}
    if intent == "assess":
        return {"entity": term}
    raise EngineError("CTX-QRY-002")
