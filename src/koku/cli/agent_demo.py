"""One read-only agent turn against the live graph, for the review pages.

The calls are the ones an agent makes (``ctx_context_for``, ``ctx_search``, ``ctx_recall``,
``ctx_pointers``, then ``ctx_get``). Nothing is stored. Recall uses the explain path, so a
miss does not become a teaching question.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol, TypedDict

from koku.engine.errors import EngineError

MAX_SUBJECT = 500
_CLIP = 180
_LINES = 4
_MEMORY = ("SE-", "EP-", "TU-", "PT-", "PF-")


class _Graph(Protocol):
    """The reads one demo turn needs. A subset of :class:`koku.engine.client.Client`."""

    def query(
        self, env_id: str, plan: str, params: Mapping[str, str], max_tokens: int
    ) -> Mapping[str, object]: ...

    def memory_explain(
        self, env_id: str, query: str, budget: int = 1200
    ) -> Mapping[str, object]: ...

    def memory_pointers(
        self, env_id: str, kind: str = "", topic: str = "", budget: int = 800
    ) -> Mapping[str, object]: ...

    def memory_get(
        self, env_id: str, node_id: str, level: str = "node"
    ) -> Mapping[str, object]: ...

    def get_statement(self, env_id: str, statement_id: str, level: str) -> Mapping[str, object]: ...


class _Scenario(TypedDict):
    """One demo scenario: what the agent says, which tool it calls, and the read behind it."""

    title: str
    needs: bool
    tool: str
    says: str
    note: str
    args: Callable[[str], Mapping[str, object]]
    call: Callable[[_Graph, str, str], Mapping[str, object]]


def play(client: _Graph, env_id: str, scenario: str, subject: str) -> dict[str, object]:
    """Run one scenario. ``CTX-QRY-002`` for an unknown scenario or a missing subject."""
    spec = _SCENARIOS.get(scenario)
    if spec is None or not isinstance(subject, str) or len(subject) > MAX_SUBJECT:
        raise EngineError("CTX-QRY-002")
    text = subject.strip()
    if spec["needs"] and not text:
        raise EngineError("CTX-QRY-002")
    turns: list[dict[str, object]] = [_agent(spec["says"], spec["tool"], spec["args"](text))]
    try:
        raw = spec["call"](client, env_id, text)
    except EngineError as exc:
        turns.append(_stopped(exc.code))
        return _body(spec, text, turns)
    lines = _lines(raw)
    verdict = _verdict(raw, lines)
    turns.append(_graph(verdict, lines))
    follow = _follow_id(lines)
    words = _reaction(verdict, lines)
    if not follow:
        turns.append(_agent(words, "", {}))
        return _body(spec, text, turns)
    tool, args = _get_call(follow)
    turns.append(_agent(words + " It opens the evidence next.", tool, args))
    try:
        opened = _fetch(client, env_id, follow)
    except EngineError as exc:
        turns.append(_stopped(exc.code))
        return _body(spec, text, turns)
    opened_lines = _lines(opened)
    turns.append(_graph(_verdict(opened, opened_lines), opened_lines))
    turns.append(_agent(_reaction(_verdict(opened, opened_lines), opened_lines), "", {}))
    return _body(spec, text, turns)


def _body(spec: _Scenario, text: str, turns: list[dict[str, object]]) -> dict[str, object]:
    return {"title": spec["title"], "note": spec["note"], "subject": text, "turns": turns}


def _agent(says: str, tool: str, args: Mapping[str, object]) -> dict[str, object]:
    turn: dict[str, object] = {"who": "agent", "says": says}
    if tool:
        turn["tool"] = tool
        turn["args"] = dict(args)
    return turn


def _graph(verdict: str, lines: list[dict[str, object]]) -> dict[str, object]:
    return {"who": "graph", "says": verdict, "lines": lines}


def _stopped(code: str) -> dict[str, object]:
    return {
        "who": "graph",
        "says": "stopped",
        "lines": [{"id": "", "kind": "", "text": code, "trust": None, "status": ""}],
    }


def _context(client: _Graph, env_id: str, text: str) -> Mapping[str, object]:
    return client.query(env_id, "modify", {"anchor": text, "max_depth": "2"}, 800)


def _why(client: _Graph, env_id: str, text: str) -> Mapping[str, object]:
    return client.query(env_id, "why", {"query": text, "max_depth": "2"}, 800)


def _recall(client: _Graph, env_id: str, text: str) -> Mapping[str, object]:
    return client.memory_explain(env_id, text, 1200)


def _pointers(client: _Graph, env_id: str, text: str) -> Mapping[str, object]:
    return client.memory_pointers(env_id, "", text, 800)


def _get_call(node_id: str) -> tuple[str, dict[str, str]]:
    return "ctx_get", {"id": node_id, "level": "evidence"}


def _fetch(client: _Graph, env_id: str, node_id: str) -> Mapping[str, object]:
    if node_id.startswith(_MEMORY):
        return client.memory_get(env_id, node_id, "evidence")
    return client.get_statement(env_id, node_id, "evidence")


def _lines(body: Mapping[str, object]) -> list[dict[str, object]]:
    nodes = body.get("nodes")
    if isinstance(nodes, list):
        return [_line(node) for node in nodes if isinstance(node, Mapping)][:_LINES]
    line = _line(body)
    lines = [line] if line["text"] or line["id"] else []
    evidence = body.get("evidence")
    if isinstance(evidence, list):
        for span in evidence:
            if isinstance(span, Mapping) and len(lines) < _LINES:
                quote = _clip(span.get("quote") or span.get("text"))
                if quote:
                    lines.append(
                        {"id": "", "kind": "quote", "text": quote, "trust": None, "status": ""}
                    )
    return lines


def _line(node: Mapping[str, object]) -> dict[str, object]:
    trust = node.get("trust")
    return {
        "id": str(node.get("id") or ""),
        "kind": str(node.get("kind") or node.get("type") or ""),
        "text": _clip(node.get("text")),
        "trust": round(float(trust), 3) if isinstance(trust, (int, float)) else None,
        "status": str(node.get("status") or ""),
    }


def _verdict(body: Mapping[str, object], lines: list[dict[str, object]]) -> str:
    named = body.get("verdict")
    if isinstance(named, str) and named:
        return named
    sufficiency = body.get("sufficiency")
    if isinstance(sufficiency, Mapping) and isinstance(sufficiency.get("verdict"), str):
        return str(sufficiency["verdict"])
    return "on record" if lines else "nothing on record"


def _follow_id(lines: list[dict[str, object]]) -> str:
    for line in lines:
        if line["id"] and line["kind"] != "turn":
            return str(line["id"])
    return ""


def _reaction(verdict: str, lines: list[dict[str, object]]) -> str:
    if verdict in {"INSUFFICIENT", "nothing on record", "stopped"} or not lines:
        return "Nothing here covers it. The agent says so and does not fill the gap."
    low = [line for line in lines if isinstance(line["trust"], float) and line["trust"] < 0.7]
    quiet = [line for line in lines if line["status"] not in {"", "active"}]
    if low and quiet:
        return "A line is under 70% trust and another is not active. The agent checks with you."
    if low:
        return "Trust is under 70%. The agent uses it as a lead and checks with you."
    if quiet:
        return "A line is not active. The agent does not treat it as current."
    return "The agent answers from these lines and cites the id."


def _clip(value: object) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= _CLIP:
        return text
    return text[: _CLIP - 1].rstrip() + "…"


_SCENARIOS: dict[str, _Scenario] = {
    "edit": {
        "title": "Before an edit",
        "needs": True,
        "tool": "ctx_context_for",
        "says": "I am about to edit this file, so I ask what is on record about it.",
        "note": "An agent calls ctx_context_for with the path before it edits.",
        "args": lambda text: {"anchor": text},
        "call": _context,
    },
    "why": {
        "title": "Why it is so",
        "needs": True,
        "tool": "ctx_search",
        "says": "I was asked why, so I search before I answer.",
        "note": "An agent calls ctx_search with intent why, and reads the verdict first.",
        "args": lambda text: {"intent": "why", "query": text},
        "call": _why,
    },
    "recall": {
        "title": "Before asking again",
        "needs": True,
        "tool": "ctx_recall",
        "says": "I am about to ask you this. I check whether you already decided it.",
        "note": (
            "An agent calls ctx_recall first. This demo uses that ranking and does not add a "
            "teaching question when nothing matches."
        ),
        "args": lambda text: {"query": text},
        "call": _recall,
    },
    "preferences": {
        "title": "Standing pointers",
        "needs": False,
        "tool": "ctx_pointers",
        "says": "I am starting work, so I read the standing pointers first.",
        "note": (
            "An agent calls ctx_pointers at the start of a task. A pointer is a lead, not a rule."
        ),
        "args": lambda text: {"topic": text},
        "call": _pointers,
    },
}
