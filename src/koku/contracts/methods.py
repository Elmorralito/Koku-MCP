"""The IPC method table: wire name, owning service, verb, client method and admin flag.

``engine/ipc.py`` builds its dispatch table from :data:`METHODS`; nothing else lists the wire
names. Each entry's ``parse`` turns JSON-RPC params into the service call's arguments with the
same checks and error codes the hand-written handlers had (pinned by
``tests/test_engine_surface.py``): a missing or empty required string is ``CTX-QRY-002``, a
non-string optional string ``CTX-IPC-001``.

``admin`` marks a method only the CLI may send. ``tests/test_engine.py`` reads it to check that
the shim never calls one, so a wire rename cannot weaken that rule (ADR-061, ADR-068).

Sensitivity handling: params may hold query text, statement text or a recovery key in a
result. This module parses them and does not log them.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from koku.engine.errors import EngineError

#: The wire protocol version. A rename of any wire name needs version 2 (ADR-068 D1).
API_VERSION = 1


@dataclass(frozen=True, slots=True)
class Call:
    """The positional and keyword arguments of one service call."""

    args: tuple[object, ...] = ()
    kwargs: Mapping[str, object] = field(default_factory=dict)


def _same(result: object) -> Mapping[str, object]:
    if not isinstance(result, Mapping):
        raise EngineError("CTX-IPC-001")
    return result


@dataclass(frozen=True, slots=True)
class MethodSpec:
    """One IPC method.

    ``service`` and ``verb`` name the call on the engine's service container; ``client`` is the
    :class:`koku.engine.client.Client` method that sends it. ``background`` methods run
    without marking the engine busy (a health check, a long poll); ``blocking`` ones may wait
    and are answered off the server's accept loop.
    """

    wire: str
    service: str
    verb: str
    client: str
    admin: bool
    parse: Callable[[Mapping[str, object]], Call]
    shape: Callable[[object], Mapping[str, object]] = _same
    background: bool = False
    blocking: bool = False


# -- parameter checks (unchanged from the v1 handlers) ------------------------------------------


def need_str(params: Mapping[str, object], key: str) -> str:
    """A required, non-empty string. ``CTX-QRY-002`` otherwise."""
    value = params.get(key)
    if not isinstance(value, str) or not value:
        raise EngineError("CTX-QRY-002")
    return value


def need_path(params: Mapping[str, object], key: str) -> Path:
    """A required absolute path.

    Resolved in the engine's working directory, a relative path would name the wrong place:
    ``koku setup .`` would register ``/`` under launchd.
    """
    path = Path(need_str(params, key))
    if not path.is_absolute():
        raise EngineError("CTX-QRY-002")
    return path


def optional_str(params: Mapping[str, object], key: str) -> str:
    """An optional string, empty when absent. ``CTX-IPC-001`` when it is not a string."""
    value = params.get(key, "")
    if not isinstance(value, str):
        raise EngineError("CTX-IPC-001")
    return value


def strs(params: Mapping[str, object], key: str) -> list[str]:
    """An optional list of strings. ``CTX-QRY-002`` otherwise."""
    value = params.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise EngineError("CTX-QRY-002")
    return [str(item) for item in value]


def integer(params: Mapping[str, object], key: str, default: int) -> int:
    """An optional integer (not a bool). ``CTX-QRY-002`` otherwise."""
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise EngineError("CTX-QRY-002")
    return value


def _loose_int(params: Mapping[str, object], key: str) -> int:
    """An integer when one is given; anything else is 0 (``replay.run``, ``preserve.restore``)."""
    value = params.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _env(params: Mapping[str, object]) -> Call:
    return Call((need_str(params, "env_id"),))


def _none(_params: Mapping[str, object]) -> Call:
    return Call()


# -- per-method parsers -------------------------------------------------------------------------


def _setup(params: Mapping[str, object]) -> Call:
    root = need_path(params, "root")
    domain = need_str(params, "domain")
    sensitivity = need_str(params, "sensitivity")
    env_id = need_str(params, "env_id") if "env_id" in params else None
    return Call((root, domain, sensitivity, env_id))


def _recovery(params: Mapping[str, object]) -> Call:
    replace = params.get("replace", False)
    if not isinstance(replace, bool):
        raise EngineError("CTX-QRY-002")
    return Call((replace,))


def _resolve(params: Mapping[str, object]) -> Call:
    return Call((need_path(params, "cwd"),))


def _resolved(result: object) -> Mapping[str, object]:
    if result is None:
        raise EngineError("CTX-ENV-001")
    return {"env_id": result}


def _query(params: Mapping[str, object]) -> Call:
    raw_params = params.get("params", {})
    if not isinstance(raw_params, dict):
        raise EngineError("CTX-QRY-002")
    plan_params = {str(key): value for key, value in raw_params.items() if isinstance(value, str)}
    tokens = params.get("max_tokens", 800)
    if not isinstance(tokens, int):
        raise EngineError("CTX-QRY-002")
    return Call((need_str(params, "env_id"), need_str(params, "plan"), plan_params, tokens))


def _statement(params: Mapping[str, object]) -> Call:
    level = params.get("level", "evidence")
    if not isinstance(level, str):
        raise EngineError("CTX-QRY-002")
    return Call((need_str(params, "env_id"), need_str(params, "id"), level))


def _record(params: Mapping[str, object]) -> Call:
    scope = params.get("scope", "environment")
    kind = params.get("kind", "fact")
    token = params.get("session_id", "")
    if not isinstance(scope, str) or not isinstance(kind, str) or not isinstance(token, str):
        raise EngineError("CTX-QRY-002")
    if scope == "session":
        return Call(
            (need_str(params, "env_id"), need_str(params, "text"), "", "", scope),
            {"kind": kind, "session_id": token},
        )
    return Call(
        (
            need_str(params, "env_id"),
            need_str(params, "text"),
            need_str(params, "evidence_quote"),
            need_str(params, "asset_uri"),
            scope,
        ),
        {"kind": kind},
    )


def _session_save(params: Mapping[str, object]) -> Call:
    ids = params.get("ids", [])
    if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
        raise EngineError("CTX-QRY-002")
    return Call((need_str(params, "env_id"), need_str(params, "session_id"), [str(i) for i in ids]))


def _session_start(params: Mapping[str, object]) -> Call:
    session_id = params.get("session_id", "")
    source = params.get("source", "")
    if not isinstance(session_id, str) or not isinstance(source, str):
        raise EngineError("CTX-QRY-002")
    return Call((need_str(params, "env_id"), session_id, source))


def _push_context(params: Mapping[str, object]) -> Call:
    paths = params.get("paths", [])
    if not isinstance(paths, list) or not all(isinstance(item, str) for item in paths):
        raise EngineError("CTX-QRY-002")
    return Call(
        (need_str(params, "env_id"), need_str(params, "session_id"), [str(i) for i in paths])
    )


def _push_prompt(params: Mapping[str, object]) -> Call:
    prompt = params.get("prompt", "")
    if not isinstance(prompt, str):
        raise EngineError("CTX-QRY-002")
    return Call((need_str(params, "env_id"), need_str(params, "session_id"), prompt))


def _mine(params: Mapping[str, object]) -> Call:
    return Call((need_str(params, "env_id"), need_path(params, "path")))


def _sync(params: Mapping[str, object]) -> Call:
    raw = params.get("paths", ())
    if not isinstance(raw, list | tuple) or not all(isinstance(item, str) and item for item in raw):
        raise EngineError("CTX-QRY-002")
    kwargs: dict[str, object] = {"paths": tuple(raw)}
    if "folders" in params:
        folders = params["folders"]
        if not isinstance(folders, list | tuple) or not all(
            isinstance(item, str) for item in folders
        ):
            raise EngineError("CTX-QRY-002")
        kwargs["folders"] = tuple(str(item) for item in folders)
    return Call((need_str(params, "env_id"),), kwargs)


def _mined(result: object) -> Mapping[str, object]:
    return {"statements": result}


def _memory_recall(params: Mapping[str, object]) -> Call:
    return Call(
        (
            need_str(params, "env_id"),
            need_str(params, "query"),
            integer(params, "budget", 1200),
            optional_str(params, "since"),
            optional_str(params, "until"),
            strs(params, "kinds"),
            strs(params, "sources"),
        )
    )


def _memory_pointers(params: Mapping[str, object]) -> Call:
    return Call(
        (
            need_str(params, "env_id"),
            optional_str(params, "kind"),
            optional_str(params, "topic"),
            integer(params, "budget", 800),
            params.get("include_history") is True,
        )
    )


def _memory_get(params: Mapping[str, object]) -> Call:
    return Call(
        (
            need_str(params, "env_id"),
            need_str(params, "id"),
            optional_str(params, "level") or "node",
        )
    )


def _federated_recall(params: Mapping[str, object]) -> Call:
    return Call(
        (need_str(params, "env_id"), need_str(params, "query")),
        {
            "budget": integer(params, "budget", 350),
            "agent_id": optional_str(params, "agent_id") or "default",
            "include_global": params.get("include_global", True) is not False,
            "since": optional_str(params, "since"),
            "until": optional_str(params, "until"),
            "kinds": strs(params, "kinds"),
            "sources": strs(params, "sources"),
            "explain": params.get("explain") is True,
        },
    )


def _orch_board(params: Mapping[str, object]) -> Call:
    return Call(
        (need_str(params, "env_id"),),
        {
            "view": optional_str(params, "view") or "next_steps",
            "limit": integer(params, "limit", 5),
            "agent_id": optional_str(params, "agent_id") or "default",
        },
    )


def _orch_act(params: Mapping[str, object]) -> Call:
    raw_action = params.get("params")
    if not isinstance(raw_action, Mapping):
        raise EngineError("CTX-QRY-002")
    return Call(
        (need_str(params, "env_id"),),
        {
            "agent_id": optional_str(params, "agent_id") or "default",
            "params": raw_action,
        },
    )


def _sync_ingest(params: Mapping[str, object]) -> Call:
    raw_items = params.get("items")
    if not isinstance(raw_items, list) or not all(isinstance(i, Mapping) for i in raw_items):
        raise EngineError("CTX-QRY-002")
    return Call(
        (need_str(params, "env_id"),),
        {
            "agent_id": optional_str(params, "agent_id") or "default",
            "provider": need_str(params, "provider"),
            "items": raw_items,
        },
    )


def _sources(params: Mapping[str, object]) -> Call:
    return Call(
        (need_str(params, "env_id"), need_str(params, "source")),
        {"enabled": params.get("enabled") is True, "forget": params.get("forget") is True},
    )


def _ingest(params: Mapping[str, object]) -> Call:
    return Call(
        (need_str(params, "env_id"),),
        {
            "source": optional_str(params, "source"),
            "pointers": params.get("pointers", True) is not False,
        },
    )


def _pointers_run(params: Mapping[str, object]) -> Call:
    return Call(
        (need_str(params, "env_id"), integer(params, "max_tokens", 0)),
        {"remote": params.get("remote") is True},
    )


def _forget(params: Mapping[str, object]) -> Call:
    return Call(
        (need_str(params, "env_id"), need_str(params, "id"), optional_str(params, "reason"))
    )


def _verify(params: Mapping[str, object]) -> Call:
    return Call((need_str(params, "env_id"), integer(params, "limit", 200)))


def _text(params: Mapping[str, object]) -> Call:
    return Call((need_str(params, "text"),))


def _id(params: Mapping[str, object]) -> Call:
    return Call((need_str(params, "id"),))


#: The longest an ``events.poll`` may wait, so a client's socket timeout can cover it.
MAX_POLL_SECONDS = 25.0


def _draft(params: Mapping[str, object]) -> Mapping[str, object]:
    draft = params.get("draft")
    if not isinstance(draft, dict) or not isinstance(draft.get("action"), str):
        raise EngineError("CTX-QRY-002")
    return {str(key): value for key, value in draft.items()}


def _teach_candidates(params: Mapping[str, object]) -> Call:
    return Call((need_str(params, "env_id"), integer(params, "limit", 5), strs(params, "reasons")))


def _teach_explain(params: Mapping[str, object]) -> Call:
    return Call((need_str(params, "env_id"), need_str(params, "id")))


def _teach_preview(params: Mapping[str, object]) -> Call:
    return Call((need_str(params, "env_id"), _draft(params)))


#: Who applied a teaching action, as the audit log records it (ADR-069).
_ACTORS = ("cli", "mcp", "ui")


def _teach_apply(params: Mapping[str, object]) -> Call:
    actor = optional_str(params, "actor") or "mcp"
    if actor not in _ACTORS:
        raise EngineError("CTX-QRY-002")
    return Call((need_str(params, "env_id"), _draft(params), actor))


def _teach_mine(params: Mapping[str, object]) -> Call:
    return Call((need_str(params, "env_id"), need_str(params, "text"), strs(params, "sources")))


def _teach_log(params: Mapping[str, object]) -> Call:
    return Call(
        (need_str(params, "env_id"), optional_str(params, "id"), integer(params, "limit", 50))
    )


def _filters(params: Mapping[str, object]) -> Mapping[str, object]:
    value = params.get("filters", {})
    if not isinstance(value, dict):
        raise EngineError("CTX-QRY-002")
    return {str(key): item for key, item in value.items()}


def _graph_view(params: Mapping[str, object]) -> Call:
    return Call(
        (
            need_str(params, "env_id"),
            optional_str(params, "projection") or "overview",
            optional_str(params, "key"),
            _filters(params),
            integer(params, "limit", 300),
            integer(params, "offset", 0),
        )
    )


def _graph_timeline(params: Mapping[str, object]) -> Call:
    return Call(
        (
            need_str(params, "env_id"),
            _filters(params),
            optional_str(params, "bucket") or "week",
            integer(params, "limit", 300),
        )
    )


def _graph_neighbors(params: Mapping[str, object]) -> Call:
    return Call(
        (
            need_str(params, "env_id"),
            need_str(params, "id"),
            _filters(params),
            integer(params, "limit", 300),
        )
    )


def _policy_audit(params: Mapping[str, object]) -> Call:
    days = integer(params, "days", 30)
    if not 0 <= days <= 3660:
        raise EngineError("CTX-QRY-002")
    return Call((days,))


def _boundary(params: Mapping[str, object]) -> Call:
    op = optional_str(params, "op") or "list"
    if op not in {"list", "add", "remove"}:
        raise EngineError("CTX-QRY-002")
    return Call((need_str(params, "env_id"), op, optional_str(params, "folder")))


def _retention(params: Mapping[str, object]) -> Call:
    days = params.get("days")
    if days is not None and (isinstance(days, bool) or not isinstance(days, int) or days < 0):
        raise EngineError("CTX-QRY-002")
    clear = params.get("clear", False)
    if not isinstance(clear, bool):
        raise EngineError("CTX-QRY-002")
    return Call((need_str(params, "env_id"), days), {"clear": clear})


def _poll(params: Mapping[str, object]) -> Call:
    after = integer(params, "after_seq", 0)
    wait = params.get("timeout_s", 0)
    if isinstance(wait, bool) or not isinstance(wait, int | float) or after < 0:
        raise EngineError("CTX-QRY-002")
    timeout = min(max(float(wait), 0.0), MAX_POLL_SECONDS)
    return Call((after, timeout, optional_str(params, "env_id")))


def _mine_progress(params: Mapping[str, object]) -> Call:
    after = integer(params, "after", 0)
    wait = params.get("timeout_s", 0)
    if isinstance(wait, bool) or not isinstance(wait, int | float) or after < 0:
        raise EngineError("CTX-QRY-002")
    timeout = min(max(float(wait), 0.0), MAX_POLL_SECONDS)
    return Call((need_str(params, "env_id"), after, timeout))


def _register_agent(params: Mapping[str, object]) -> Call:
    return Call(
        (need_str(params, "agent_id"),),
        {
            "display_name": need_str(params, "display_name"),
            "host_kind": need_str(params, "host_kind"),
        },
    )


def _agent_registered(result: object) -> Mapping[str, object]:
    if not isinstance(result, tuple) or len(result) != 2 or not isinstance(result[1], str):
        raise EngineError("CTX-IPC-001")
    rec, raw_token = result
    agent_id = getattr(rec, "agent_id", None)
    if not isinstance(agent_id, str):
        raise EngineError("CTX-IPC-001")
    return {"agent_id": agent_id, "token": raw_token}


def _deck_url(params: Mapping[str, object]) -> Call:
    port = integer(params, "port", 0)
    if port < 0 or port > 65535:
        raise EngineError("CTX-QRY-002")
    return Call((port,))


def _learn(params: Mapping[str, object]) -> Call:
    return Call(
        (need_str(params, "vault"),),
        {
            "summary": need_str(params, "summary"),
            "detail": optional_str(params, "detail"),
            "kind": optional_str(params, "kind") or "fact",
            "sensitivity": optional_str(params, "sensitivity") or "internal",
        },
    )


def _m(  # noqa: PLR0917
    wire: str,
    service: str,
    verb: str,
    client: str,
    admin: bool,
    parse: Callable[[Mapping[str, object]], Call],
    shape: Callable[[object], Mapping[str, object]] = _same,
    *,
    background: bool = False,
    blocking: bool = False,
) -> MethodSpec:
    return MethodSpec(wire, service, verb, client, admin, parse, shape, background, blocking)


#: Every IPC method. The v1 wire names stay until an owner-approved rename (ADR-068 D1).
METHODS: tuple[MethodSpec, ...] = (
    # Health check: the one method the shim sends before anything else; never marks busy.
    _m("admin.ping", "runtime", "ping", "ping", False, _none, background=True),
    _m("admin.deck_url", "runtime", "deck_url", "deck_url", True, _deck_url, background=True),
    _m("admin.learn", "knowledge", "learn", "learn", True, _learn),
    # Environment
    _m("admin.setup", "environment", "register", "register", True, _setup),
    _m("admin.status", "environment", "status", "status", True, _env),
    _m("admin.purge", "environment", "purge", "purge", True, _env),
    _m("env.resolve", "environment", "resolve", "resolve", False, _resolve, _resolved),
    # Keys
    _m("admin.rotate_master", "keys", "rotate_master", "rotate_master", True, _none),
    _m("admin.rotate_key", "keys", "rotate", "rotate_key", True, _env),
    _m("admin.recovery_key", "keys", "issue_recovery", "issue_recovery_key", True, _recovery),
    _m(
        "admin.register_agent",
        "authz",
        "register_agent",
        "register_agent",
        True,
        _register_agent,
        _agent_registered,
    ),
    # Me node (ADR-048)
    _m("me.init", "me", "init", "me_init", True, _none),
    _m("me.add", "me", "add", "me_add", True, _text),
    _m("me.list", "me", "facts", "me_list", True, _none),
    _m("me.forget", "me", "forget", "me_forget", True, _id),
    _m("me.wipe", "me", "wipe", "me_wipe", True, _none),
    # Recall (read-only)
    _m("query.run", "recall", "query", "query", False, _query),
    _m("memory.recall", "recall", "memory", "memory_recall", False, _memory_recall),
    _m(
        "memory.federated",
        "recall",
        "federated_memory",
        "federated_recall",
        False,
        _federated_recall,
    ),
    _m("memory.pointers", "recall", "pointers", "memory_pointers", False, _memory_pointers),
    # Orchestration & Tier-2 sync (consolidated stdio parity with HTTP MCP)
    _m("orch.board", "orchestration", "board", "orch_board", False, _orch_board),
    _m("orch.act", "orchestration", "act", "orch_act", False, _orch_act),
    _m("sync.ingest", "connector_sync", "sync_ingest", "sync_ingest", False, _sync_ingest),
    # Knowledge (node-level reads and writes)
    _m("statement.get", "knowledge", "statement", "get_statement", False, _statement),
    _m("memory.get", "knowledge", "node", "memory_get", False, _memory_get),
    _m("statement.record", "knowledge", "record", "record", False, _record),
    _m("env.map", "knowledge", "map", "environment_map", False, _env),
    _m("origin.list", "knowledge", "origins", "origins", True, _env),
    _m("admin.forget", "knowledge", "forget", "memory_forget", True, _forget),
    _m("admin.memory_verify", "knowledge", "verify", "memory_verify", True, _verify),
    # The declared policy and its audit, and the boundary's extra folders (ADR-072).
    _m("admin.policy", "policy", "show", "policy_show", True, _none),
    _m("admin.policy_audit", "policy", "audit", "policy_audit", True, _policy_audit),
    _m("admin.boundary", "environment", "boundary", "boundary", True, _boundary),
    _m("admin.retention", "environment", "retention", "retention", True, _retention),
    # Teaching (ADR-069): reads, a preview that writes nothing, and the approved write.
    _m("teach.candidates", "knowledge", "candidates", "teach_candidates", False, _teach_candidates),
    _m("teach.explain", "knowledge", "explain", "teach_explain", False, _teach_explain),
    _m("teach.preview", "knowledge", "teach_preview", "teach_preview", False, _teach_preview),
    _m("teach.apply", "knowledge", "teach_apply", "teach_apply", False, _teach_apply),
    _m("teach.mine", "knowledge", "mine_focus", "teach_mine", False, _teach_mine),
    _m("teach.log", "knowledge", "teach_log", "teach_log", True, _teach_log),
    # Graph explorer (ADR-071): read models, computed on demand, capped in size.
    _m("graph.view", "graph", "view", "graph_view", False, _graph_view),
    _m("graph.timeline", "graph", "timeline", "graph_timeline", False, _graph_timeline),
    _m("graph.neighbors", "graph", "neighbors", "graph_neighbors", False, _graph_neighbors),
    _m("graph.node", "graph", "detail", "graph_node", False, _teach_explain),
    _m("memory.explain", "recall", "memory_explain", "memory_explain", False, _memory_recall),
    # Session (hooks)
    _m("session.items", "session", "items", "session_items", False, _env),
    _m("session.save", "session", "save", "session_save", False, _session_save),
    _m("session.start", "session", "start", "session_start", False, _session_start),
    _m("push.context", "session", "push_context", "push_context", False, _push_context),
    _m("push.prompt", "session", "push_for_prompt", "push_for_prompt", False, _push_prompt),
    # Ingest
    _m("admin.mine", "ingest", "mine", "mine_path", True, _mine, _mined),
    _m("admin.sync", "scheduler", "refresh", "refresh", True, _sync),
    # Counts for a mine in progress. Waits without the writer lock, so the bar moves during sync.
    _m(
        "mine.progress",
        "runtime",
        "mine_progress",
        "mine_progress",
        False,
        _mine_progress,
        background=True,
        blocking=True,
    ),
    _m("admin.sources", "ingest", "set_source", "memory_sources", True, _sources),
    _m("admin.ingest", "ingest", "cycle", "memory_cycle", True, _ingest),
    _m("memory.status", "ingest", "memory_status", "memory_status", True, _env),
    # Pointers
    _m("admin.pointers_run", "pointer", "run", "pointers_run", True, _pointers_run),
    # Event feed (ADR-068): read-only, long-polls on the same socket; no network listener.
    _m(
        "events.poll",
        "events",
        "poll",
        "events_poll",
        False,
        _poll,
        background=True,
        blocking=True,
    ),
)


def by_wire() -> dict[str, MethodSpec]:
    """The table keyed by wire name."""
    return {spec.wire: spec for spec in METHODS}
